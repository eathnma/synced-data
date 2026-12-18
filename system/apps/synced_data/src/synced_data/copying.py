"""Start copying a connected account into the store, with no chat: an account just approved on the Add connection page,
or one connected earlier that nothing is copied from yet.

Setting a source up runs on a thread of its own, in up to three stages, so the page can say where it stands:

1. ``preparing``: syncing has to be running. The first time anything is copied in a workspace the sync engine isn't
   installed yet; its install script (the one the workspace's own copy of it uses, safe to run again) installs it
   and starts it, and the stage waits until it answers.
2. ``adding``: the source goes into the store's config, above the grid and search index the way the engine's own
   screens add one, written through the engine's ``PUT /api/config``, which checks the whole file and writes nothing
   it couldn't run. A store with no config yet gets the engine's starter config first.
3. ``starting``: the source's first sync is asked for, which the page then shows like any other.

A source of the same kind already in the config is not added twice: its sync is started instead. What each kind
copies at first is bounded (the last three months of mail, the last month of Slack) so a first sync ends soon; a
source's Settings page widens it.
"""

import os
import shutil
import subprocess
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal

from imbue.imbue_common.frozen_model import FrozenModel
from loguru import logger
from pydantic import Field

from synced_data.connections import KNOWN_SERVICES, ServiceInfo
from synced_data.library import DATALIB_ORIGIN, LIBRARY_ROOT, SyncStartError, start_sync
from synced_data.settings import SettingsError, engine_call, write_config

INSTALL_SCRIPT: Final[Path] = Path(".agents/skills/datalib/scripts/install_datalib.sh")
_BIN_DIR: Final[Path] = Path.home() / ".local" / "bin"
_INSTALL_TIMEOUT_SECONDS: Final[float] = 1800.0
_ANSWER_WAIT_SECONDS: Final[float] = 120.0
_ANSWER_POLL_SECONDS: Final[float] = 2.0
_GRID_MARKER: Final[str] = "# ── the unified grid and search index"
_GRID_GROUP_ID: Final[str] = 'id = "unified_grid_and_search_index"'
_STRAVA_INGEST: Final[Path] = Path("system/apps/synced_data/sources/strava_ingest.py")

COPYABLE_KINDS: Final[frozenset[str]] = frozenset({"email", "calendar", "slack", "strava"})

Stage = Literal["preparing", "adding", "starting", "done", "failed"]

_EMAIL: Final[str] = """# Gmail over the Gmail API, signed in through Imbue Studio. Set up by Synced data when the account was connected.
[[groups]]
id = "email"
name = "Gmail"
type = "email"

[[steps]]
group = "email"
function = "ingest"
command = "datalib-step"

[steps.params.gmail]
since = "-90d"  # start with the last 3 months; an earlier date brings older mail in on the next sync

[[steps]]
group = "email"
function = "render_markdown"
command = "datalib-step"
inputs = ["email/ingest"]

[steps.params]
outlink_format = "gmail"  # each message links back to itself in Gmail
"""

_CALENDAR: Final[str] = """# Google Calendar through Google's API, signed in through Imbue Studio. Set up by Synced data when the account was
# connected. An empty `google` table copies every calendar on the account's list.
[[groups]]
id = "calendar"
name = "Google Calendar"
type = "calendar"

[[steps]]
group = "calendar"
function = "ingest"
command = "datalib-step"

[steps.params.google]

[[steps]]
group = "calendar"
function = "render_markdown"
command = "datalib-step"
inputs = ["calendar/ingest"]

# Every occurrence of every event from 30 days back to 400 ahead, one row each.
[[steps]]
group = "calendar"
function = "render_occurrences"
command = "datalib-step"
inputs = ["calendar/ingest"]
"""

_SLACK: Final[str] = """# Slack over its API, signed in through Imbue Studio. Set up by Synced data when the account was connected: the
# channels the account is in, direct messages left out.
[[groups]]
id = "slack"
name = "Slack"
type = "slack"

[[steps]]
group = "slack"
function = "ingest"
command = "datalib-step"

[steps.params.api]
since = "-30d"  # start with the last month; an earlier date brings older messages in on the next sync

[[steps]]
group = "slack"
function = "render_markdown"
command = "datalib-step"
inputs = ["slack/ingest"]
"""

