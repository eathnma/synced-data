"""A source's settings and access as its Settings page shows them, and the changes it makes.

What a source copies lives in the sync engine's config (``config.toml`` in the library): how far back it reaches
(``since``), the size above which a message is skipped (``blob_size_limit_bytes``), which calendars it copies
(``calendars``). A change edits only the lines it is about in that file's text, so every comment and every other line
stays as it was, and is written through the sync engine's ``PUT /api/config``, which checks the whole file and writes
nothing when it would not run. Pausing turns the source's download step off (``POST /api/steps/<step>/turn_off``), which the
engine's own screens show as turned off by Synced data. Disconnecting takes the source out of the config and sets its
copy aside, under the app's data folder, rather than deleting it.

What the source may do in the account comes from the latchkey gateway's permissions (``connections``).
"""

import json
import re
import shutil
import sqlite3
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Final, Literal

from imbue.imbue_common.frozen_model import FrozenModel
from loguru import logger
from pydantic import Field

from synced_data.app_data import AppDataUnavailableError, SyncedDataSearch
from synced_data.connections import ConnectedAccount, GatewayError, read_accounts
from synced_data.library import DATALIB_ORIGIN, LIBRARY_ROOT, SYNC_REQUESTED_BY

_TIMEOUT_SECONDS: Final[float] = 30.0

Range = Literal["3m", "1y", "3y", "5y", "all"]
BigMessages = Literal["none", "25", "10"]

# How far back, as the page offers it, and as the config's ``since`` says it (an offset from each sync's own day).
_SINCE_OF_RANGE: Final[dict[str, str | None]] = {"3m": "-90d", "1y": "-365d", "3y": "-1095d", "5y": "-1825d", "all": None}
_RANGE_OF_SINCE: Final[dict[str, str]] = {since: name for name, since in _SINCE_OF_RANGE.items() if since is not None}
_LIMIT_OF_BIG: Final[dict[str, str | None]] = {"none": None, "25": "25 MB", "10": "10 MB"}
_BIG_OF_LIMIT: Final[dict[str, str]] = {limit: name for name, limit in _LIMIT_OF_BIG.items() if limit is not None}

# The latchkey service each kind of source reaches its account through.
_SCOPE_OF_KIND: Final[dict[str, str]] = {"email": "google-gmail", "calendar": "google-calendar", "strava": "strava"}
# Sources whose service blocks servers, so they are copied through the person's own computer.
_THROUGH_COMPUTER: Final[frozenset[str]] = frozenset({"strava"})


class SettingsError(Exception):
    """A setting couldn't be read or changed; the message says why, in the person's terms."""


class UnknownSource(SettingsError):
    """No source by that id is in the config."""


class SourceSettings(FrozenModel):
    """What a source copies, as the page's choices name it."""

    range: str = Field(description="How far back: 3m, 1y, 3y, 5y, or all; 'custom' for a value the page doesn't offer")
    big: str = Field(description="Big messages: none (copy all), 25 or 10 (skip over that many MB); 'custom' otherwise")
    syncing: Literal["on", "paused"] = Field(description="Whether it keeps syncing")
    calendars: list[str] | None = Field(default=None, description="The calendars copied, or null for every one")


class Access(FrozenModel):
    """What Synced data may do in the account, from the permission Imbue Studio holds."""

    account: str | None = Field(description="Which account, when the permission names one")
    can_read: bool
    can_change: bool
    is_full: bool = Field(description="The permission isn't limited at all")
    through_computer: bool = Field(description="Its service blocks servers, so it's reached through the person's computer")


class SourceDetails(FrozenModel):
    """Everything the Settings page shows of one source."""

    source_id: str
    kind: str
    settings: SourceSettings
    access: Access | None = Field(description="Null when the permissions couldn't be read")
    calendars: list[str] = Field(default_factory=list, description="Every calendar the account has, for a calendar")


class SettingsUpdate(FrozenModel):
    """The page's choices to save; a field left out is left as it is."""

    range: Range | None = None
    big: BigMessages | None = None
    syncing: Literal["on", "paused"] | None = None
    calendars: list[str] | None = None
    every_calendar: bool = Field(default=False, description="Copy every calendar (calendars is then ignored)")


class Disconnected(FrozenModel):
    source_id: str
    kept_at: str | None = Field(description="Where its copy was set aside, or null when it had none")


# ---- the config ---------------------------------------------------------------------------------------------------


