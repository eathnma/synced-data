"""Files' app_data.py (system/apps/files/src/files_app/app_data.py), brought into Synced data: what the sync
engine's search service and stores say about Gmail and Google Calendar. Its HTTP client is the standard library's, so
Synced data needs no new dependency.
"""
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import urllib.error
import urllib.parse
import urllib.request

from imbue.imbue_common.frozen_model import FrozenModel

DATALIB_API: Final[str] = "http://127.0.0.1:8731"
_SEARCH_APPLET: Final[str] = "/applet/unified_grid_and_search_index"
# Free text loads nothing on a running service, but a first search after it starts can take a while.
_TIMEOUT_SECONDS: Final[float] = 30.0
PAGE_SIZE: Final[int] = 50

# Each mailbox the Gmail view filters by, by the label Synced data keeps on the messages in it.
MAILBOX_LABELS: Final[Mapping[str, str]] = {
    "inbox": "Inbox",
    "primary": "Category Personal",
    "promotions": "Category Promotions",
    "updates": "Category Updates",
    "social": "Category Social",
    "sent": "Sent",
    "starred": "Starred",
    "important": "Important",
    "spam": "Spam",
}
# Each "since" the views filter by, as the search writes a time before now.
SINCE_TERMS: Final[Mapping[str, str]] = {"7d": "-7d", "30d": "-30d", "90d": "-90d", "365d": "-365d"}

_DOCUMENT_ID: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# A label as a rendered email's header line names it: Gmail's own (Inbox, Sent, ...) and its categories.
_LABEL: Final[str] = r"(?:Category\s+\w+|Inbox|Important|Spam|Sent|Starred|Drafts|Unread|Trash|[A-Z][A-Z_]{2,})"
# The header line a search's snippet of an email starts with when the words matched there: who sent it, when, to whom,
# and its labels, before the email's own words.
_SNIPPET_HEADER: Final[re.Pattern[str]] = re.compile(
    r"^(?:[^<>]*<[^<>]+>\s+)?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?\s+"
    r"(?:To\s+\S+\s+)?(?:Cc\s+\S+\s+)?"
    rf"(?:🏷\s+{_LABEL}(?:\s+·\s+{_LABEL})*\s*)?"
)
# The grid index the search service keeps, which counts the emails by who wrote them.
_GRID_STORE: Final[str] = "unified_grid_and_search_index/unified_grid_and_search_index/db.sqlite"
_TOP_SENDERS_SQL: Final[str] = (
    "SELECT author, count(*) AS n FROM grid_rows WHERE provider = :provider AND is_document = 0 AND author != :empty "
    "GROUP BY author ORDER BY n DESC LIMIT 60"
)


class AppDataUnavailableError(Exception):
    """Synced data's search service could not answer: not running, no token, or a refusal."""


class SyncStarted(FrozenModel):
    """The syncs a sync of everything opened, one per app."""

    requests: tuple[str, ...]


class SyncRequest(FrozenModel):
    """Which app to sync, as Synced data names its data (email, calendar, strava); every app when None."""

    source: str | None = None


class SyncStatus(FrozenModel):
    is_syncing: bool
    # The apps (as Synced data names their data) a sync is running for.
    syncing: tuple[str, ...] = ()
    # The apps (as Synced data names their data: email, calendar, strava) whose latest sync failed.
    failed: tuple[str, ...]


class EmailMessage(FrozenModel):
    """One email, as its row in the Gmail view lists it."""

    id: str
    # The conversation it is part of, which opens when the row is chosen.
    thread: str
    subject: str
    sender: str
    snippet: str
    sent_at: str
    # Where it is in Gmail.
    url: str | None


class EmailPage(FrozenModel):
    messages: tuple[EmailMessage, ...]
    total: int
    # Where the next page starts, or None on the last one.
    next_offset: int | None


class EmailSender(FrozenModel):
    name: str
    count: int


class EmailSenders(FrozenModel):
    senders: tuple[EmailSender, ...]


class EmailThread(FrozenModel):
    """A conversation, rendered: markdown with the sync engine's HTML shapes in it (a person, a time, a section)."""

    id: str
    subject: str
    account: str | None
    url: str | None
    body: str