_STRAVA: Final[str] = """# Strava: the person's activities, read from strava.com through their Strava connection, by the Synced data app's
# own ingest, which keeps each activity as Strava returned it in strava/ingest/activities.sqlite. Set up by Synced
# data when the account was connected.
[[groups]]
id = "strava"
name = "Strava"
type = "strava"

[[steps]]
group = "strava"
function = "ingest"
command = "/usr/bin/python3 {ingest}"
"""


def stanza_of(kind: str) -> str | None:
    """The config entry that copies one kind of account: its group and the steps that sync it."""
    if kind == "strava":
        return _STRAVA.format(ingest=_STRAVA_INGEST.resolve())
    return {"email": _EMAIL, "calendar": _CALENDAR, "slack": _SLACK}.get(kind)


class CopyingError(Exception):
    """Copying could not be set up; the message says why, in the person's terms."""


class StartCopying(FrozenModel):
    service: str = Field(description="The service to copy, as the Add connection page or an account's scope names it")


class CopyingState(FrozenModel):
    """Where setting one source up stands."""

    kind: str = Field(description="The kind of data, which is also the source's id once it is set up")
    name: str = Field(description="The service's name as the person sees it")
    stage: Stage = Field(description="preparing, adding, starting, done or failed")
    message: str | None = Field(description="What went wrong, when it failed")
    request_ids: tuple[str, ...] = Field(description="The first sync's request ids, once it is asked for")


class CopyingStates(FrozenModel):
    jobs: tuple[CopyingState, ...]


def info_of(service: str) -> ServiceInfo | None:
    """The known service a name or scope (``google-gmail``, ``google-gmail-api``) is, when it is one Synced data copies."""
    parts = service.split("-")
    for count in range(len(parts), 0, -1):
        known = KNOWN_SERVICES.get("-".join(parts[:count]))
        if known is not None:
            return known if known.data_type in COPYABLE_KINDS else None
    return None


def with_source(text: str, stanza: str) -> str:
    """The config text with one source's entry added above the grid and search index, where the engine's own screens
    add one (or at the end, in a config without that block), every other line as it was."""
    lines = text.splitlines(keepends=True)
    at = next((index for index, line in enumerate(lines) if line.startswith(_GRID_MARKER)), None)
    if at is None:
        group = next((index for index, line in enumerate(lines) if line.strip() == _GRID_GROUP_ID), None)
        if group is not None:
            at = group
            while at > 0 and lines[at].strip() != "[[groups]]":
                at -= 1
            while at > 0 and lines[at - 1].lstrip().startswith("#"):
                at -= 1
    if at is None:
        head = text if text == "" or text.endswith("\n") else text + "\n"
        return head + ("\n" if head else "") + stanza
    return "".join(lines[:at]) + stanza + "\n" + "".join(lines[at:])


def _kinds_in(text: str) -> tuple[set[str], set[str]]:
    """The kinds of the sources a config names, and every group id in it."""
    config = tomllib.loads(text)
    groups = [group for group in config.get("groups", []) if isinstance(group, dict)]
    return {str(group["type"]) for group in groups if group.get("type")}, {str(group.get("id")) for group in groups}


def _answers(root: Path, origin: str) -> bool:
    try:
        engine_call("GET", "/api/health", None, root, origin)
    except SettingsError:
        return False
    return True


def _wait_until(condition: Callable[[], bool], timeout: float) -> bool:
    """Whether ``condition`` came true within ``timeout`` seconds, asked again every couple of seconds."""
    deadline = time.monotonic() + timeout
    pause = threading.Event()
    while not condition():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        pause.wait(min(_ANSWER_POLL_SECONDS, remaining))
    return True


def _tool_environment() -> dict[str, str]:
    return {**os.environ, "PATH": f"{_BIN_DIR}{os.pathsep}{os.environ.get('PATH', '')}"}