def _token(root: Path) -> str:
    try:
        return (root / "system" / "api-token").read_text(encoding="utf-8").strip()
    except OSError as error:
        raise SettingsError("Syncing isn't running in this workspace right now.") from error


def engine_call(method: str, path: str, body: object | None, root: Path, origin: str) -> object:
    request = urllib.request.Request(
        f"{origin}{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Bearer {_token(root)}", "Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").strip()[:300]
        raise SettingsError(f"Syncing refused the change: {detail or error.code}") from error
    except (urllib.error.URLError, OSError) as error:
        raise SettingsError("Syncing isn't responding right now. Try again in a minute.") from error
    try:
        return json.loads(raw or b"null")
    except ValueError as error:
        raise SettingsError("Syncing answered with something that isn't data.") from error


def _config_text(root: Path) -> str:
    try:
        return (root / "config.toml").read_text(encoding="utf-8")
    except OSError as error:
        raise SettingsError("The list of sources couldn't be read.") from error


def _parsed(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SettingsError("The list of sources couldn't be read.") from error


def write_config(text: str, root: Path, origin: str) -> None:
    """Write the config through the sync engine, which checks the whole file first and writes nothing it couldn't run."""
    _parsed(text)
    answer = engine_call("PUT", "/api/config", {"text": text}, root, origin)
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        problems = answer.get("diagnostics") if isinstance(answer, dict) else None
        error = answer.get("error") if isinstance(answer, dict) else None
        logger.warning("The sync engine refused a settings change: {} {}", error, problems)
        raise SettingsError(f"Syncing refused the change: {error or problems or 'no reason given'}")


def _group_of(config: dict[str, Any], source_id: str) -> dict[str, Any]:
    for group in config.get("groups", []):
        if isinstance(group, dict) and group.get("id") == source_id:
            return group
    raise UnknownSource(f"There's no source called {source_id!r}.")


def _ingest_of(config: dict[str, Any], source_id: str) -> dict[str, Any]:
    for step in config.get("steps", []):
        if isinstance(step, dict) and step.get("group") == source_id and step.get("function") == "ingest":
            return step
    raise UnknownSource(f"{source_id!r} has no download step.")


_METHOD_OF_KIND: Final[dict[str, str]] = {"email": "gmail", "calendar": "google"}


def _is_paused(source_id: str, root: Path) -> bool:
    """Whether the source's download step is turned off, from the sync loop's own record."""
    record = root / "system" / "supervisor.sqlite"
    if not record.is_file():
        return False
    try:
        with sqlite3.connect(f"file:{record}?mode=ro", uri=True, timeout=5) as connection:
            row = connection.execute("SELECT state FROM steps WHERE step = ?", (f"{source_id}/ingest",)).fetchone()
    except sqlite3.Error as error:
        logger.warning("Couldn't read whether {} is paused: {}", source_id, error)
        return False
    return row is not None and row[0] == "off"


def read_settings(source_id: str, root: Path = LIBRARY_ROOT) -> tuple[str, SourceSettings]:
    """The source's kind and what it copies now."""
    config = _parsed(_config_text(root))
    kind = str(_group_of(config, source_id).get("type", ""))
    method = _METHOD_OF_KIND.get(kind)
    range_name, big, calendars = "all", "none", None
    if method is not None:
        params = _ingest_of(config, source_id).get("params", {})
        method_params = params.get(method, {})
        since = method_params.get("since")
        range_name = "all" if since is None else _RANGE_OF_SINCE.get(str(since), "custom")
        limit = params.get("common", {}).get("blob_size_limit_bytes")
        big = "none" if limit is None else _BIG_OF_LIMIT.get(str(limit), "custom")
        chosen = method_params.get("calendars")
        calendars = None if chosen is None else [str(name) for name in chosen]
    syncing: Literal["on", "paused"] = "paused" if _is_paused(source_id, root) else "on"
    return kind, SourceSettings(range=range_name, big=big, syncing=syncing, calendars=calendars)


def _access_of(kind: str, accounts: tuple[ConnectedAccount, ...]) -> Access | None:
    scope = _SCOPE_OF_KIND.get(kind)
    account = next((each for each in accounts if scope is not None and each.scope.startswith(scope)), None)
    if account is None:
        return None
    permissions = set(account.permissions)
    is_full = "any" in permissions
    return Access(
        account=account.account,
        can_read=is_full or any("-read" in name for name in permissions),
        can_change=is_full or any("-write" in name for name in permissions),
        is_full=is_full,
        through_computer=kind in _THROUGH_COMPUTER,
    )


def _calendar_names(search: SyncedDataSearch) -> list[str]:
    try:
        answer = search.ask_sql(
            "calendar/ingest/entities.doltlite_db",
            "SELECT display_name FROM calendars WHERE display_name IS NOT NULL ORDER BY display_name",
            {},
        )
    except AppDataUnavailableError as error:
        logger.warning("Couldn't read the calendars: {}", error)
        return []
    rows = answer.get("rows")
    return [str(row[0]) for row in rows if isinstance(row, list) and row] if isinstance(rows, list) else []


def read_details(source_id: str, search: SyncedDataSearch, root: Path = LIBRARY_ROOT) -> SourceDetails:
    """What the Settings page shows of a source: its settings, its access, and (for a calendar) its calendars."""
    kind, settings = read_settings(source_id, root)
    try:
        access = _access_of(kind, read_accounts().accounts)
    except GatewayError as error:
        logger.warning("Couldn't read the permissions for {}: {}", source_id, error)
        access = None
    calendars = _calendar_names(search) if kind == "calendar" else []
    return SourceDetails(source_id=source_id, kind=kind, settings=settings, access=access, calendars=calendars)


# ---- editing the config's text --------------------------------------------------------------------------------------

_ENTRY_HEADER: Final[re.Pattern[str]] = re.compile(r"^\[\[(groups|steps|applets)\]\]\s*(#.*)?$")
_TABLE_HEADER: Final[re.Pattern[str]] = re.compile(r"^\[([^\[\]]+)\]\s*(#.*)?$")
_SET_BY_APP: Final[str] = "  # set in Synced data"


def _entries(lines: list[str]) -> list[tuple[int, int]]:
    """Where each top-level entry of the config runs, as (first line, line after its last).

    An entry runs from its ``[[groups]]``, ``[[steps]]`` or ``[[applets]]`` header (or a top-level ``[table]``), with
    the comment lines just above it, to the next one; a step's own ``[steps.params...]`` tables are part of it.
    """
    starts: list[int] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        table = _TABLE_HEADER.match(stripped)
        if _ENTRY_HEADER.match(stripped) or (table and not table.group(1).startswith(("steps.", "groups.", "applets."))):
            begin = index
            while begin > 0 and lines[begin - 1].lstrip().startswith("#") and (not starts or begin - 1 >= starts[-1] + 1):
                begin -= 1
            starts.append(begin)
    return [(start, starts[i + 1] if i + 1 < len(starts) else len(lines)) for i, start in enumerate(starts)]


def _entry_of(lines: list[str], begin: int, end: int) -> tuple[str, dict[str, Any]]:
    """An entry's header and its own keys (the first item of its array of tables)."""
    header = next(line.strip() for line in lines[begin:end] if _TABLE_HEADER.match(line.strip()) or _ENTRY_HEADER.match(line.strip()))
    if not header.startswith("[["):
        return header, {}
    parsed = tomllib.loads("".join(lines[begin:end]))
    items = next(iter(parsed.values()), [])
    return header, items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}


