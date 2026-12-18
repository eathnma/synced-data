"""Sample data: a made-up person's Gmail, Google Calendar, Slack and Strava, for a workspace with no data of its own.

A workspace made from a shared template has none of the sharer's data: the sync engine's store lives under ``data/``,
which is never published. Rather than an empty page, Synced data then shows this sample, so the shell reads as it
will once real accounts are connected, with a notice saying so. Every name, address, company, message, event and
workout here is invented (addresses are on ``.example`` domains, which can't belong to anyone). Nothing is read from
the person's accounts or store, and nothing is written there.

The sample is built from a fixed seed, its dates counted back from today, so it always looks recent and is the same
on every run. Changes made to it in the page (a setting, a pause, a sync, a disconnect) are kept in memory only.

It shows when ``SYNCED_DATA_SAMPLE`` is ``1`` (``0`` never shows it), when the app's data folder holds a file named
``sample-data``, or otherwise until the store names a source of the person's own: the moment their first connection is
set up to be copied, the sample goes and their own data shows in its place.
"""

import json
import os
import random
import threading
import time
import tomllib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from synced_data.app_data import EmailThread
from synced_data.connections import ConnectedAccount, ConnectedAccounts
from synced_data.library import LIBRARY_ROOT, LibraryResponse, LogLine, SourceSummary, SyncLogResponse, SyncRecord
from synced_data.records import Bucket, Column, Profile, RecordDetail, Records
from synced_data.settings import Access, Disconnected, SettingsUpdate, SourceDetails, SourceSettings
from synced_data.strava_data import StravaActivity, StravaActivityDetail

PAGE_SIZE: Final[int] = 100
_SEED: Final[int] = 20261218
_ACCOUNT: Final[str] = "alex.rivera@example.com"
_SAMPLE_FLAG: Final[str] = "sample-data"


def has_own_sources(root: Path = LIBRARY_ROOT) -> bool:
    """Whether the store names a source of the person's own (a ``[[groups]]`` entry with a ``type``). A store that is
    there but can't be read counts as theirs, so the page reports the problem rather than covering it with the sample."""
    path = root / "config.toml"
    if not path.is_file():
        return False
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return True
    groups = config.get("groups", [])
    return isinstance(groups, list) and any(isinstance(group, dict) and group.get("type") for group in groups)


def is_active(data_dir: Path, root: Path = LIBRARY_ROOT) -> bool:
    """Whether the page shows the sample: asked for, flagged in the app's data folder, or no source of their own yet."""
    asked = os.environ.get("SYNCED_DATA_SAMPLE", "").strip()
    if asked in ("0", "1"):
        return asked == "1"
    if (data_dir / _SAMPLE_FLAG).exists():
        return True
    return not has_own_sources(root)


# ---- the made-up people, companies and words ------------------------------------------------------------------------

