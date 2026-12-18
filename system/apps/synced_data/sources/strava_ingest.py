#!/usr/bin/env python3
"""Copies the person's Strava activities into Synced data.

This is the ingest step of the ``strava`` source in the sync engine's config (datalib's ``config.toml``): a step
command datalib does not ship, run under the step contract in ``datalib-step help step-protocol``. It runs with the
data root as its working directory, writes only under its own tree (``DATALIB_DAG_STEP``, ``strava/ingest``), and
reports progress and its outcome as NDJSON on stdout.

Strava's public API is not what the person's connection reaches: the connection signs in to strava.com itself, so this
reads the activity list the website's own Training page loads (``/athlete/training_activities?page=N``, 20 activities
a page, newest first), through ``latchkey curl``. Every activity is kept as Strava returned it (``raw_json``), beside a
few columns pulled out of it for reading, in ``activities.sqlite``.

A first sync walks every page, slowly, saving after each page and remembering the next page to read, so a sync that is
stopped or fails resumes where it left off. Later syncs re-read the newest pages, which brings in new activities and
edits to recent ones, and stop at the first page that brings nothing new. Per-second tracks (GPX, FIT) are not fetched:
one request per activity is the heavy use Strava's site is wary of.

Only the Python standard library is used, so the sync engine can run it with the system Python.
"""

import hashlib
import itertools
import json
import math
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

LIST_URL: Final[str] = "https://www.strava.com/athlete/training_activities?page={page}"
ACTIVITY_PAGE_URL: Final[str] = "https://www.strava.com/activities/{id}"
# Pause between two page reads, so a full first sync is a slow trickle rather than a burst. The sync engine passes no
# such variable to a step; tests set it to run without the pauses.
PAGE_PAUSE_SECONDS: Final[float] = float(os.environ.get("STRAVA_PAGE_PAUSE_SECONDS", "3.0"))
# How many of the newest pages a later sync always re-reads, for edits to recent activities.
HEAD_PAGES_ALWAYS_REREAD: Final[int] = 2
# Strava answers heavy use with 429: wait this long, this many times, before giving up for this sync.
RATE_LIMIT_WAIT_SECONDS: Final[float] = 90.0
RATE_LIMIT_RETRIES: Final[int] = 3
REQUEST_TIMEOUT_SECONDS: Final[float] = 180.0
DATABASE_NAME: Final[str] = "activities.sqlite"


class StravaSignInEndedError(Exception):
    """Strava no longer accepts the connection's sign-in; the person has to reconnect Strava."""


class StravaRateLimitedError(Exception):
    """Strava kept answering 429 after the waits allowed."""


class StravaFetchError(Exception):
    """A page could not be read, for a reason a retry may fix."""


class StopRequested(Exception):
    """The sync engine asked the step to stop (SIGINT or SIGTERM)."""


# Set when the sync engine asks the step to stop. The handler only sets it: the loop stops at its next consistent point
# (after a saved page), never inside the handler.
_STOP: Final[threading.Event] = threading.Event()


def _request_stop(signum: int, frame: object) -> None:
    _STOP.set()


def emit(event: Mapping[str, Any]) -> None:
    # stdout is the sync engine's event channel (NDJSON, one event a line), so this is a protocol write, not a log.
    print(json.dumps(event), flush=True)


def log(level: str, message: str) -> None:
    emit({"event": "log", "step": "", "level": level, "msg": message})


def _check_stop() -> None:
    if _STOP.is_set():
        raise StopRequested()


def _pause(seconds: float) -> None:
    """Wait between two requests to Strava (it is paced, not polled), ending at once when a stop is requested."""
    if _STOP.wait(seconds):
        raise StopRequested()