class Copying:
    """The sources being set up, one thread each, and where each stands."""

    def __init__(self, root: Path, origin: str, install_script: Path = INSTALL_SCRIPT) -> None:
        self._root = root
        self._origin = origin
        self._install_script = install_script
        self._lock = threading.Lock()
        # One source at a time changes the config, so two set up together can't each write over the other.
        self._config_lock = threading.Lock()
        self._states: dict[str, CopyingState] = {}
        self._threads: dict[str, threading.Thread] = {}

    def states(self) -> CopyingStates:
        with self._lock:
            return CopyingStates(jobs=tuple(self._states.values()))

    def start(self, service: str) -> CopyingState:
        info = info_of(service)
        if info is None or info.data_type is None:
            raise CopyingError(f"Synced data can't copy {service} on its own yet.")
        kind = info.data_type
        with self._lock:
            current = self._states.get(kind)
            if current is not None and current.stage not in ("done", "failed"):
                return current
            state = CopyingState(kind=kind, name=info.name, stage="preparing", message=None, request_ids=())
            self._states[kind] = state
            thread = threading.Thread(target=self._run, args=(kind, info.name), name=f"copying-{kind}", daemon=True)
            self._threads[kind] = thread
        thread.start()
        return state

    def wait(self, kind: str, timeout: float) -> None:
        """Wait for one source's setting up to end (for checks)."""
        with self._lock:
            thread = self._threads.get(kind)
        if thread is not None:
            thread.join(timeout)

    def _set(self, kind: str, name: str, stage: Stage, message: str | None = None, request_ids: tuple[str, ...] = ()) -> None:
        with self._lock:
            self._states[kind] = CopyingState(kind=kind, name=name, stage=stage, message=message, request_ids=request_ids)

    def _run(self, kind: str, name: str) -> None:
        try:
            self._prepare()
            self._set(kind, name, "adding")
            with self._config_lock:
                self._add(kind)
            self._set(kind, name, "starting")
            request_ids = tuple(start_sync(kind, self._root, self._origin))
            self._set(kind, name, "done", request_ids=request_ids)
            logger.info("Started copying {} (sync {})", name, ", ".join(request_ids) or "already running")
        except (CopyingError, SettingsError, SyncStartError) as error:
            logger.warning("Couldn't start copying {}: {}", name, error)
            self._set(kind, name, "failed", message=str(error))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            logger.exception("Setting up {} failed", name)
            self._set(kind, name, "failed", message=f"Something went wrong setting it up: {error}")

    def _prepare(self) -> None:
        """Have syncing running: installed and started the first time, then answering."""
        if _answers(self._root, self._origin):
            return
        if not self._install_script.is_file():
            raise CopyingError("This workspace can't set up syncing on its own: the installer for it is missing.")
        logger.info("Installing the sync engine, the first time anything is copied here")
        try:
            finished = subprocess.run(
                ["bash", str(self._install_script)],
                capture_output=True,
                text=True,
                timeout=_INSTALL_TIMEOUT_SECONDS,
                env=_tool_environment(),
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise CopyingError("Getting syncing ready took too long. Try again in a few minutes.") from error
        if finished.returncode != 0:
            logger.warning("The sync engine's install failed ({}): {}", finished.returncode, finished.stderr[-2000:])
            raise CopyingError("Getting syncing ready didn't finish. Try again in a few minutes.")
        if not _wait_until(lambda: _answers(self._root, self._origin), _ANSWER_WAIT_SECONDS):
            raise CopyingError("Syncing was installed but isn't answering yet. Try again in a minute.")

    def _add(self, kind: str) -> None:
        """Put the source in the config, unless one of its kind is there already."""
        config = self._root / "config.toml"
        if not config.is_file():
            self._write_starter()
        try:
            text = config.read_text(encoding="utf-8")
            kinds, ids = _kinds_in(text)
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise CopyingError("The list of sources couldn't be read.") from error
        if kind in kinds:
            return
        if kind in ids:
            raise CopyingError(f"The store already has something called {kind!r}, so this can't be added beside it.")
        stanza = stanza_of(kind)
        if stanza is None:
            raise CopyingError(f"Synced data can't copy {kind} on its own yet.")
        write_config(with_source(text, stanza), self._root, self._origin)

    def _write_starter(self) -> None:
        dag = shutil.which("datalib-dag", path=_tool_environment()["PATH"])
        if dag is None:
            raise CopyingError("Syncing is running but its tools aren't installed. Try again in a minute.")
        self._root.mkdir(parents=True, exist_ok=True)
        finished = subprocess.run([dag, "init", str(self._root)], capture_output=True, text=True, timeout=60, check=False)
        if finished.returncode != 0 or not (self._root / "config.toml").is_file():
            logger.warning("The starter config wasn't written: {}", finished.stderr[-1000:])
            raise CopyingError("The list of sources couldn't be started.")


copying = Copying(LIBRARY_ROOT, DATALIB_ORIGIN)
