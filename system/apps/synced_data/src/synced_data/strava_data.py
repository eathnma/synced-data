"""Strava's activities as the Files Strava view shows them, read from the store Synced data's Strava sync keeps.

The sync (the Synced data app's ``sources/strava_ingest.py``) keeps each activity in ``strava/ingest/activities.sqlite``
as Strava's training list returned it (``raw_json``), its main numbers copied into columns beside it. The search service
does not index Strava yet, so Files reads the store itself, read only, a query per ask.

An activity's own time is the clock where it happened: Strava's ``start_date_local_raw``, that wall-clock time written as
if it were UTC seconds. The view shows and filters by it.
"""

import json
import sqlite3
from pathlib import Path
from typing import Final

from synced_data.app_data import AppDataUnavailableError
from imbue.imbue_common.frozen_model import FrozenModel

STRAVA_PAGE_SIZE: Final[int] = 100
# The activity's start on its own clock, as ``YYYY-MM-DDTHH:MM:SS``, which sorts and compares as text.
_STARTED: Final[str] = "strftime('%Y-%m-%dT%H:%M:%S', json_extract(raw_json, '$.start_date_local_raw'), 'unixepoch')"
_COLUMNS: Final[str] = (
    f"id, name, sport_type, {_STARTED} AS started, distance_m, moving_time_s, elapsed_time_s, elevation_gain_m, url"
)


class StravaActivity(FrozenModel):
    id: str
    name: str
    # Strava's sport type: Ride, Run, VirtualRide, ...
    sport: str
    # When it started, on the clock where it happened.
    started: str
    distance_m: float | None
    moving_s: int | None
    elapsed_s: int | None
    elevation_m: float | None
    # Where it is on Strava.
    url: str


class StravaTotals(FrozenModel):
    count: int
    distance_m: float
    moving_s: int
    elevation_m: float


class StravaPage(FrozenModel):
    activities: tuple[StravaActivity, ...]
    # Of every activity the search and filters leave, not only this page's.
    totals: StravaTotals
    next_offset: int | None


class StravaSport(FrozenModel):
    sport: str
    count: int


class StravaSummary(FrozenModel):
    """What the view's filters offer: each sport, most done first, and each year with an activity, latest first."""

    sports: tuple[StravaSport, ...]
    years: tuple[int, ...]


class StravaActivityDetail(FrozenModel):
    activity: StravaActivity
    description: str | None
    is_private: bool
    is_indoor: bool
    is_commute: bool
    # The activity as Strava returned it, pretty-printed: the raw record the view's numbers came from.
    raw: str


def _activity_of(row: sqlite3.Row) -> StravaActivity:
    return StravaActivity(
        id=str(row["id"]),
        name=str(row["name"] or "(untitled)"),
        sport=str(row["sport_type"] or "Activity"),
        started=str(row["started"] or ""),
        distance_m=row["distance_m"],
        moving_s=row["moving_time_s"],
        elapsed_s=row["elapsed_time_s"],
        elevation_m=row["elevation_gain_m"],
        url=str(row["url"]),
    )


def _like(text: str) -> str:
    escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class StravaActivities:
    """The Strava view's reads over the sync's store."""

    def __init__(self, store_path: Path) -> None:
        self._store_path = store_path

    def _connect(self) -> sqlite3.Connection:
        if not self._store_path.is_file():
            raise AppDataUnavailableError("Nothing has been synced from Strava into this workspace yet.")
        try:
            connection = sqlite3.connect(f"file:{self._store_path}?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error as error:
            raise AppDataUnavailableError(f"Couldn't read your synced Strava activities: {error}") from error
        connection.row_factory = sqlite3.Row
        return connection

    def summary(self) -> StravaSummary:
        try:
            with self._connect() as connection:
                sports = tuple(
                    StravaSport(sport=str(row[0]), count=int(row[1]))
                    for row in connection.execute(
                        "SELECT sport_type, count(*) FROM activities WHERE sport_type IS NOT NULL "
                        "GROUP BY sport_type ORDER BY count(*) DESC"
                    )
                )
                years = tuple(
                    int(row[0])
                    for row in connection.execute(
                        f"SELECT DISTINCT year FROM (SELECT substr({_STARTED}, 1, 4) AS year FROM activities) "
                        "WHERE year IS NOT NULL ORDER BY year DESC"
                    )
                    if str(row[0]).isdigit()
                )
        except sqlite3.Error as error:
            raise AppDataUnavailableError(f"Couldn't read your synced Strava activities: {error}") from error
        return StravaSummary(sports=sports, years=years)

    def activities(
        self, text: str, sport: str | None, from_local: str | None, until_local: str | None, offset: int
    ) -> StravaPage:
        """The activities of ``sport`` started from ``from_local`` up to ``until_local`` (each on its own clock, as
        ``YYYY-MM-DDTHH:MM:SS``) whose name or description has ``text``, latest first, a page from ``offset``."""
        conditions: list[str] = []
        params: dict[str, object] = {}
        if sport:
            conditions.append("sport_type = :sport")
            params["sport"] = sport
        if from_local:
            conditions.append(f"{_STARTED} >= :from_local")
            params["from_local"] = from_local
        if until_local:
            conditions.append(f"{_STARTED} < :until_local")
            params["until_local"] = until_local
        if text.strip():
            conditions.append(
                "(name LIKE :text ESCAPE '\\' OR json_extract(raw_json, '$.description') LIKE :text ESCAPE '\\')"
            )
            params["text"] = _like(text)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        start = max(offset, 0)
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    f"SELECT {_COLUMNS} FROM activities{where} ORDER BY started DESC LIMIT :limit OFFSET :offset",
                    {**params, "limit": STRAVA_PAGE_SIZE, "offset": start},
                ).fetchall()
                count, distance, moving, elevation = connection.execute(
                    "SELECT count(*), coalesce(sum(distance_m), 0), coalesce(sum(moving_time_s), 0), "
                    f"coalesce(sum(elevation_gain_m), 0) FROM activities{where}",
                    params,
                ).fetchone()
        except sqlite3.Error as error:
            raise AppDataUnavailableError(f"Couldn't read your synced Strava activities: {error}") from error
        activities = tuple(_activity_of(row) for row in rows)
        next_offset = start + len(activities)
        return StravaPage(
            activities=activities,
            totals=StravaTotals(
                count=int(count), distance_m=float(distance), moving_s=int(moving), elevation_m=float(elevation)
            ),
            next_offset=next_offset if next_offset < count else None,
        )

    def activity(self, activity_id: str) -> StravaActivityDetail:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    f"SELECT {_COLUMNS}, raw_json FROM activities WHERE id = :id", {"id": activity_id}
                ).fetchone()
        except sqlite3.Error as error:
            raise AppDataUnavailableError(f"Couldn't read your synced Strava activities: {error}") from error
        if row is None:
            raise AppDataUnavailableError("That activity isn't in your synced Strava data.")
        try:
            raw = json.loads(row["raw_json"])
        except ValueError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        description = raw.get("description")
        return StravaActivityDetail(
            activity=_activity_of(row),
            description=description if isinstance(description, str) and description.strip() else None,
            is_private=raw.get("private") is True,
            is_indoor=raw.get("trainer") is True,
            is_commute=raw.get("commute") is True,
            raw=json.dumps(raw, indent=2, ensure_ascii=False),
        )