_COLLEAGUES: Final[list[tuple[str, str]]] = [
    ("Maya Chen", "maya.chen@northwind.example"),
    ("Jordan Alvarez", "jordan@northwind.example"),
    ("Priya Natarajan", "priya.n@northwind.example"),
    ("Sam Okafor", "sam.okafor@northwind.example"),
    ("Lena Fischer", "lena@northwind.example"),
    ("Theo Brooks", "theo.brooks@northwind.example"),
    ("Aiko Tanaka", "aiko@northwind.example"),
    ("Ravi Mehta", "ravi.mehta@northwind.example"),
]
_FRIENDS: Final[list[tuple[str, str]]] = [
    ("Chloe Martin", "chloe.m@mail.example"),
    ("Omar Haddad", "omar.haddad@mail.example"),
    ("Nina Petrova", "nina.p@mail.example"),
    ("Ben Carter", "bencarter@mail.example"),
]
_SENDERS: Final[list[tuple[str, str, str, list[str]]]] = [
    ("Trailhead Weekly", "news@trailhead.example", "CATEGORY_UPDATES", ["Five quiet trails for the cold months", "Your weekend route picks", "Gear we tested this season"]),
    ("Brightline Bank", "alerts@brightline.example", "CATEGORY_UPDATES", ["Your statement is ready", "A deposit arrived in Everyday Checking", "Card payment received"]),
    ("Cascade Air", "trips@cascadeair.example", "CATEGORY_UPDATES", ["Your trip to Denver is coming up", "Check in for flight CA 412", "Receipt for your booking"]),
    ("Pine & Co.", "hello@pineco.example", "CATEGORY_PROMOTIONS", ["20% off winter layers this week", "New arrivals: the field jacket", "Last day for free shipping"]),
    ("Paperwork", "noreply@paperwork.example", "CATEGORY_UPDATES", ["Maya shared a doc with you", "3 comments on 'Q1 roadmap draft'", "Your weekly digest"]),
    ("Harbor Market", "orders@harbormarket.example", "CATEGORY_PROMOTIONS", ["Your order has shipped", "Fresh this week: winter citrus", "Thanks for your order"]),
    ("Streamline Pay", "receipts@streamline.example", "CATEGORY_UPDATES", ["You paid Omar Haddad", "Monthly summary", "Payment received from Chloe Martin"]),
]
_WORK_TOPICS: Final[list[str]] = [
    "Q1 roadmap draft",
    "Design review notes",
    "Offsite planning",
    "Hiring loop for the platform role",
    "Budget for the pilot",
    "Launch checklist",
    "Customer interview recap",
    "Onboarding flow feedback",
    "Weekly metrics",
    "Retro: December release",
]
_PERSONAL_TOPICS: Final[list[str]] = [
    "Saturday ride?",
    "Dinner on Friday",
    "Photos from the lake",
    "Cabin weekend dates",
    "Book club pick",
    "Climbing this week",
]
_SENTENCES: Final[list[str]] = [
    "Thanks for pulling this together so quickly.",
    "I left a few comments in the doc, mostly on the second section.",
    "Can we move this to Thursday afternoon instead?",
    "The numbers look better than last month, especially on retention.",
    "Let me know if anything here is unclear and I'm happy to walk through it.",
    "I think we should keep the scope small for the first version.",
    "Attaching the latest draft so you have it before the meeting.",
    "Sounds good to me. I'll update the plan and send it around.",
    "We heard the same thing from three customers last week.",
    "No rush on this, but it would be great to have it by Friday.",
    "Quick question before I send this out: are we still on for the 15th?",
    "I'm in. Bringing snacks.",
]


def _rng(name: str) -> random.Random:
    return random.Random(f"{_SEED}:{name}")


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _hex_id(generator: random.Random) -> str:
    return f"{generator.getrandbits(64):016x}"


# ---- the sample, built once -------------------------------------------------------------------------------------------


class _Kind:
    """One source of the sample: its records (newest first), what each stores, and how the page lists them."""

    def __init__(
        self,
        source_id: str,
        name: str,
        columns: tuple[Column, ...],
        records: list[dict[str, Any]],
        time_key: str,
        search_keys: tuple[str, ...],
        link_label: str,
        size_bytes: int,
    ) -> None:
        self.source_id = source_id
        self.name = name
        self.columns = columns
        self.records = sorted(records, key=lambda record: str(record[time_key]), reverse=True)
        self.time_key = time_key
        self.search_keys = search_keys
        self.link_label = link_label
        self.size_bytes = size_bytes
        self.by_id = {str(record["id"]): record for record in self.records}


def _col(name: str, kind: str, label: str) -> Column:
    return Column(name=name, sql=name, kind=kind, label=label)


def _people_json(people: list[tuple[str, str]]) -> str:
    return json.dumps([{"name": name, "email": address} for name, address in people])


