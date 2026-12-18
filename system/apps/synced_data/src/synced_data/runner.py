"""Synced data: the person's accounts copied into the workspace, each source's size, and whether a sync runs now.

The page reads the store the datalib skill keeps (see ``library.py``) and only reads it; the word "datalib" never
reaches the person.

Services run from /home/user/workspace (the repo root). Conventions:

- Persistent state (anything written and read across runs -- cursors,
  caches, snapshots, user records): read and write it under ``DATA_DIR``
  (defined below), never a hardcoded ``data/.apps/synced-data/`` at the
  call site. ``DATA_DIR`` defaults to ``data/.apps/synced-data/`` but
  honors the ``SYNCED_DATA_DATA_DIR`` env var, so an editing agent can point a
  throwaway instance at a *copy* of the data instead of the live store
  (see the update-app skill). Do NOT use ``Path(__file__)``-based
  paths for state -- the bug to avoid is one process writing to
  ``/home/user/workspace/data/.apps/...`` while another reads from
  ``/home/user/workspace/system/apps/<pkg>/data/...``.
- Static assets shipped alongside this file (templates, default
  configs, bundled JSON): ``Path(__file__).parent / "assets/..."`` is
  fine and is the right pattern.
- Listen port: bind ``PORT`` (defined below), which defaults to this
  app's assigned port but honors the ``SYNCED_DATA_PORT`` env var, so
  an editing agent can boot a throwaway instance on a *spare* port
  alongside the live one (see the update-app skill). Never hardcode
  the port at the ``run_simple`` call.

This is a synchronous Flask app served by the threaded Werkzeug server.
The app owns its own browser origin (the forwarder routes
``http://synced-data.<workspace-host>/`` straight to this port), so it serves
at ``/`` and root-absolute URLs, cookies, and service workers all work
unmodified -- nothing rewrites anything.
"""

import base64
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from app_schema.api_schema import (
    DEFAULT_API_SCHEMA_PATH,
    RouteModels,
    RouteTable,
    SchemalessRoute,
    register_api_schema_route,
)
from app_schema.routes import error_response, model_response, parse_request_body
from flask import Flask, Response, abort, request, send_file
from imbue.imbue_common.frozen_model import FrozenModel
from imbue.imbue_common.logging import setup_logging
from loguru import logger
from pydantic import Field
from werkzeug.serving import run_simple

from synced_data.app_data import (
    AppDataUnavailableError,
    CalendarEventDetail,
    CalendarEventPage,
    Calendars,
    CalendarSearch,
    EmailPage,
    EmailSenders,
    EmailThread,
    SyncedDataSearch,
    email_query,
    is_document_id,
    is_utc_moment,
)
from synced_data.records import Fields, Profile, RecordDetail, Records, RecordsReader, UnknownSource
from synced_data.copying import CopyingError, CopyingState, CopyingStates, StartCopying, copying
from synced_data.sample import Sample, is_active as is_sample_active, sample
from synced_data.used_by import UsedBy, used_by
from synced_data.settings import (
    Disconnected,
    SettingsError,
    SettingsUpdate,
    SourceDetails,
    SourceSettings,
    disconnect,
    read_details,
    read_settings,
    save_settings,
)
from synced_data.settings import UnknownSource as UnknownSettingsSource
from synced_data.strava_data import StravaActivities, StravaActivityDetail, StravaPage, StravaSummary
from synced_data.connections import (
    ConnectedAccounts,
    ConnectionRequest,
    FiledConnectionRequest,
    GatewayError,
    ServiceCatalog,
    file_connection_request,
    read_accounts,
    read_catalog,
)
from synced_data.library import (
    LIBRARY_ROOT,
    LibraryResponse,
    SyncLogResponse,
    SyncStartError,
    UnknownSourceError,
    UnknownSyncError,
    read_library,
    read_sync_log,
    start_sync,
    sync_log_text,
)

