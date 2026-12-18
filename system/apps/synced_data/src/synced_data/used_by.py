"""Which of the workspace's apps read a source's copied data, for each connection's Used in page.

An app uses a source when its own code reads that source's part of the store: its download (``strava/ingest``,
``activities.sqlite``), its rendering (``email/render_markdown``), or the views of it Files serves
(``/apps/calendar/...``). The apps are the ones under ``system/apps`` with a manifest, each named as the workspace
lists it, with its icon and what it says it is for; the workspace's own plumbing (the shell, the sync engine's app, and
this app) is left out. Tests are not counted: a test that names a store doesn't make its app a reader of it.
"""

import base64
import re
import threading
import time
import tomllib
from pathlib import Path
from typing import Final

from imbue.imbue_common.frozen_model import FrozenModel
from loguru import logger
from pydantic import Field

APPS_DIR: Final[Path] = Path("system/apps")
APP_LIST: Final[Path] = Path("data/.state/apps.toml")
_KEEP_SECONDS: Final[float] = 60.0
# The workspace's own plumbing, and this app: never listed as using the data.
_LEFT_OUT: Final[frozenset[str]] = frozenset({"synced-data", "datalib", "system_interface", "chat", "terminal", "terminal-pty"})
_CODE_SUFFIXES: Final[frozenset[str]] = frozenset({".py", ".ts", ".tsx", ".js", ".mjs", ".sql"})
_SKIPPED_DIRS: Final[frozenset[str]] = frozenset({"node_modules", ".venv", "static", "dist", "__pycache__", ".pytest_cache", "assets"})

# What, in an app's code, reads each kind of source; and how the page says what it reads.
_READS: Final[dict[str, tuple[re.Pattern[str], str]]] = {
    "email": (re.compile(r"email/(ingest|render_markdown)|/apps/email\b|provider\s*[=:]\s*['\"]email['\"]"), "Reads your mail"),
    "calendar": (re.compile(r"calendar/(ingest|render_markdown|render_occurrences)|/apps/calendar\b"), "Reads your events"),
    "strava": (re.compile(r"strava/ingest|activities\.sqlite|/apps/strava\b"), "Reads your activities"),
    "slack": (re.compile(r"slack/(ingest|render_markdown)|/apps/slack\b"), "Reads your messages"),
}


class AppUsingData(FrozenModel):
    """One app that reads a source's copied data."""

    name: str = Field(description="The app's name, as the workspace registers it")
    display_name: str = Field(description="The app's name as the person sees it")
    description: str | None = Field(description="What the app says it is for")
    icon: str | None = Field(description="The app's icon as a data URL, when it has one")
    label: str | None = Field(description="The app's host label, which the page turns into a link that opens it")
    reads: str = Field(description="What it reads, in the person's words")


class UsedBy(FrozenModel):
    source_id: str
    apps: tuple[AppUsingData, ...]


def _labels() -> dict[str, str]:
    try:
        listed = tomllib.loads(APP_LIST.read_text(encoding="utf-8")).get("apps", [])
    except (OSError, tomllib.TOMLDecodeError) as error:
        logger.warning("Couldn't read the workspace's app list: {}", error)
        return {}
    return {str(app["name"]): str(app["label"]) for app in listed if isinstance(app, dict) and app.get("name") and app.get("label")}


def _code_of(folder: Path) -> str:
    """Every source file of an app, its tests left out, as one text to search."""
    parts: list[str] = []
    for path in folder.rglob("*"):
        if any(part in _SKIPPED_DIRS for part in path.parts) or not path.is_file() or path.suffix not in _CODE_SUFFIXES:
            continue
        if "test" in path.name.lower():
            continue
        try:
            parts.append(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    return "\n".join(parts)


def _icon_of(folder: Path, icon: object) -> str | None:
    if not isinstance(icon, str) or not icon.endswith(".svg"):
        return None
    try:
        svg = (folder / icon).read_bytes()
    except OSError:
        return None
    return "data:image/svg+xml;base64," + base64.b64encode(svg).decode()


class _Index:
    """What every app reads, worked out once a minute at most."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._read_at = 0.0
        self._by_kind: dict[str, list[AppUsingData]] = {}

    def apps_reading(self, kind: str) -> list[AppUsingData]:
        with self._lock:
            if time.monotonic() - self._read_at > _KEEP_SECONDS:
                self._by_kind = self._build()
                self._read_at = time.monotonic()
            return list(self._by_kind.get(kind, []))

    def _build(self) -> dict[str, list[AppUsingData]]:
        labels = _labels()
        found: dict[str, list[AppUsingData]] = {kind: [] for kind in _READS}
        for manifest_path in sorted(APPS_DIR.glob("*/app.toml")):
            try:
                manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            name = str(manifest.get("name", ""))
            if not name or name in _LEFT_OUT or manifest.get("critical") is True:
                continue
            folder = manifest_path.parent
            code = _code_of(folder)
            for kind, (pattern, reads) in _READS.items():
                if pattern.search(code):
                    description = manifest.get("description")
                    found[kind].append(
                        AppUsingData(
                            name=name,
                            display_name=str(manifest.get("display_name") or name),
                            description=description if isinstance(description, str) else None,
                            icon=_icon_of(folder, manifest.get("icon")),
                            label=labels.get(name),
                            reads=reads,
                        )
                    )
        return found


_index = _Index()


def used_by(source_id: str, kind: str) -> UsedBy:
    """The apps that read a source's copied data, by name."""
    apps = sorted(_index.apps_reading(kind), key=lambda app: app.display_name.casefold())
    return UsedBy(source_id=source_id, apps=tuple(apps))