def _build_email(now: datetime) -> _Kind:
    generator = _rng("email")
    records: list[dict[str, Any]] = []
    for _ in range(250):
        sent = now - timedelta(minutes=generator.randint(10, 90 * 24 * 60))
        roll = generator.random()
        if roll < 0.45:
            name, address, category, subjects = generator.choice(_SENDERS)
            sender = [(name, address)]
            subject = generator.choice(subjects)
            labels = [category, "INBOX"]
        elif roll < 0.85:
            sender = [generator.choice(_COLLEAGUES)]
            subject = generator.choice(_WORK_TOPICS)
            subject = subject if generator.random() < 0.6 else f"Re: {subject}"
            labels = ["CATEGORY_PERSONAL", "INBOX"] + (["IMPORTANT"] if generator.random() < 0.3 else [])
        elif roll < 0.93:
            sender = [generator.choice(_FRIENDS)]
            subject = generator.choice(_PERSONAL_TOPICS)
            labels = ["CATEGORY_PERSONAL", "INBOX"]
        else:
            sender = [("Alex Rivera", _ACCOUNT)]
            subject = f"Re: {generator.choice(_WORK_TOPICS + _PERSONAL_TOPICS)}"
            labels = ["SENT"]
        recipients = [("Alex Rivera", _ACCOUNT)] if labels != ["SENT"] else [generator.choice(_COLLEAGUES + _FRIENDS)]
        body = " ".join(generator.sample(_SENTENCES, generator.randint(2, 4)))
        email_id = _hex_id(generator)
        records.append(
            {
                "id": email_id,
                "account_id": _ACCOUNT,
                "thread_id": email_id,
                "message_id": f"{email_id}@mail.example",
                "sent_at": _iso(sent),
                "received_at": _iso(sent),
                "size": generator.randint(4_000, 260_000),
                "subject": subject,
                "from_json": _people_json(sender),
                "to_json": _people_json(recipients),
                "has_attachment": 1 if generator.random() < 0.1 else 0,
                "label_ids": json.dumps(labels),
                "preview": body[:160],
                "_body": body,
            }
        )
    columns = (
        _col("sent_at", "time", "Sent"),
        _col("from_json", "people", "From"),
        _col("subject", "text", "Subject"),
        _col("label_ids", "list", "Labels"),
        _col("has_attachment", "bool", "Attachment"),
        _col("size", "bytes", "Size"),
    )
    return _Kind("email", "Gmail", columns, records, "sent_at", ("subject", "from_json", "preview"), "Open in Gmail", 184_000_000)


_CALENDARS: Final[list[str]] = ["Work", "Personal", "Family", "Holidays"]
_WORK_EVENTS: Final[list[tuple[str, int]]] = [
    ("Design review", 60),
    ("1:1 with Maya", 30),
    ("Planning", 45),
    ("Customer call", 30),
    ("Hiring sync", 30),
    ("Roadmap workshop", 90),
]
_LIFE_EVENTS: Final[list[tuple[str, str, int, str | None]]] = [
    ("Climbing gym", "Personal", 90, "Summit Wall"),
    ("Dinner with Chloe", "Personal", 120, "Harbor Kitchen"),
    ("Dentist", "Personal", 60, "Lakeside Dental"),
    ("Family dinner", "Family", 150, None),
    ("Soccer practice pickup", "Family", 30, "Riverside Park"),
    ("Book club", "Personal", 90, "Nina's place"),
]