def is_document_id(value: str) -> bool:
    return _DOCUMENT_ID.match(value) is not None


def snippet_text(snippet: str) -> str:
    """An email's snippet without the header line a search's match may start it with."""
    return _SNIPPET_HEADER.sub("", snippet, count=1)


def _quoted(value: str) -> str:
    """A value the query language reads as one, whatever spaces it has."""
    return '"' + value.replace('"', "").strip() + '"'


def email_query(text: str, mailbox: str | None, sender: str | None, since: str | None) -> str:
    """The search that lists the emails the view's search box and filters leave, one row an email."""
    terms = ["source:email", "-is:document"]
    if mailbox is not None and mailbox in MAILBOX_LABELS:
        terms.append(f"label:{_quoted(MAILBOX_LABELS[mailbox])}")
    if sender:
        terms.append(f"from:{_quoted(sender)}")
    if since is not None and since in SINCE_TERMS:
        terms.append(f"after:{SINCE_TERMS[since]}")
    if text.strip():
        terms.append(text.strip())
    return " ".join(terms)


class _HttpError(Exception):
    pass


class _Answer:
    def __init__(self, status_code: int, body: bytes) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> object:
        return json.loads(self._body.decode() or "null")


class _Client:
    """The few calls the search service needs, over the standard library."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout

    def request(
        self,
        method: str,
        url: str,
        params: Mapping[str, str | int] | None = None,
        json: object | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> _Answer:
        if params:
            url = f"{url}?{urllib.parse.urlencode({key: str(value) for key, value in params.items()})}"
        sent = dict(headers or {})
        data = None
        if json is not None:
            sent["Content-Type"] = "application/json"
            data = _json_dumps(json).encode()
        request = urllib.request.Request(url, data=data, headers=sent, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return _Answer(response.status, response.read())
        except urllib.error.HTTPError as error:
            return _Answer(error.code, error.read())
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise _HttpError(str(error)) from error


def _json_dumps(value: object) -> str:
    return json.dumps(value)


class SyncedDataSearch:
    """The sync engine's search service, as Files asks it."""

    def __init__(self, token_path: Path, base_url: str = DATALIB_API, client: _Client | None = None) -> None:
        self._token_path = token_path
        self._base_url = base_url.rstrip("/")
        self._client = client or _Client(timeout=_TIMEOUT_SECONDS)

    def _get(self, path: str, params: Mapping[str, str | int] | None = None) -> object:
        return self._ask("GET", path, params=params)

    def _ask(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        body: object | None = None,
        prefix: str = _SEARCH_APPLET,
    ) -> object:
        try:
            token = self._token_path.read_text().strip()
        except OSError as error:
            raise AppDataUnavailableError("Synced data isn't set up in this workspace yet.") from error
        try:
            response = self._client.request(
                method,
                f"{self._base_url}{prefix}{path}",
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
        except _HttpError as error:
            raise AppDataUnavailableError("Synced data isn't running, so its data can't be read right now.") from error
        if response.status_code == 404:
            raise AppDataUnavailableError("That isn't in your synced data.")
        if response.status_code >= 400:
            raise AppDataUnavailableError(f"Synced data couldn't answer ({response.status_code}).")
        try:
            return response.json()
        except ValueError as error:
            raise AppDataUnavailableError("Synced data answered with something that isn't data.") from error

    def sync(self, source: str | None) -> SyncStarted:
        """Ask the sync engine to sync ``source`` (as Synced data names an app's data), or every app it keeps data of
        when None: each download, then its render and the search index. A sync already running for an app is not
        started twice; it runs once more when it ends."""
        body: dict[str, object] = {"by": "Files"}
        if source is not None:
            body["roots"] = [f"{source}/ingest"]
        answer = self._ask("POST", "/api/requests", body=body, prefix="")
        requests = answer if isinstance(answer, list) else []
        return SyncStarted(
            requests=tuple(
                str(request["id"]) for request in requests if isinstance(request, dict) and request.get("id")
            )
        )

    def sync_status(self) -> SyncStatus:
        """Whether a sync is running, and the apps whose last sync failed."""
        answer = self._ask("GET", "/api/requests", prefix="")
        requests = [request for request in (answer if isinstance(answer, list) else []) if isinstance(request, dict)]
        latest_by_root: dict[str, str] = {}
        # Open requests come first, then the newest closed ones: the first state seen for a root is its latest.
        for request in requests:
            for root in request.get("roots") or []:
                if isinstance(root, str):
                    latest_by_root.setdefault(root, str(request.get("state")))
        return SyncStatus(
            is_syncing=any(request.get("state") == "open" for request in requests),
            syncing=tuple(sorted(root.split("/")[0] for root, state in latest_by_root.items() if state == "open")),
            failed=tuple(sorted(root.split("/")[0] for root, state in latest_by_root.items() if state == "failed")),
        )

    def ask_sql(self, store: str, sql: str, params: Mapping[str, object]) -> dict[str, object]:
        """One ``SELECT`` over one of the sync engine's stores, read only: its answer's ``columns`` and ``rows``."""
        answer = self._ask("POST", "/sql", body={"store": store, "sql": sql, "params": dict(params), "limit": 1000})
        if not isinstance(answer, dict):
            raise AppDataUnavailableError("Synced data answered a query with something that isn't rows.")
        return answer

    def emails(self, query: str, is_ranked: bool, offset: int) -> EmailPage:
        params: dict[str, str | int] = {"q": query, "limit": PAGE_SIZE, "offset": max(offset, 0)}
        if not is_ranked:
            params["sort"] = "created_at:desc"
        answer = self._get("/search", params)
        if not isinstance(answer, dict):
            raise AppDataUnavailableError("Synced data answered the search with something that isn't a page.")
        refused = answer.get("refused")
        if refused:
            raise AppDataUnavailableError(f"The search couldn't be run: {refused}")
        rows = answer.get("rows")
        messages = tuple(
            EmailMessage(
                id=str(row.get("uuid") or ""),
                thread=str(row.get("conversation_uuid") or row.get("markdown_uuid") or ""),
                subject=str(row.get("conversation_name") or "(no subject)"),
                sender=str(row.get("author") or row.get("sender") or ""),
                snippet=snippet_text(str(row.get("snippet") or "")),
                sent_at=str(row.get("created_at") or ""),
                url=row.get("source_url") if isinstance(row.get("source_url"), str) else None,
            )
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict)
        )
        total = answer.get("total")
        next_offset = answer.get("next_offset")
        has_more = isinstance(next_offset, int) and isinstance(total, int) and next_offset < total
        return EmailPage(
            messages=messages,
            total=total if isinstance(total, int) else len(messages),
            next_offset=next_offset if has_more else None,
        )

    def email_senders(self) -> EmailSenders:
        """Who wrote the most emails, most first, by the name and address each signs with (as ``from:`` matches it)."""
        answer = self._ask(
            "POST",
            "/sql",
            body={"store": _GRID_STORE, "sql": _TOP_SENDERS_SQL, "params": {"provider": "email", "empty": ""}},
        )
        rows = answer.get("rows") if isinstance(answer, dict) else None
        senders = tuple(
            EmailSender(name=row[0], count=int(row[1]))
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, list) and len(row) == 2 and isinstance(row[0], str) and isinstance(row[1], int)
        )
        return EmailSenders(senders=senders)

    def email_thread(self, thread_id: str) -> EmailThread:
        answer = self._get(f"/chat/{thread_id}")
        if not isinstance(answer, dict) or not isinstance(answer.get("body"), str):
            raise AppDataUnavailableError("Synced data has no rendering of that conversation yet.")
        url = answer.get("source_url")
        account = answer.get("account")
        return EmailThread(
            id=thread_id,
            subject=str(answer.get("name") or "(no subject)"),
            account=account if isinstance(account, str) else None,
            url=url if isinstance(url, str) else None,
            body=answer["body"],
        )