def _without_source(text: str, source_id: str) -> str:
    """The config's text with one source's group and steps taken out, every other line kept as written."""
    lines = text.splitlines(keepends=True)
    entries = _entries(lines)
    kept: list[str] = lines[: entries[0][0]] if entries else list(lines)
    for begin, end in entries:
        header, item = _entry_of(lines, begin, end)
        if (header.startswith("[[groups]]") and item.get("id") == source_id) or (
            header.startswith("[[steps]]") and item.get("group") == source_id
        ):
            continue
        kept.extend(lines[begin:end])
    result = "".join(kept)
    _parsed(result)
    return result


def _toml_value(value: str | list[str]) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(json.dumps(item) for item in value) + "]"
    return json.dumps(value)


def _with_param(text: str, source_id: str, table: str, key: str, value: str | list[str] | None) -> str:
    """The config's text with one key of the source's download step's ``[steps.params.<table>]`` set (or, for None,
    taken out), every other line kept as written. A line it writes says it was set here."""
    lines = text.splitlines(keepends=True)
    for begin, end in _entries(lines):
        header, item = _entry_of(lines, begin, end)
        if not (header.startswith("[[steps]]") and item.get("group") == source_id and item.get("function") == "ingest"):
            continue
        wanted = f"[steps.params.{table}]"
        at = next((index for index in range(begin, end) if lines[index].strip().split("#")[0].strip() == wanted), None)
        if at is None:
            if value is None:
                return text
            insert_at = end
            while insert_at > begin and lines[insert_at - 1].strip() == "":
                insert_at -= 1
            block = ["\n", f"{wanted}\n", f"{key} = {_toml_value(value)}{_SET_BY_APP}\n"]
            return "".join(lines[:insert_at] + block + lines[insert_at:])
        table_end = next((index for index in range(at + 1, end) if lines[index].strip().startswith("[")), end)
        key_at = next(
            (index for index in range(at + 1, table_end) if re.match(rf"^\s*{re.escape(key)}\s*=", lines[index])), None
        )
        if value is None:
            if key_at is None:
                return text
            del lines[key_at]
            table_end -= 1
            # A shared-options table left with nothing in it goes too (a method's own table, even empty, picks the
            # method, so it stays).
            if table == "common" and all(line.strip() == "" or line.lstrip().startswith("#") for line in lines[at + 1 : table_end]):
                del lines[at]
                if at > 0 and lines[at - 1].strip() == "":
                    del lines[at - 1]
            return "".join(lines)
        new_line = f"{key} = {_toml_value(value)}{_SET_BY_APP}\n"
        if key_at is not None and tomllib.loads(lines[key_at]).get(key) == value:
            # Already so: the line, and the comment its writer gave it, stay as they are.
            return text
        if key_at is None:
            lines.insert(at + 1, new_line)
        else:
            lines[key_at] = new_line
        return "".join(lines)
    raise UnknownSource(f"{source_id!r} has no download step.")