def _build_calendar(now: datetime) -> _Kind:
    generator = _rng("calendar")
    records: list[dict[str, Any]] = []

    def add(title: str, calendar: str, start: datetime, minutes: int, location: str | None, people: list[tuple[str, str]], all_day: bool = False) -> None:
        event_id = _hex_id(generator)
        payload: dict[str, Any] = {
            "id": event_id,
            "kind": "calendar#event",
            "status": "confirmed",
            "summary": title,
            "created": _iso(min(start, now) - timedelta(days=generator.randint(2, 30), minutes=generator.randint(0, 600))),
            "start": {"date": start.date().isoformat()} if all_day else {"dateTime": _iso(start)},
            "end": {"date": (start + timedelta(days=1)).date().isoformat()} if all_day else {"dateTime": _iso(start + timedelta(minutes=minutes))},
            "organizer": {"email": _ACCOUNT, "self": True},
        }
        if location:
            payload["location"] = location
        if people:
            payload["attendees"] = [
                {"email": address, "displayName": name, "responseStatus": generator.choice(["accepted", "accepted", "tentative", "needsAction"])}
                for name, address in people
            ] + [{"email": _ACCOUNT, "self": True, "responseStatus": "accepted"}]
        if calendar == "Work" and generator.random() < 0.5:
            payload["hangoutLink"] = "https://meet.example/abc-defg-hij"
        records.append(
            {
                "id": f"{calendar.lower()}#{event_id}",
                "created": payload["created"],
                "start": payload["start"].get("dateTime") or payload["start"]["date"],
                "summary": title,
                "calendar": calendar,
                "location": location,
                "attendees": len(payload.get("attendees", [])) or None,
                "status": "confirmed",
                "calendar_id": calendar,
                "event_id": event_id,
                "_payload": payload,
            }
        )

    day = (now - timedelta(days=120)).replace(hour=0, minute=0, second=0)
    end = now + timedelta(days=45)
    while day < end:
        if day.weekday() < 5:
            add("Team standup", "Work", day.replace(hour=17, minute=30), 15, None, generator.sample(_COLLEAGUES, 4))
            if generator.random() < 0.55:
                title, minutes = generator.choice(_WORK_EVENTS)
                add(title, "Work", day.replace(hour=generator.choice([18, 19, 20, 21, 22])), minutes, None, generator.sample(_COLLEAGUES, generator.randint(1, 3)))
        if generator.random() < 0.18:
            title, calendar, minutes, location = generator.choice(_LIFE_EVENTS)
            add(title, calendar, day.replace(hour=generator.choice([1, 2, 3, 16])), minutes, location, [generator.choice(_FRIENDS)] if calendar == "Personal" else [])
        day += timedelta(days=1)
    for offset, title in [(-75, "Thanksgiving"), (-20, "Winter break begins"), (7, "New Year's Day"), (36, "Family Day")]:
        add(title, "Holidays", (now + timedelta(days=offset)).replace(hour=0, minute=0, second=0), 0, None, [], all_day=True)
    columns = (
        _col("created", "time", "Created"),
        _col("start", "time", "Starts"),
        _col("summary", "text", "Title"),
        _col("calendar", "tag", "Calendar"),
        _col("location", "text", "Location"),
        _col("attendees", "number", "People"),
        _col("status", "tag", "Status"),
    )
    return _Kind("calendar", "Google Calendar", columns, records, "created", ("summary", "location"), "Open in Google Calendar", 21_500_000)


_CHANNELS: Final[list[str]] = ["#general", "#design", "#engineering", "#launch", "#random"]
_SLACK_LINES: Final[list[str]] = [
    "Morning! Standup notes are in the doc.",
    "Can someone take a look at the latest mockups before 3?",
    "Deploy is out, thanks everyone for the quick turnaround.",
    "Heads up: the staging environment will be down for an hour tonight.",
    "Love this direction. The empty state feels much friendlier.",
    "Who's in for lunch at the noodle place?",
    "Pushed a fix for the login redirect, should be live in ten minutes.",
    "Reminder: demo day is Thursday, sign-up sheet is pinned.",
    "Customer feedback roundup from this week is up.",
    "Nice work on the onboarding flow, completion went up 12%.",
    "Does anyone have the link to the brand guidelines?",
    "Retro is moved to Friday 2pm.",
    "That chart is great, can we add it to the weekly update?",
    "Picked up coffee for the team, it's in the kitchen.",
]


def _build_slack(now: datetime) -> _Kind:
    generator = _rng("slack")
    records: list[dict[str, Any]] = []
    for _ in range(380):
        sent = now - timedelta(minutes=generator.randint(5, 60 * 24 * 60))
        author_name, author_address = generator.choice(_COLLEAGUES + [("Alex Rivera", _ACCOUNT)])
        channel = generator.choice(_CHANNELS) if generator.random() < 0.85 else f"DM with {generator.choice(_COLLEAGUES)[0]}"
        text = generator.choice(_SLACK_LINES)
        message_id = f"{sent.timestamp():.6f}"
        records.append(
            {
                "id": message_id,
                "sent_at": _iso(sent),
                "channel": channel,
                "author": author_name,
                "text": text,
                "replies": generator.choice([0, 0, 0, 1, 2, 3, 5]) or None,
                "_payload": {
                    "type": "message",
                    "ts": message_id,
                    "channel": channel,
                    "user": author_address.split("@")[0],
                    "user_name": author_name,
                    "text": text,
                    "reactions": [{"name": "tada", "count": generator.randint(1, 6)}] if generator.random() < 0.2 else [],
                },
            }
        )
    columns = (
        _col("sent_at", "time", "Sent"),
        _col("channel", "tag", "Channel"),
        _col("author", "text", "From"),
        _col("text", "text", "Message"),
        _col("replies", "number", "Replies"),
    )
    return _Kind("slack", "Slack", columns, records, "sent_at", ("text", "author", "channel"), "Open in Slack", 12_800_000)