# Google Calendar: every occurrence of every event in the window the sync engine keeps (30 days back to 400 ahead by
# default), one row each, with the moves and cancellations of a repeating event applied; and the calendars they are on.
_OCCURRENCES_STORE: Final[str] = "calendar/render_occurrences/occurrences.doltlite_db"
_CALENDARS_STORE: Final[str] = "calendar/ingest/entities.doltlite_db"
CALENDAR_PAGE_SIZE: Final[int] = 100
_EVENT_COLUMNS: Final[str] = (
    "id, calendar_id, title, start_time, end_time, start_utc, end_utc, all_day, status, "
    "json_extract(payload, '$.location') AS location"
)
# A moment as the occurrences store compares them: RFC 3339 in UTC, to the second.
_UTC_MOMENT: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class CalendarInfo(FrozenModel):
    id: str
    name: str
    color: str | None


class Calendars(FrozenModel):
    calendars: tuple[CalendarInfo, ...]
    # The days the synced events cover, as UTC moments; None when the sync has not said.
    window_from: str | None
    window_until: str | None


class CalendarEvent(FrozenModel):
    """One occurrence of an event, as the Google Calendar view lists it."""

    # The occurrence's key, which its details are asked by.
    id: str
    calendar: str
    title: str
    # In the event's own zone: RFC 3339, or a day (``YYYY-MM-DD``) for an all-day event, whose end is the day after.
    start: str
    end: str
    start_utc: str
    end_utc: str
    all_day: bool
    status: str
    location: str | None