# Persistent state for this app lives under DATA_DIR. It defaults to
# ``data/.apps/synced-data/`` but is overridable via the ``SYNCED_DATA_DATA_DIR`` env var
# so a throwaway instance can run against a *copy* of the data while editing --
# see the update-app skill. Always read/write state through DATA_DIR;
# never hardcode ``data/.apps/synced-data/`` at a call site, or the override is
# bypassed. A writing call site should ``DATA_DIR.mkdir(parents=True,
# exist_ok=True)`` before writing.
DATA_DIR = Path(os.environ.get("SYNCED_DATA_DATA_DIR", "data/.apps/synced-data"))

# Listen port. Defaults to this app's assigned port but is overridable via
# the ``SYNCED_DATA_PORT`` env var so an editing agent can boot a throwaway
# instance on a spare port next to the live one (see the update-app skill).
# Never hardcode the port at the ``run_simple`` call, or the override is bypassed.
PORT = int(os.environ.get("SYNCED_DATA_PORT", "8081"))

# The browser-side modules the workspace shell builds and every app serves from
# its own origin: the app contract (how a page talks to the shell framing it) and
# the element context menu (the right-click menu whose last rows hand the
# clicked element to a chat). A module import is a fetch without cookies, which
# the forwarder refuses across origins, so they are served here rather than from
# the shell. Relative to the repo root the service runs from, like DATA_DIR.
SHELL_STATIC_MODULES_DIR = Path(
    "system/apps/system_interface/imbue/system_interface/static/_static"
)
# The page kit's stylesheet rides the same route: it gives the plain page the workspace's standard look. The page
# deliberately does not load the kit's script, so it keeps that look whatever theme the workspace wears.
SHELL_STATIC_MODULE_TYPES = {
    "app_contract.js": "text/javascript",
    "context_menu.js": "text/javascript",
    "workspace_theme.css": "text/css",
}

# The page and its own script and stylesheet, shipped beside this module.
ASSETS_DIR = Path(__file__).parent / "assets"
PAGE_ASSET_TYPES = {"app.js": "text/javascript", "app.css": "text/css"}

# The script every page serves (keep it on every page): it connects the page to
# the shell, reports where the page is on the handshake so the shell can reopen
# this app's window at the same place, and installs the element context menu.
# A page visited outside the shell runs it harmlessly: nothing arrives, and the
# menu's Explain and Modify rows grey out.
SHELL_PAGE_SCRIPT_BODY = """
  import { connectToShell } from "/_static/app_contract.js";
  import { installElementContextMenu } from "/_static/context_menu.js";
  let handshake = null;
  const connection = connectToShell({
    onHandshake: (received) => {
      handshake = received;
      connection.location(location.pathname + location.search, document.title);
    },
  });
  installElementContextMenu({ connection, handshake: () => handshake });
  // The page's own script starts a chat about a failed sync through it ("Debug in a chat" in a sync's log).
  window.shellConnection = connection;
"""
SHELL_PAGE_SCRIPT = f'<script type="module">{SHELL_PAGE_SCRIPT_BODY}</script>'


def inline_script_source(body: str) -> str:
    """The Content-Security-Policy source admitting one inline <script> whose body is exactly ``body``."""
    return (
        "'sha256-"
        + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        + "'"
    )


# Every HTML page is served under this policy (the app is reachable from the
# internet once the workspace is shared): scripts only from this origin plus the
# inline blocks listed here by hash, fetches, sockets and images only from this
# origin, inline styles, frames of any http(s) page, no plugins. Anything else a
# page pulls in (a CDN script, Google Fonts, an image hosted elsewhere, a
# third-party API called from the browser) is blocked until its origin is added
# to the matching directive; a new inline <script> needs its
# ``inline_script_source`` added.
# The browser posts every block to ``/_csp-report`` below, which logs it on
# stderr (the supervisor log), so a blocked resource is never silent; the
# ``'report-sample'`` makes the browser include where a blocked inline script
# is and how it starts, since the report otherwise names it only as "inline".
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    f"script-src 'self' 'report-sample' {inline_script_source(SHELL_PAGE_SCRIPT_BODY)}; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-src http: https:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; "
    "report-uri /_csp-report"
)
BROWSER_EXTENSION_SCHEMES = (
    "chrome-extension:",
    "moz-extension:",
    "safari-web-extension:",
)