_RIDE_NAMES: Final[list[str]] = ["Morning Ride", "Lunch Ride", "Hill repeats", "Commute", "Coffee ride", "Long Sunday ride", "Gravel loop"]
_RUN_NAMES: Final[list[str]] = ["Morning Run", "Easy run", "Track intervals", "Trail run", "Evening jog"]


def _build_strava(now: datetime) -> _Kind:
    generator = _rng("strava")
    records: list[dict[str, Any]] = []
    for index in range(170):
        started = now - timedelta(days=generator.randint(0, 730), hours=generator.randint(0, 12))
        sport = generator.choices(["Ride", "Run", "VirtualRide", "Walk", "Hike"], weights=[45, 25, 15, 10, 5])[0]
        if sport in ("Ride", "VirtualRide"):
            distance = generator.uniform(15_000, 95_000)
            speed = generator.uniform(6.0, 8.5)
            name = generator.choice(_RIDE_NAMES) if sport == "Ride" else f"Indoor ride - {generator.choice(['Tempo', 'Endurance', 'Sweet spot', 'Recovery'])}"
        elif sport == "Run":
            distance = generator.uniform(4_000, 21_000)
            speed = generator.uniform(2.6, 3.6)
            name = generator.choice(_RUN_NAMES)
        else:
            distance = generator.uniform(2_000, 14_000)
            speed = generator.uniform(1.2, 1.6)
            name = "Afternoon Walk" if sport == "Walk" else "Ridge hike"
        moving = int(distance / speed)
        activity_id = str(10_000_000_000 + index * 7919 + generator.randint(0, 7000))
        climb = round(distance / 1000 * generator.uniform(2, 14), 1) if sport != "VirtualRide" else round(distance / 1000 * 6, 1)
        payload = {
            "id": int(activity_id),
            "name": name,
            "sport_type": sport,
            "start_date_local": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "distance": round(distance, 1),
            "moving_time": moving,
            "elapsed_time": int(moving * generator.uniform(1.02, 1.3)),
            "total_elevation_gain": climb,
            "trainer": sport == "VirtualRide",
            "commute": name == "Commute",
            "private": False,
        }
        records.append(
            {
                "id": activity_id,
                "start_time": started.strftime("%Y-%m-%dT%H:%M:%S+0000"),
                "name": name,
                "sport_type": sport,
                "distance_m": round(distance, 1),
                "moving_time_s": moving,
                "elevation_gain_m": climb,
                "_payload": payload,
            }
        )
    columns = (
        _col("start_time", "time", "Started"),
        _col("name", "text", "Name"),
        _col("sport_type", "tag", "Sport"),
        _col("distance_m", "km", "Distance"),
        _col("moving_time_s", "duration", "Moving"),
        _col("elevation_gain_m", "metres", "Climb"),
    )
    return _Kind("strava", "Strava", columns, records, "start_time", ("name", "sport_type"), "Open in Strava", 640_000)


_ACCESS: Final[dict[str, Access]] = {
    "email": Access(account=_ACCOUNT, can_read=True, can_change=False, is_full=False, through_computer=False),
    "calendar": Access(account=_ACCOUNT, can_read=True, can_change=False, is_full=False, through_computer=False),
    "slack": Access(account="Northwind", can_read=True, can_change=False, is_full=False, through_computer=False),
    "strava": Access(account=None, can_read=True, can_change=True, is_full=True, through_computer=True),
}
_SCOPES: Final[dict[str, tuple[str, str, str, tuple[str, ...]]]] = {
    "email": ("google-gmail-api", "Gmail", "email", ("google-gmail-read-all",)),
    "calendar": ("google-calendar-api", "Google Calendar", "calendar", ("google-calendar-read-all",)),
    "slack": ("slack-api", "Slack", "slack", ("slack-read-all",)),
    "strava": ("strava", "Strava", "strava", ("any",)),
}