class CalendarEventPage(FrozenModel):
    events: tuple[CalendarEvent, ...]
    total: int
    next_offset: int | None


class Attendee(FrozenModel):
    name: str | None
    email: str | None
    # Google's word for their answer: accepted, declined, tentative or needsAction.
    response: str | None
    is_organizer: bool


class CalendarEventDetail(FrozenModel):
    """An occurrence in full, from the event as Google keeps it."""

    event: CalendarEvent
    time_zone: str | None
    is_repeating: bool
    # As Google keeps it: often HTML.
    description: str | None
    attendees: tuple[Attendee, ...]
    organizer: str | None
    meeting_url: str | None
    # Where it is in Google Calendar.
    url: str | None
    # The occurrence as Google's API answers it, pretty-printed: the raw record the view's details came from.
    raw: str


def is_utc_moment(value: str) -> bool:
    return _UTC_MOMENT.match(value) is not None


def _like(text: str) -> str:
    """A LIKE pattern matching ``text`` anywhere, its own ``%`` and ``_`` taken literally (``ESCAPE '\\'``)."""
    escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _event_of(row: list[object]) -> CalendarEvent:
    event_id, calendar, title, start, end, start_utc, end_utc, all_day, status, location = row
    return CalendarEvent(
        id=str(event_id),
        calendar=str(calendar),
        title=str(title or "(no title)"),
        start=str(start or ""),
        end=str(end or ""),
        start_utc=str(start_utc or ""),
        end_utc=str(end_utc or ""),
        all_day=bool(all_day),
        status=str(status or "confirmed"),
        location=location if isinstance(location, str) and location.strip() else None,
    )