class SyncRequest(FrozenModel):
    """Which source to sync."""

    source_id: str | None = Field(
        default=None, description="The source to sync, or null to sync every source"
    )


class SyncResponse(FrozenModel):
    """The syncs that were started."""

    request_ids: list[str] = Field(
        description="One sync request id per source being synced"
    )


class HealthResponse(FrozenModel):
    """What the health probe answers."""

    status: str = Field(description="Always 'ok'")


# What every route exchanges, which the app's API document publishes and every parse and answer
# is checked against (build-app skill, "The app describes its own API"): a route that reads or
# answers JSON names its pydantic models here and uses ``parse_request_body`` and
# ``model_response``; a page, a file or a stream is declared schemaless with the reason.
ROUTE_TABLE: RouteTable = {
    ("GET", "/"): SchemalessRoute(reason="the app's page"),
    ("GET", "/_static/{basename}"): SchemalessRoute(
        reason="a browser-side module the shell builds"
    ),
    ("GET", "/health"): RouteModels(response_model=HealthResponse),
    ("GET", "/api/library"): RouteModels(response_model=LibraryResponse),
    ("GET", "/api/syncs/{request_id}/log"): RouteModels(response_model=SyncLogResponse),
    ("GET", "/api/syncs/{request_id}/log.txt"): SchemalessRoute(
        reason="one sync's whole log as a plain-text file to download"
    ),
    ("POST", "/api/sync"): RouteModels(
        request_model=SyncRequest, response_model=SyncResponse, success_status=202
    ),
    ("GET", "/api/accounts"): RouteModels(response_model=ConnectedAccounts),
    ("GET", "/api/sources/{source_id}/details"): RouteModels(response_model=SourceDetails),
    ("GET", "/api/sources/{source_id}/used-by"): RouteModels(response_model=UsedBy),
    ("PUT", "/api/sources/{source_id}/settings"): RouteModels(request_model=SettingsUpdate, response_model=SourceSettings),
    ("POST", "/api/sources/{source_id}/disconnect"): RouteModels(response_model=Disconnected),
    ("GET", "/api/records/{source}/profile"): RouteModels(response_model=Profile),
    ("GET", "/api/records/{source}/fields"): RouteModels(response_model=Fields),
    ("GET", "/api/records/{source}/rows"): RouteModels(response_model=Records),
    ("GET", "/api/records/{source}/record"): RouteModels(response_model=RecordDetail),
    ("GET", "/api/apps/email/messages"): RouteModels(response_model=EmailPage),
    ("GET", "/api/apps/email/senders"): RouteModels(response_model=EmailSenders),
    ("GET", "/api/apps/email/threads/{thread}"): RouteModels(response_model=EmailThread),
    ("GET", "/api/apps/calendar/calendars"): RouteModels(response_model=Calendars),
    ("GET", "/api/apps/calendar/events"): RouteModels(response_model=CalendarEventPage),
    ("GET", "/api/apps/calendar/event"): RouteModels(response_model=CalendarEventDetail),
    ("GET", "/api/apps/strava/summary"): RouteModels(response_model=StravaSummary),
    ("GET", "/api/apps/strava/activities"): RouteModels(response_model=StravaPage),
    ("GET", "/api/apps/strava/activity"): RouteModels(response_model=StravaActivityDetail),
    ("GET", "/api/services"): RouteModels(response_model=ServiceCatalog),
    ("GET", "/api/copying"): RouteModels(response_model=CopyingStates),
    ("POST", "/api/copying"): RouteModels(request_model=StartCopying, response_model=CopyingState, success_status=202),
    ("POST", "/api/connection-requests"): RouteModels(
        request_model=ConnectionRequest, response_model=FiledConnectionRequest, success_status=201
    ),
    ("GET", "/app.js"): SchemalessRoute(reason="the page's own script"),
    ("GET", "/app.css"): SchemalessRoute(reason="the page's own stylesheet"),
    ("POST", "/_csp-report"): SchemalessRoute(
        reason="the browser's report of what the page's policy blocked"
    ),
}