class Sample:
    """The sample's sources and what the page has changed in them, in memory."""

    def __init__(self) -> None:
        now = _now()
        self._lock = threading.Lock()
        self.kinds: dict[str, _Kind] = {
            kind.source_id: kind for kind in (_build_email(now), _build_calendar(now), _build_slack(now), _build_strava(now))
        }
        self.order = ["email", "calendar", "slack", "strava"]
        self.settings: dict[str, SourceSettings] = {
            "email": SourceSettings(range="3m", big="none", syncing="on", calendars=None),
            "calendar": SourceSettings(range="all", big="none", syncing="on", calendars=None),
            "slack": SourceSettings(range="all", big="none", syncing="on", calendars=None),
            "strava": SourceSettings(range="all", big="none", syncing="on", calendars=None),
        }
        generator = _rng("syncs")
        self.syncs: dict[str, list[SyncRecord]] = {}
        for source_id in self.order:
            history = []
            for hours_ago in (3, 27, 51):
                opened = now - timedelta(hours=hours_ago, minutes=generator.randint(0, 50))
                history.append(
                    SyncRecord(
                        request_id=str(uuid.UUID(int=generator.getrandbits(128))),
                        roots=[f"{source_id}/ingest"],
                        opened_by="Synced data",
                        opened_at=_iso(opened),
                        closed_at=_iso(opened + timedelta(seconds=generator.randint(20, 240))),
                        outcome="done",
                        failed_step=None,
                    )
                )
            self.syncs[source_id] = history
        self.syncing_until: dict[str, float] = {}

    # -- the library -----------------------------------------------------------------------------------------------

    def _source(self, source_id: str) -> SourceSummary:
        kind = self.kinds[source_id]
        history = self.syncs[source_id]
        is_syncing = self.syncing_until.get(source_id, 0) > time.time()
        last = next((sync for sync in history if sync.closed_at), None)
        return SourceSummary(
            source_id=source_id,
            name=kind.name,
            kind=source_id,
            bytes_on_disk=kind.size_bytes,
            is_syncing=is_syncing,
            sync_started_at=history[0].opened_at if is_syncing else None,
            is_paused=self.settings[source_id].syncing == "paused",
            last_synced_at=last.closed_at if last else None,
            last_sync_outcome=last.outcome if last else None,
            last_sync_ended_at=last.closed_at if last else None,
            config_entry={"id": source_id, "name": kind.name, "type": source_id},
            steps=[],
            recent_syncs=history[:5],
            progress=None,
        )

    def library(self) -> LibraryResponse:
        with self._lock:
            self._finish_syncs()
            sources = [self._source(source_id) for source_id in self.order if source_id in self.kinds]
        total = sum(source.bytes_on_disk or 0 for source in sources)
        return LibraryResponse(
            is_set_up=True,
            sources=sources,
            other_bytes=8_200_000,
            total_bytes=total + 8_200_000,
            is_any_syncing=any(source.is_syncing for source in sources),
            sizes_measured_at=time.time(),
            library_folder="Sample data",
            is_sample=True,
        )

    def _finish_syncs(self) -> None:
        for source_id, until in list(self.syncing_until.items()):
            if until <= time.time():
                del self.syncing_until[source_id]
                history = self.syncs[source_id]
                if history and history[0].closed_at is None:
                    history[0] = SyncRecord(**{**history[0].model_dump(), "closed_at": _iso(_now()), "outcome": "done"})

    def start_sync(self, source_id: str | None) -> list[str]:
        """Play a sync: the source reads as syncing for a few seconds, then as synced just now."""
        with self._lock:
            ids = []
            for each in [source_id] if source_id else list(self.order):
                if each not in self.kinds or self.settings[each].syncing == "paused":
                    continue
                request_id = str(uuid.uuid4())
                self.syncs[each].insert(
                    0,
                    SyncRecord(request_id=request_id, roots=[f"{each}/ingest"], opened_by="Synced data", opened_at=_iso(_now()), closed_at=None, outcome=None, failed_step=None),
                )
                self.syncing_until[each] = time.time() + 4
                ids.append(request_id)
            return ids

    def sync_log(self, request_id: str) -> SyncLogResponse | None:
        for source_id, history in self.syncs.items():
            for sync in history:
                if sync.request_id != request_id:
                    continue
                opened = datetime.fromisoformat(sync.opened_at)
                count = len(self.kinds[source_id].records) if source_id in self.kinds else 0
                lines = [
                    LogLine(at=_iso(opened + timedelta(seconds=1)), level="info", step=f"{source_id}/ingest", message="opening the store"),
                    LogLine(at=_iso(opened + timedelta(seconds=4)), level="info", step=f"{source_id}/ingest", message=f"checked {count} records for changes"),
                    LogLine(at=_iso(opened + timedelta(seconds=9)), level="info", step=f"{source_id}/ingest", message="the download is done"),
                ]
                return SyncLogResponse(
                    request_id=request_id,
                    source_id=source_id,
                    opened_at=sync.opened_at,
                    closed_at=sync.closed_at,
                    outcome=sync.outcome,
                    failed_step=None,
                    is_log_kept=True,
                    stages=[],
                    lines=lines,
                    lines_left_out=0,
                    min_level="info",
                    level_counts={"info": len(lines)},
                    log_file="sample data",
                )
        return None

    # -- accounts, settings ----------------------------------------------------------------------------------------

    def accounts(self) -> ConnectedAccounts:
        listed = []
        for source_id in self.order:
            scope, service, data_type, permissions = _SCOPES[source_id]
            access = _ACCESS[source_id]
            listed.append(
                ConnectedAccount(
                    key=f"{service}:{access.account or ''}",
                    scope=scope,
                    service=service,
                    account=access.account,
                    access="Full access" if access.is_full else "Read everything",
                    permissions=permissions,
                    data_type=data_type,
                )
            )
        return ConnectedAccounts(accounts=tuple(listed))

    def details(self, source_id: str) -> SourceDetails | None:
        if source_id not in self.kinds:
            return None
        return SourceDetails(
            source_id=source_id,
            kind=source_id,
            settings=self.settings[source_id],
            access=_ACCESS[source_id],
            calendars=list(_CALENDARS) if source_id == "calendar" else [],
        )

    def save_settings(self, source_id: str, update: SettingsUpdate) -> SourceSettings | None:
        if source_id not in self.kinds:
            return None
        with self._lock:
            current = self.settings[source_id].model_dump()
            for key in ("range", "big", "syncing"):
                if getattr(update, key) is not None:
                    current[key] = getattr(update, key)
            if update.every_calendar:
                current["calendars"] = None
            elif update.calendars is not None:
                current["calendars"] = list(update.calendars)
            self.settings[source_id] = SourceSettings(**current)
            return self.settings[source_id]

    def disconnect(self, source_id: str) -> Disconnected | None:
        with self._lock:
            if source_id not in self.kinds:
                return None
            del self.kinds[source_id]
            return Disconnected(source_id=source_id, kept_at=None)

    # -- records ---------------------------------------------------------------------------------------------------

    def _kind(self, source: str) -> _Kind | None:
        return self.kinds.get(source)

    def profile(self, source: str) -> Profile | None:
        kind = self._kind(source)
        if kind is None:
            return None
        days = sorted(str(record[kind.time_key])[:10] for record in kind.records)
        first, last = (days[0], days[-1]) if days else (None, None)
        span = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).days if first and last else 0
        unit = "week" if span <= 200 else "month" if span <= 1100 else "year"
        counts: dict[str, int] = {}
        for day in days:
            if unit == "week":
                moment = datetime.fromisoformat(day)
                key = (moment - timedelta(days=moment.weekday())).date().isoformat()
            else:
                key = day[: 7 if unit == "month" else 4]
            counts[key] = counts.get(key, 0) + 1
        buckets = tuple(Bucket(key=key, count=counts[key]) for key in sorted(counts))
        return Profile(total=len(kind.records), first=first, last=last, unit=unit, buckets=buckets)

    def records(self, source: str, query: str, offset: int, since: str | None, until: str | None) -> Records | None:
        kind = self._kind(source)
        if kind is None:
            return None
        needle = query.strip().lower()
        chosen = [
            record
            for record in kind.records
            if (not needle or any(needle in str(record.get(key) or "").lower() for key in kind.search_keys))
            and (since is None or str(record[kind.time_key])[:10] >= since)
            and (until is None or str(record[kind.time_key])[:10] < until)
        ]
        page = chosen[max(offset, 0) : max(offset, 0) + PAGE_SIZE]
        next_offset = offset + PAGE_SIZE if offset + PAGE_SIZE < len(chosen) else None
        return Records(
            columns=kind.columns,
            rows=tuple(tuple(record.get(column.name) for column in kind.columns) for record in page),
            ids=tuple(str(record["id"]) for record in page),
            total=len(chosen),
            offset=offset,
            next_offset=next_offset,
        )

    def record(self, source: str, record_id: str) -> RecordDetail | None:
        kind = self._kind(source)
        record = kind.by_id.get(record_id) if kind else None
        if kind is None or record is None:
            return None
        values = tuple((key, value) for key, value in record.items() if not key.startswith("_"))
        raw: Any = record.get("_payload") or {key: value for key, value in record.items() if not key.startswith("_")}
        item_ref = str(uuid.UUID(hex=(record_id * 2)[:32].ljust(32, "0"))) if source == "email" else None
        return RecordDetail(id=record_id, values=values, raw=raw, link=None, link_label=kind.link_label, item_ref=item_ref)

    def email_thread(self, thread: str) -> EmailThread | None:
        kind = self._kind("email")
        if kind is None:
            return None
        record = next((each for each in kind.records if str(uuid.UUID(hex=(str(each["id"]) * 2)[:32].ljust(32, "0"))) == thread), None)
        if record is None:
            return None
        sender = json.loads(record["from_json"])[0]
        recipient = json.loads(record["to_json"])[0]
        sent = datetime.fromisoformat(record["sent_at"])
        body = (
            f'<div class="msg msg--email">\n\n'
            f'## [{sender["name"]} &lt;{sender["email"]}&gt;](mailto:{sender["email"]}) '
            f'<time class="msg-ts" datetime="{record["sent_at"]}">{sent.strftime("%a %b %d, %Y at %H:%M")}</time>\n\n'
            f'To {recipient["name"]} &lt;{recipient["email"]}&gt;\n\n'
            f"Hi {recipient['name'].split()[0]},\n\n{record['_body']}\n\n{sender['name'].split()[0]}\n\n</div>\n"
        )
        return EmailThread(id=thread, subject=record["subject"], account=_ACCOUNT, url=None, body=body)

    def strava_activity(self, activity_id: str) -> StravaActivityDetail | None:
        kind = self._kind("strava")
        record = kind.by_id.get(activity_id) if kind else None
        if record is None:
            return None
        payload = record["_payload"]
        activity = StravaActivity(
            id=activity_id,
            name=record["name"],
            sport=record["sport_type"],
            started=str(payload["start_date_local"]).rstrip("Z"),
            distance_m=record["distance_m"],
            moving_s=record["moving_time_s"],
            elapsed_s=payload["elapsed_time"],
            elevation_m=record["elevation_gain_m"],
            url="https://www.strava.example/activities/" + activity_id,
        )
        return StravaActivityDetail(
            activity=activity,
            description=None,
            is_private=False,
            is_indoor=bool(payload["trainer"]),
            is_commute=bool(payload["commute"]),
            raw=json.dumps(payload, indent=2),
        )


_built: list[Sample] = []
_build_lock = threading.Lock()


def sample() -> Sample:
    """The sample, built on first use and kept for the life of the app."""
    with _build_lock:
        if not _built:
            _built.append(Sample())
        return _built[0]