def fetch_page(page: int) -> dict[str, Any]:
    """One page of the activity list, as Strava returned it."""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        _check_stop()
        completed = subprocess.run(
            [
                "latchkey",
                "curl",
                "-sS",
                "-H",
                "Accept: application/json",
                "-H",
                "X-Requested-With: XMLHttpRequest",
                "-w",
                "\n%{http_code}",
                LIST_URL.format(page=page),
            ],
            capture_output=True,
            text=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if completed.returncode != 0:
            raise StravaFetchError(
                f"Couldn't reach Strava for page {page}: {completed.stderr.strip()[:300]}"
            )
        body, _, status = completed.stdout.rpartition("\n")
        status = status.strip()
        parsed: Any = None
        try:
            parsed = json.loads(body) if body.strip() else None
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("latchkeyError"):
            message = str(parsed.get("error") or "the connection refused the request")
            if "not permitted" in message.lower() or "no credentials" in message.lower():
                raise StravaSignInEndedError(message)
            raise StravaFetchError(f"Strava connection error on page {page}: {message}")
        if status == "429":
            if attempt == RATE_LIMIT_RETRIES:
                raise StravaRateLimitedError(
                    f"Strava kept asking to slow down (page {page})."
                )
            log(
                "warn",
                f"Strava asked to slow down; waiting {RATE_LIMIT_WAIT_SECONDS:.0f}s before page {page}",
            )
            _pause(RATE_LIMIT_WAIT_SECONDS)
            continue
        if status in ("401", "403") or status.startswith("30"):
            raise StravaSignInEndedError(
                f"Strava answered {status}: the Strava sign-in has ended; reconnect Strava."
            )
        if status != "200" or not isinstance(parsed, dict) or "models" not in parsed:
            raise StravaFetchError(
                f"Unexpected answer from Strava for page {page} (HTTP {status}): {body[:200]}"
            )
        return parsed
    raise StravaRateLimitedError(f"Strava kept asking to slow down (page {page}).")


def open_database(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS activities (
            id TEXT PRIMARY KEY,
            start_time TEXT,
            sport_type TEXT,
            name TEXT,
            distance_m REAL,
            moving_time_s INTEGER,
            elapsed_time_s INTEGER,
            elevation_gain_m REAL,
            url TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_changed_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS activities_by_start ON activities (start_time);
        CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )
    connection.commit()
    return connection


def read_state(connection: sqlite3.Connection) -> dict[str, str]:
    return {
        str(key): str(value)
        for key, value in connection.execute("SELECT key, value FROM sync_state")
    }


def _write_state(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO sync_state (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def save_page(
    connection: sqlite3.Connection,
    models: list[dict[str, Any]],
    now: str,
    state: Mapping[str, str],
) -> tuple[int, int]:
    """Save one page's activities (and any state that goes with it) in one transaction; return how many were new or
    changed, and how many were already copied as they are."""
    changed = 0
    unchanged = 0
    with connection:
        for model in models:
            activity_id = str(model.get("id"))
            raw = json.dumps(model, sort_keys=True, ensure_ascii=False)
            existing = connection.execute(
                "SELECT raw_json FROM activities WHERE id = ?", (activity_id,)
            ).fetchone()
            if existing is not None and existing[0] == raw:
                unchanged += 1
                continue
            changed += 1
            moving = _number(model.get("moving_time_raw"))
            elapsed = _number(model.get("elapsed_time_raw"))
            connection.execute(
                """
                INSERT INTO activities (id, start_time, sport_type, name, distance_m, moving_time_s, elapsed_time_s,
                                        elevation_gain_m, url, raw_json, first_seen_at, last_changed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    start_time = excluded.start_time, sport_type = excluded.sport_type, name = excluded.name,
                    distance_m = excluded.distance_m, moving_time_s = excluded.moving_time_s,
                    elapsed_time_s = excluded.elapsed_time_s, elevation_gain_m = excluded.elevation_gain_m,
                    url = excluded.url, raw_json = excluded.raw_json, last_changed_at = excluded.last_changed_at
                """,
                (
                    activity_id,
                    model.get("start_time"),
                    model.get("sport_type"),
                    model.get("name"),
                    _number(model.get("distance_raw")),
                    int(moving) if moving is not None else None,
                    int(elapsed) if elapsed is not None else None,
                    _number(model.get("elevation_gain_raw")),
                    ACTIVITY_PAGE_URL.format(id=activity_id),
                    raw,
                    now,
                    now,
                ),
            )
        for key, value in state.items():
            _write_state(connection, key, value)
    return changed, unchanged


def content_version(connection: sqlite3.Connection) -> str:
    """A version that moves only when the copied activities do: a digest of every record, in id order."""
    digest = hashlib.blake2b(digest_size=16)
    for activity_id, raw in connection.execute(
        "SELECT id, raw_json FROM activities ORDER BY id"
    ):
        digest.update(activity_id.encode())
        digest.update(b"\0")
        digest.update(raw.encode())
        digest.update(b"\n")
    return digest.hexdigest()


class Progress:
    """The counters the sync engine shows while the step runs."""

    def __init__(self) -> None:
        self.saved = 0

    def page_done(self, changed: int, message: str, queued: int | None) -> None:
        self.saved += changed
        emit({"event": "metric", "step": "", "name": "rows_upserted_total", "value": self.saved})
        if queued is not None:
            emit({"event": "metric", "step": "", "name": "queued", "value": max(queued, 0)})
        emit({"event": "progress_message", "step": "", "msg": message})


def read_newest_pages(
    connection: sqlite3.Connection, now: str, progress: Progress, until_overlap: bool
) -> None:
    """Re-read the newest pages until one brings nothing new (always at least HEAD_PAGES_ALWAYS_REREAD), or, with
    ``until_overlap`` (a first sync that stopped part-way, whose older pages are still to come), until one reaches an
    activity already copied."""
    for page in itertools.count(1):
        data = fetch_page(page)
        models = list(data.get("models") or [])
        changed, unchanged = save_page(connection, models, now, {})
        progress.page_done(changed, f"Checked recent activities (page {page})", None)
        if not models:
            return
        if until_overlap and unchanged > 0:
            return
        if not until_overlap and page >= HEAD_PAGES_ALWAYS_REREAD and changed == 0:
            return
        _pause(PAGE_PAUSE_SECONDS)


def read_all_pages(
    connection: sqlite3.Connection, start_page: int, now: str, progress: Progress
) -> None:
    """Walk the whole list from ``start_page``, saving the next page to read with each page."""
    for page in itertools.count(start_page):
        data = fetch_page(page)
        models = list(data.get("models") or [])
        total = int(data.get("total") or 0)
        per_page = int(data.get("perPage") or 20) or 20
        last_page = max(1, math.ceil(total / per_page))
        finished = not models or page >= last_page
        state = (
            {"backfill_complete": "1", "backfill_next_page": str(page + 1)}
            if finished
            else {"backfill_next_page": str(page + 1)}
        )
        changed, _ = save_page(connection, models, now, state)
        progress.page_done(
            changed,
            f"Reading activities: page {page} of {last_page}",
            last_page - page,
        )
        if finished:
            return
        _pause(PAGE_PAUSE_SECONDS)


def main() -> int:
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    step = os.environ.get("DATALIB_DAG_STEP", "strava/ingest")
    root = Path(os.environ.get("DATALIB_DAG_DATA_ROOT", "."))
    now = os.environ.get("DATALIB_DAG_NOW") or time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
    )
    out = root / step
    out.mkdir(parents=True, exist_ok=True)
    connection = open_database(out / DATABASE_NAME)
    progress = Progress()

    def outcome(failure: str | None) -> None:
        event: dict[str, Any] = {
            "event": "outcome",
            "outputs": [
                {"path": step, "version": content_version(connection), "rows": progress.saved}
            ],
        }
        if failure is not None:
            event["failure"] = failure
        emit(event)

    try:
        state = read_state(connection)
        if state.get("backfill_complete") == "1":
            read_newest_pages(connection, now, progress, until_overlap=False)
        else:
            next_page = int(state.get("backfill_next_page", "1"))
            if next_page > 1:
                # A first sync that stopped part-way: pick up what is new since, then carry on where it stopped.
                read_newest_pages(connection, now, progress, until_overlap=True)
            read_all_pages(connection, next_page, now, progress)
    except StopRequested:
        log("info", "Stopped; the next sync carries on from here.")
        outcome("cancelled")
        return 130
    except StravaSignInEndedError as error:
        log("error", str(error))
        outcome("auth")
        return 1
    except StravaRateLimitedError as error:
        log("error", str(error))
        outcome("rate_limited")
        return 1
    except (StravaFetchError, subprocess.TimeoutExpired) as error:
        log("error", str(error))
        outcome("transient")
        return 1
    count = connection.execute("SELECT count(*) FROM activities").fetchone()[0]
    log("info", f"{count} Strava activities copied; {progress.saved} new or changed this sync.")
    outcome(None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