app = Flask("synced_data", static_folder=None)
# The app describes its own API: an OpenAPI document of every route below, served at the
# manifest's api_schema_path.
register_api_schema_route(
    app,
    DEFAULT_API_SCHEMA_PATH,
    title="Synced data",
    description=(
        "The person's connected accounts and the data copied from each: every copied record, what each connection "
        "may do, what it copies, its syncs, and connecting new services."
    ),
    route_table=ROUTE_TABLE,
)


@app.after_request
def add_content_security_policy(response: Response) -> Response:
    if response.mimetype == "text/html":
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    return response


@app.route("/")
def index() -> Response:
    """The app's page: each source, its size, and whether it is syncing."""
    page = (ASSETS_DIR / "index.html").read_text(encoding="utf-8")
    return Response(
        page.replace("<!--SHELL_PAGE_SCRIPT-->", SHELL_PAGE_SCRIPT),
        mimetype="text/html",
        headers={"Cache-Control": "no-cache"},
    )


@app.route("/app.js")
@app.route("/app.css")
def page_asset() -> Response:
    """The page's own script or stylesheet."""
    basename = request.path.lstrip("/")
    response = send_file(
        (ASSETS_DIR / basename).absolute(), mimetype=PAGE_ASSET_TYPES[basename]
    )
    response.headers["Cache-Control"] = "no-cache"
    return response


def _sample() -> Sample | None:
    """The sample data, when the page shows it rather than the person's own (sample.py says when)."""
    return sample() if is_sample_active(DATA_DIR) else None


_NOT_IN_SAMPLE = "The sample data has no such view."


@app.route("/api/library")
def library() -> Response:
    """Every source of synced data, how much space each takes, and whether any is syncing now. With no data of the
    workspace's own, made-up sample data, marked ``is_sample``."""
    shown = _sample()
    return model_response(shown.library() if shown else read_library())


@app.route("/api/syncs/<request_id>/log")
def sync_log(request_id: str) -> Response:
    """What one sync did: how each stage ended and the lines it wrote at ``?level=`` (error, warn, info, debug or
    trace; error when not given) and above, or at exactly the levels ``?levels=`` lists (comma-separated)."""
    shown = _sample()
    if shown:
        sample_log = shown.sync_log(request_id)
        return model_response(sample_log) if sample_log else error_response("No sync with that id.", 404)
    levels = request.args.get("levels")
    try:
        log = read_sync_log(
            request_id,
            min_level=request.args.get("level", "error"),
            only_levels=tuple(levels.split(",")) if levels else None,
        )
    except UnknownSyncError as error:
        return error_response(str(error), 404)
    return model_response(log)


@app.route("/api/syncs/<request_id>/log.txt")
def sync_log_download(request_id: str) -> Response:
    """One sync's whole log, detailed lines included, as a plain-text file to download."""
    shown = _sample()
    if shown:
        sample_log = shown.sync_log(request_id)
        if sample_log is None:
            return Response("No sync with that id.", status=404, mimetype="text/plain")
        return Response("\n".join(f"{line.at} {line.level.upper()} {line.message}" for line in sample_log.lines), mimetype="text/plain")
    try:
        text = sync_log_text(request_id)
    except UnknownSyncError as error:
        return Response(str(error), status=404, mimetype="text/plain")
    response = Response(text, mimetype="text/plain")
    response.headers["Content-Disposition"] = (
        f'attachment; filename="sync-{request_id}.log"'
    )
    return response