class CalendarSearch:
    """The Google Calendar view's reads, as SQL over the sync engine's stores through its search service."""

    def __init__(self, search: SyncedDataSearch) -> None:
        self._search = search

    def _rows(self, store: str, sql: str, params: Mapping[str, object]) -> list[list[object]]:
        answer = self._search.ask_sql(store, sql, params)
        rows = answer.get("rows")
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, list)]

    def calendars(self) -> Calendars:
        calendars = tuple(
            CalendarInfo(
                id=str(row[0]),
                name=str(row[1] or row[0]),
                color=row[2] if isinstance(row[2], str) else None,
            )
            for row in self._rows(
                _CALENDARS_STORE, "SELECT id, display_name, color FROM calendars ORDER BY display_name", {}
            )
            if len(row) == 3
        )
        window = self._rows(_OCCURRENCES_STORE, "SELECT from_utc, until_utc FROM occurrences_window", {})
        window_from, window_until = window[0] if window and len(window[0]) == 2 else [None, None]
        return Calendars(
            calendars=calendars,
            window_from=window_from if isinstance(window_from, str) else None,
            window_until=window_until if isinstance(window_until, str) else None,
        )

    def events(
        self,
        text: str,
        calendar: str | None,
        from_utc: str | None,
        until_utc: str | None,
        is_newest_first: bool,
        offset: int,
    ) -> CalendarEventPage:
        """The occurrences overlapping ``from_utc``..``until_utc`` on ``calendar`` whose title, place or description
        has ``text``, in time order (latest first when ``is_newest_first``), a page from ``offset``."""
        conditions: list[str] = []
        params: dict[str, object] = {}
        if from_utc is not None:
            conditions.append("end_utc > :from_utc")
            params["from_utc"] = from_utc
        if until_utc is not None:
            conditions.append("start_utc < :until_utc")
            params["until_utc"] = until_utc
        if calendar:
            conditions.append("calendar_id = :calendar")
            params["calendar"] = calendar
        if text.strip():
            conditions.append(
                "(title LIKE :text ESCAPE '\\' OR json_extract(payload, '$.location') LIKE :text ESCAPE '\\' "
                "OR json_extract(payload, '$.description') LIKE :text ESCAPE '\\')"
            )
            params["text"] = _like(text)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        order = "DESC" if is_newest_first else "ASC"
        start = max(offset, 0)
        rows = self._rows(
            _OCCURRENCES_STORE,
            f"SELECT {_EVENT_COLUMNS} FROM occurrences{where} ORDER BY start_utc {order}, title "
            f"LIMIT {CALENDAR_PAGE_SIZE} OFFSET {start}",
            params,
        )
        counted = self._rows(_OCCURRENCES_STORE, f"SELECT count(*) FROM occurrences{where}", params)
        total = counted[0][0] if counted and counted[0] and isinstance(counted[0][0], int) else len(rows)
        events = tuple(_event_of(row) for row in rows if len(row) == 10)
        next_offset = start + len(events)
        return CalendarEventPage(events=events, total=total, next_offset=next_offset if next_offset < total else None)

    def event(self, event_id: str) -> CalendarEventDetail:
        rows = self._rows(
            _OCCURRENCES_STORE,
            f"SELECT {_EVENT_COLUMNS}, time_zone, series_id, json(payload) FROM occurrences WHERE id = :id",
            {"id": event_id},
        )
        if not rows or len(rows[0]) != 13:
            raise AppDataUnavailableError("That event isn't in your synced calendar.")
        row = rows[0]
        time_zone, series_id, payload_text = row[10], row[11], row[12]
        try:
            payload = json.loads(payload_text) if isinstance(payload_text, str) else {}
        except ValueError:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        attendees_raw = payload.get("attendees")
        attendee_entries: list[Any] = attendees_raw if isinstance(attendees_raw, list) else []
        attendees = tuple(
            Attendee(
                name=entry.get("displayName") if isinstance(entry.get("displayName"), str) else None,
                email=entry.get("email") if isinstance(entry.get("email"), str) else None,
                response=entry.get("responseStatus") if isinstance(entry.get("responseStatus"), str) else None,
                is_organizer=entry.get("organizer") is True,
            )
            for entry in attendee_entries
            if isinstance(entry, dict)
        )
        organizer = payload.get("organizer") if isinstance(payload.get("organizer"), dict) else {}
        meeting_url = payload.get("hangoutLink") if isinstance(payload.get("hangoutLink"), str) else None
        conference_raw = payload.get("conferenceData")
        conference: dict[str, Any] = conference_raw if isinstance(conference_raw, dict) else {}
        entry_points = conference.get("entryPoints")
        for entry_point in entry_points if isinstance(entry_points, list) else []:
            if meeting_url is None and isinstance(entry_point, dict) and entry_point.get("entryPointType") == "video":
                uri = entry_point.get("uri")
                meeting_url = uri if isinstance(uri, str) else None
        description = payload.get("description")
        url = payload.get("htmlLink")
        return CalendarEventDetail(
            event=_event_of(row[:10]),
            time_zone=time_zone if isinstance(time_zone, str) else None,
            is_repeating=isinstance(series_id, str) and series_id != "",
            description=description if isinstance(description, str) and description.strip() else None,
            attendees=attendees,
            organizer=(organizer.get("displayName") or organizer.get("email")) if organizer else None,
            meeting_url=meeting_url,
            url=url if isinstance(url, str) else None,
            raw=json.dumps(payload, indent=2, ensure_ascii=False),
        )