def _turn(source_id: str, on: bool, root: Path, origin: str) -> None:
    step = urllib.parse.quote(f"{source_id}/ingest", safe="")
    engine_call("POST", f"/api/steps/{step}/{'turn_on' if on else 'turn_off'}", {} if on else {"by": SYNC_REQUESTED_BY}, root, origin)


def save_settings(
    source_id: str, update: SettingsUpdate, root: Path = LIBRARY_ROOT, origin: str = DATALIB_ORIGIN
) -> SourceSettings:
    """Change what a source copies, and whether it keeps syncing; answers its settings as they now are."""
    text = _config_text(root)
    kind = str(_group_of(_parsed(text), source_id).get("type", ""))
    method = _METHOD_OF_KIND.get(kind)
    edited = text
    if method is not None and update.range is not None:
        edited = _with_param(edited, source_id, method, "since", _SINCE_OF_RANGE[update.range])
    if kind == "email" and update.big is not None:
        edited = _with_param(edited, source_id, "common", "blob_size_limit_bytes", _LIMIT_OF_BIG[update.big])
    if kind == "calendar" and (update.every_calendar or update.calendars is not None):
        edited = _with_param(edited, source_id, "google", "calendars", None if update.every_calendar else list(update.calendars or []))
    if edited != text:
        write_config(edited, root, origin)
    if update.syncing is not None:
        _turn(source_id, update.syncing == "on", root, origin)
    settings = read_settings(source_id, root)[1]
    if update.syncing is not None:
        # The sync loop records a turn-off or turn-on within a second, after this answer; say what was asked for.
        settings = SourceSettings(**{**settings.model_dump(), "syncing": update.syncing})
    return settings


def disconnect(
    source_id: str, data_dir: Path, root: Path = LIBRARY_ROOT, origin: str = DATALIB_ORIGIN
) -> Disconnected:
    """Stop copying a source: take it out of the config, then set its copy aside under ``data_dir/disconnected``.

    The copy is moved, not deleted, so a source disconnected by mistake can be put back by moving its folder home and
    adding its entry to the config again.
    """
    text = _config_text(root)
    _group_of(_parsed(text), source_id)
    write_config(_without_source(text, source_id), root, origin)
    folder = root / source_id
    if not folder.exists():
        return Disconnected(source_id=source_id, kept_at=None)
    kept = data_dir / "disconnected" / f"{source_id}-{time.strftime('%Y%m%d-%H%M%S')}"
    kept.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(folder), str(kept))
    except OSError as error:
        logger.warning("Couldn't set {}'s copy aside: {}", source_id, error)
        raise SettingsError(f"{source_id} stopped syncing, but its copy couldn't be moved aside: {error}") from error
    return Disconnected(source_id=source_id, kept_at=str(kept))