@app.route("/api/sync", methods=["POST"])
def sync() -> Response:
    """Start syncing one source, or every source when none is named; a sync already running is not started twice."""
    body = parse_request_body(SyncRequest)
    shown = _sample()
    if shown:
        return model_response(SyncResponse(request_ids=shown.start_sync(body.source_id)), 202)
    try:
        request_ids = start_sync(body.source_id)
    except UnknownSourceError as error:
        return error_response(str(error), 404)
    except SyncStartError as error:
        return error_response(str(error), 503)
    logger.info("Started sync of {}: {}", body.source_id or "every source", request_ids)
    return model_response(SyncResponse(request_ids=request_ids), 202)


# Connecting services, as Files' Add connection does it (system/apps/files/src/files_app/server.py).
_CATALOG_MAX_AGE_SECONDS = 3600.0
_catalog_lock = threading.Lock()
_catalog_read: list[tuple[float, ServiceCatalog]] = []


def _current_catalog() -> ServiceCatalog:
    with _catalog_lock:
        if _catalog_read and time.monotonic() - _catalog_read[0][0] < _CATALOG_MAX_AGE_SECONDS:
            return _catalog_read[0][1]
        listed = read_catalog()
        _catalog_read[:] = [(time.monotonic(), listed)]
        return listed


def _is_owner() -> bool:
    """Whether the workspace's owner asked: a request with no identity header came from inside the workspace."""
    header = request.headers.get("X-Imbue-Identity")
    if header is None or not header.strip():
        return True
    try:
        return json.loads(header).get("owner") is True
    except (ValueError, AttributeError):
        return False


# What Synced data keeps of Gmail, Google Calendar and Strava, read only, as Files' connected app views read it
# (system/apps/files/src/files_app/server.py).
_search = SyncedDataSearch(LIBRARY_ROOT / "system" / "api-token")
_calendar = CalendarSearch(_search)
_strava = StravaActivities(LIBRARY_ROOT / "strava" / "ingest" / "activities.sqlite")


# Each source's copied records as data (records.py).
_records = RecordsReader(_search)


def _records_answer(source: str, read) -> Response:  # type: ignore[no-untyped-def]
    try:
        return model_response(read())
    except UnknownSource:
        return error_response(f"Synced data has no records view of {source}.", 404)
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/sources/<source_id>/details")
def source_details(source_id: str) -> Response:
    """A source's settings (how far back, big messages, which calendars, whether it keeps syncing), what it may do in
    its account, and for a calendar every calendar the account has."""
    shown = _sample()
    if shown:
        sample_details = shown.details(source_id)
        return model_response(sample_details) if sample_details else error_response(f"There's no source called {source_id!r}.", 404)
    try:
        return model_response(read_details(source_id, _search))
    except UnknownSettingsSource as error:
        return error_response(str(error), 404)
    except SettingsError as error:
        return error_response(str(error), 503)


@app.route("/api/sources/<source_id>/used-by")
def source_used_by(source_id: str) -> Response:
    """The workspace's apps that read a source's copied data: each one's name, icon, what it is for and what it
    reads. Worked out from the apps' own code, at most once a minute."""
    if _sample():
        return model_response(used_by(source_id, source_id))
    try:
        kind = read_settings(source_id)[0]
    except UnknownSettingsSource as error:
        return error_response(str(error), 404)
    except SettingsError as error:
        return error_response(str(error), 503)
    return model_response(used_by(source_id, kind))


@app.route("/api/sources/<source_id>/settings", methods=["PUT"])
def source_settings(source_id: str) -> Response:
    """Change what a source copies, or pause and resume it. The sync engine checks the change before it is written;
    a 502 says it refused. Only the workspace's owner may change it."""
    body = parse_request_body(SettingsUpdate)
    if not _is_owner():
        return error_response("Only the workspace's owner can change what's synced.", 403)
    shown = _sample()
    if shown:
        saved = shown.save_settings(source_id, body)
        return model_response(saved) if saved else error_response(f"There's no source called {source_id!r}.", 404)
    try:
        return model_response(save_settings(source_id, body))
    except UnknownSettingsSource as error:
        return error_response(str(error), 404)
    except SettingsError as error:
        return error_response(str(error), 502)


@app.route("/api/sources/<source_id>/disconnect", methods=["POST"])
def source_disconnect(source_id: str) -> Response:
    """Stop copying a source: it leaves the sync engine's config and its copy is set aside, not deleted, under the
    app's data folder. The account and its connection in Imbue Studio are not touched. Only the owner may do it."""
    if not _is_owner():
        return error_response("Only the workspace's owner can disconnect a source.", 403)
    shown = _sample()
    if shown:
        gone = shown.disconnect(source_id)
        return model_response(gone) if gone else error_response(f"There's no source called {source_id!r}.", 404)
    try:
        return model_response(disconnect(source_id, DATA_DIR))
    except UnknownSettingsSource as error:
        return error_response(str(error), 404)
    except SettingsError as error:
        return error_response(str(error), 502)


@app.route("/api/records/<source>/profile")
def records_profile(source: str) -> Response:
    """How many records a source holds, the days they span, and how many fall in each week, month or year."""
    shown = _sample()
    if shown:
        sample_profile = shown.profile(source)
        return model_response(sample_profile) if sample_profile else error_response(_NOT_IN_SAMPLE, 404)
    return _records_answer(source, lambda: _records.profile(source))


@app.route("/api/records/<source>/fields")
def records_fields(source: str) -> Response:
    """Every field a source's records carry -- the table's columns and the raw record's keys -- and how many have it."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    return _records_answer(source, lambda: _records.fields(source))


@app.route("/api/records/<source>/rows")
def records_rows(source: str) -> Response:
    """A page of a source's records as table rows, newest first, narrowed by ``q``."""
    offset = _offset()
    if offset is None:
        return error_response("offset must be a whole number.", 400)
    since = request.args.get("from") or None
    until = request.args.get("until") or None
    day = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if any(value is not None and not day.match(value) for value in (since, until)):
        return error_response("from and until are days, as YYYY-MM-DD.", 400)
    shown = _sample()
    if shown:
        sample_rows = shown.records(source, request.args.get("q", ""), offset, since, until)
        return model_response(sample_rows) if sample_rows else error_response(_NOT_IN_SAMPLE, 404)
    return _records_answer(source, lambda: _records.records(source, request.args.get("q", ""), offset, since, until))


@app.route("/api/records/<source>/record")
def records_record(source: str) -> Response:
    """One record whole: every column, the raw record as the service sent it, and a link back to it."""
    record_id = request.args.get("id", "")
    if record_id == "":
        return error_response("Name the record with id.", 400)
    shown = _sample()
    if shown:
        sample_record = shown.record(source, record_id)
        return model_response(sample_record) if sample_record else error_response("That record isn't in the sample.", 404)
    return _records_answer(source, lambda: _records.record(source, record_id))


def _offset() -> int | None:
    try:
        return int(request.args.get("offset", "0"))
    except ValueError:
        return None


@app.route("/api/apps/email/messages")
def email_messages() -> Response:
    """The emails copied from Gmail that a search and its filters leave, newest first, a page at a time."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    text = request.args.get("q", "")
    query = email_query(text, request.args.get("mailbox"), request.args.get("sender"), request.args.get("since"))
    offset = _offset()
    if offset is None:
        return error_response("offset must be a whole number.", 400)
    try:
        return model_response(_search.emails(query, is_ranked=bool(text.strip()), offset=offset))
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/email/senders")
def email_senders() -> Response:
    """Who wrote the most of the emails copied from Gmail, most first."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    try:
        return model_response(_search.email_senders())
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/email/threads/<thread>")
def email_thread(thread: str) -> Response:
    """One conversation copied from Gmail, rendered, with a link back to Gmail."""
    shown = _sample()
    if shown:
        sample_thread = shown.email_thread(thread)
        return model_response(sample_thread) if sample_thread else error_response("That conversation isn't in the sample.", 404)
    if not is_document_id(thread):
        return error_response("That isn't a conversation's id.", 400)
    try:
        return model_response(_search.email_thread(thread))
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/calendar/calendars")
def calendar_calendars() -> Response:
    """The calendars copied from Google Calendar, with each one's colour, and the days the events cover."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    try:
        return model_response(_calendar.calendars())
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/calendar/events")
def calendar_events() -> Response:
    """The events copied from Google Calendar that a search and its filters leave, a page at a time."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    moments = [request.args.get("from") or None, request.args.get("until") or None]
    if any(moment is not None and not is_utc_moment(moment) for moment in moments):
        return error_response("from and until are UTC moments, as YYYY-MM-DDTHH:MM:SSZ.", 400)
    offset = _offset()
    if offset is None:
        return error_response("offset must be a whole number.", 400)
    try:
        return model_response(
            _calendar.events(
                request.args.get("q", ""),
                request.args.get("calendar") or None,
                moments[0],
                moments[1],
                request.args.get("order") == "newest",
                offset,
            )
        )
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/calendar/event")
def calendar_event() -> Response:
    """One event copied from Google Calendar in full, with a link back and the raw record."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    event_id = request.args.get("id", "")
    if event_id == "":
        return error_response("Name the event with id.", 400)
    try:
        return model_response(_calendar.event(event_id))
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/strava/summary")
def strava_summary() -> Response:
    """Each sport copied from Strava, most done first, and each year with an activity."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    try:
        return model_response(_strava.summary())
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/strava/activities")
def strava_activities() -> Response:
    """The activities copied from Strava that a search and its filters leave, latest first, with their totals."""
    if _sample():
        return error_response(_NOT_IN_SAMPLE, 404)
    offset = _offset()
    if offset is None:
        return error_response("offset must be a whole number.", 400)
    try:
        return model_response(
            _strava.activities(
                request.args.get("q", ""),
                request.args.get("sport") or None,
                request.args.get("from") or None,
                request.args.get("until") or None,
                offset,
            )
        )
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/apps/strava/activity")
def strava_activity() -> Response:
    """One activity copied from Strava in full, with its link to Strava and the raw record."""
    shown = _sample()
    if shown:
        sample_activity = shown.strava_activity(request.args.get("id", ""))
        return model_response(sample_activity) if sample_activity else error_response("That activity isn't in the sample.", 404)
    activity_id = request.args.get("id", "")
    if not activity_id.isdigit():
        return error_response("Name the activity with its id.", 400)
    try:
        return model_response(_strava.activity(activity_id))
    except AppDataUnavailableError as error:
        return error_response(str(error), 503)


@app.route("/api/accounts")
def accounts() -> Response:
    """The outside accounts this workspace may reach (Slack, Gmail, Strava, ...) and what it may do in each."""
    shown = _sample()
    if shown:
        return model_response(shown.accounts())
    try:
        return model_response(read_accounts())
    except GatewayError as error:
        return error_response(f"Couldn't read your connected accounts: {error}", 502)


@app.route("/api/services")
def services() -> Response:
    """Every service this workspace can be connected to, ordered by name, and the permission connecting it asks for."""
    try:
        return model_response(_current_catalog())
    except GatewayError as error:
        return error_response(f"Couldn't read the services you can connect: {error}", 502)


@app.route("/api/connection-requests", methods=["POST"])
def connection_requests() -> Response:
    """Ask Imbue Studio to connect a service, or another account of one: a permission request the user approves in
    Studio. Answers the request's id, which Studio's approval card opens on."""
    body = parse_request_body(ConnectionRequest)
    if not _is_owner():
        return error_response("Only the workspace's owner can connect a service to it.", 403)
    try:
        offer = next((offer for offer in _current_catalog().services if offer.service == body.service), None)
        if offer is None:
            return error_response(f"This workspace can't be connected to {body.service}.", 404)
        filed = file_connection_request(offer, (body.account or "").strip() or None)
    except GatewayError as error:
        return error_response(f"Couldn't ask Imbue Studio to connect it: {error}", 502)
    return model_response(filed, 201)


@app.route("/api/copying")
def copying_states() -> Response:
    """Where setting up each source started from this page stands: getting syncing ready, adding the source, starting
    its first sync, done, or failed and why."""
    return model_response(copying.states())


@app.route("/api/copying", methods=["POST"])
def copying_start() -> Response:
    """Start copying a connected account (Gmail, Google Calendar, Slack or Strava) with no chat: syncing is set up the
    first time, the source is added, and its first sync starts. Answers at once with where it stands; the page follows
    it at GET /api/copying. Once the store names a source of the person's own, the sample data gives way to it."""
    body = parse_request_body(StartCopying)
    if not _is_owner():
        return error_response("Only the workspace's owner can start copying an account.", 403)
    try:
        return model_response(copying.start(body.service), 202)
    except CopyingError as error:
        return error_response(str(error), 404)


@app.route("/_csp-report", methods=["POST"])
def content_security_policy_report() -> Response:
    """Where the browser reports what the page's security policy blocked."""
    body = request.get_json(force=True, silent=True)
    report = body.get("csp-report") if isinstance(body, dict) else None
    if not isinstance(report, dict):
        return Response(status=204)
    blocked, page, source, directive, line, sample = (
        str(report.get(key, ""))[:500]
        for key in (
            "blocked-uri",
            "document-uri",
            "source-file",
            "effective-directive",
            "line-number",
            "script-sample",
        )
    )
    # A block caused by a browser extension is the policy doing its job and is not logged.
    if blocked.startswith(BROWSER_EXTENSION_SCHEMES) or source.startswith(
        BROWSER_EXTENSION_SCHEMES
    ):
        return Response(status=204)
    # An inline script or style is reported as "inline": say where it is and how it starts instead.
    where = f" at {source}:{line}" if source and line else ""
    starting = f" starting {sample!r}" if sample else ""
    remedy = (
        "add its inline_script_source to CONTENT_SECURITY_POLICY if the page needs it"
        if blocked == "inline"
        else "add its origin to CONTENT_SECURITY_POLICY if the page needs it"
    )
    logger.error(
        "Content-Security-Policy blocked {!r} on {!r} ({}){}{}; {}",
        blocked,
        page,
        directive,
        where,
        starting,
        remedy,
    )
    return Response(status=204)


@app.route("/_static/<basename>")
def shell_module(basename: str) -> Response:
    """One of the browser-side files the workspace shell builds and every app serves from its own origin."""
    # The shell-built files and nothing else: a name that is not one of
    # them is a 404, so this route can never read outside that directory.
    mimetype = SHELL_STATIC_MODULE_TYPES.get(basename)
    if mimetype is None:
        abort(404)
    module_path = SHELL_STATIC_MODULES_DIR / basename
    if not module_path.is_file():
        abort(404)
    # Flask resolves a relative path against the app's own directory, not the cwd.
    response = send_file(module_path.absolute(), mimetype=mimetype)
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/health")
def health() -> Response:
    """Whether the app is up."""
    return model_response(HealthResponse(status="ok"))


def main() -> None:
    setup_logging()
    run_simple(
        "127.0.0.1", PORT, app, threaded=True, use_reloader=False, use_debugger=False
    )


if __name__ == "__main__":
    main()
