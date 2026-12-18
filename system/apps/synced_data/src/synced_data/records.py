"""Each source's copied records as data -- the table they are kept in, its fields, when the records are from,
and any one record whole, raw record included. Read only, through the sync engine's SQL endpoint.
"""

import json
import time
from collections.abc import Mapping
from datetime import date
from typing import Final

from imbue.imbue_common.frozen_model import FrozenModel

from synced_data.app_data import AppDataUnavailableError, SyncedDataSearch

PAGE_SIZE: Final[int] = 100


class Column(FrozenModel):
    """A column of the records table: the SQL it reads, its name, what its values are, and its header."""

    name: str
    sql: str
    kind: str
    label: str


class SourceSpec(FrozenModel):
    store: str
    table: str
    id_sql: str
    time_sql: str
    raw_sql: str
    columns: tuple[Column, ...]
    search_sql: tuple[str, ...]
    link_sql: str | None
    link_label: str
    # What the table is ordered by, newest first; the time column when None.
    order_sql: str | None = None


def _col(name: str, sql: str, kind: str, label: str) -> Column:
    return Column(name=name, sql=sql, kind=kind, label=label)


_CAL_TIME = "coalesce(json_extract(payload, '$.start.dateTime'), json_extract(payload, '$.start.date'))"

SPECS: Final[Mapping[str, SourceSpec]] = {
    "email": SourceSpec(
        store="email/ingest/entities.doltlite_db",
        table="emails",
        id_sql="id",
        time_sql="sent_at",
        raw_sql="payload",
        columns=(
            _col("sent_at", "sent_at", "time", "Sent"),
            _col("from_json", "from_json", "people", "From"),
            _col("subject", "subject", "text", "Subject"),
            _col("label_ids", "label_ids", "list", "Labels"),
            _col("has_attachment", "has_attachment", "bool", "Attachment"),
            _col("size", "size", "bytes", "Size"),
        ),
        search_sql=("subject", "from_json", "preview"),
        link_sql="'https://mail.google.com/mail/u/0/#all/' || thread_id",
        link_label="Open in Gmail",
    ),
    "calendar": SourceSpec(
        store="calendar/ingest/entities.doltlite_db",
        table="google_events",
        id_sql="id",
        time_sql=_CAL_TIME,
        raw_sql="payload",
        order_sql="json_extract(payload, '$.created')",
        columns=(
            _col("created", "json_extract(payload, '$.created')", "time", "Created"),
            _col("start", _CAL_TIME, "time", "Starts"),
            _col("summary", "json_extract(payload, '$.summary')", "text", "Title"),
            _col(
                "calendar",
                "(select display_name from calendars where calendars.id = google_events.calendar_id)",
                "tag",
                "Calendar",
            ),
            _col("location", "json_extract(payload, '$.location')", "text", "Location"),
            _col("attendees", "json_array_length(json_extract(payload, '$.attendees'))", "number", "People"),
            _col("status", "status", "tag", "Status"),
        ),
        search_sql=(
            "json_extract(payload, '$.summary')",
            "json_extract(payload, '$.location')",
            "json_extract(payload, '$.description')",
        ),
        link_sql="json_extract(payload, '$.htmlLink')",
        link_label="Open in Google Calendar",
    ),
    "strava": SourceSpec(
        store="strava/ingest/activities.sqlite",
        table="activities",
        id_sql="id",
        time_sql="start_time",
        raw_sql="raw_json",
        columns=(
            _col("start_time", "start_time", "time", "Started"),
            _col("name", "name", "text", "Name"),
            _col("sport_type", "sport_type", "tag", "Sport"),
            _col("distance_m", "distance_m", "km", "Distance"),
            _col("moving_time_s", "moving_time_s", "duration", "Moving"),
            _col("elevation_gain_m", "elevation_gain_m", "metres", "Climb"),
        ),
        search_sql=("name", "sport_type"),
        link_sql="url",
        link_label="Open in Strava",
    ),
}


class Bucket(FrozenModel):
    key: str
    count: int


class Profile(FrozenModel):
    total: int
    first: str | None
    last: str | None
    unit: str
    buckets: tuple[Bucket, ...]


class Field(FrozenModel):
    """A field each record carries: a column of the table, or a key of the raw record as the service sent it."""

    name: str
    where: str
    type: str
    filled: int
    example: str | None


class Fields(FrozenModel):
    total: int
    fields: tuple[Field, ...]


class Records(FrozenModel):
    columns: tuple[Column, ...]
    rows: tuple[tuple[object, ...], ...]
    ids: tuple[str, ...]
    total: int
    offset: int
    next_offset: int | None


class RecordDetail(FrozenModel):
    id: str
    values: tuple[tuple[str, object], ...]
    raw: object
    link: str | None
    link_label: str
    # Where the thing itself is rendered, when it is: an email's conversation in the search index.
    item_ref: str | None = None


_GRID_STORE: Final[str] = "unified_grid_and_search_index/unified_grid_and_search_index/db.sqlite"


class UnknownSource(Exception):
    pass


def _int(value: object) -> int:
    """A count as SQLite answers it (an integer, now and then a float or text), as an int; nothing is 0."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return 0


_KEEP_SECONDS: Final[float] = 60.0


class RecordsReader:
    def __init__(self, search: SyncedDataSearch) -> None:
        self._search = search
        self._kept: dict[tuple[str, ...], tuple[float, object]] = {}

    def _keep(self, key: tuple[str, ...], read):  # type: ignore[no-untyped-def]
        now = time.monotonic()
        kept = self._kept.get(key)
        if kept is not None and now - kept[0] < _KEEP_SECONDS:
            return kept[1]
        value = read()
        self._kept[key] = (now, value)
        return value

    def _spec(self, source: str) -> SourceSpec:
        spec = SPECS.get(source)
        if spec is None:
            raise UnknownSource(source)
        return spec

    def _rows(self, spec: SourceSpec, sql: str, params: Mapping[str, object] | None = None) -> list[list[object]]:
        answer = self._search.ask_sql(spec.store, sql, params or {})
        rows = answer.get("rows")
        if not isinstance(rows, list):
            raise AppDataUnavailableError("Synced data answered a query with something that isn't rows.")
        return [row for row in rows if isinstance(row, list)]

    def profile(self, source: str) -> Profile:
        return self._keep(("profile", source), lambda: self._read_profile(source))

    def _read_profile(self, source: str) -> Profile:
        spec = self._spec(source)
        total, first, last = self._rows(
            spec, f"select count(*), min({spec.time_sql}), max({spec.time_sql}) from {spec.table}"
        )[0]
        first_day = str(first)[:10] if first else None
        last_day = str(last)[:10] if last else None
        span = (
            (date.fromisoformat(last_day) - date.fromisoformat(first_day)).days if first_day and last_day else 0
        )
        unit = "week" if span <= 200 else "month" if span <= 1100 else "year"
        width = {"week": 10, "month": 7, "year": 4}[unit]
        key_sql = (
            f"date(substr({spec.time_sql}, 1, 10), '-6 days', 'weekday 1')" if unit == "week" else f"substr({spec.time_sql}, 1, {width})"
        )
        counted = {
            str(key): _int(count)
            for key, count in self._rows(
                spec, f"select {key_sql} k, count(*) from {spec.table} where {spec.time_sql} is not null group by k"
            )
            if key is not None
        }
        buckets = [Bucket(key=key, count=counted[key]) for key in sorted(counted)]
        if unit == "year" and buckets:
            years = range(int(buckets[0].key), int(buckets[-1].key) + 1)
            buckets = [Bucket(key=str(year), count=counted.get(str(year), 0)) for year in years]
        return Profile(total=_int(total), first=first_day, last=last_day, unit=unit, buckets=tuple(buckets))

    def fields(self, source: str) -> Fields:
        spec = self._spec(source)
        names = [str(row[0]) for row in self._rows(spec, f"select name from pragma_table_info('{spec.table}')")]
        filled_sql = ", ".join(
            f"sum(case when \"{name}\" is not null and \"{name}\" != '' and \"{name}\" != '[]' then 1 else 0 end)"
            for name in names
        )
        counts = self._rows(spec, f"select count(*), {filled_sql} from {spec.table}")[0]
        total = _int(counts[0])
        newest = self._rows(
            spec,
            f"select {', '.join(f'json(\"{name}\")' if name == spec.raw_sql else f'\"{name}\"' for name in names)} "
            f"from {spec.table} order by {spec.order_sql or spec.time_sql} desc limit 1",
        )
        sample = newest[0] if newest else [None] * len(names)
        fields: list[Field] = []
        for index, name in enumerate(names):
            value = sample[index]
            if name == spec.raw_sql:
                example = "the whole record as the service sent it"
            else:
                example = None if value is None else str(value)[:160]
            kind = "number" if isinstance(value, (int, float)) else "text"
            if isinstance(value, str) and value[:1] in "[{":
                kind = "list" if value[:1] == "[" else "object"
            fields.append(
                Field(name=name, where="column", type=kind, filled=_int(counts[index + 1]), example=example)
            )
        raw_sample: dict[str, object] = {}
        raw_index = names.index(spec.raw_sql) if spec.raw_sql in names else -1
        raw_value = sample[raw_index] if raw_index >= 0 else None
        if isinstance(raw_value, str):
            try:
                parsed = json.loads(raw_value)
                raw_sample = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                raw_sample = {}
        for key, count, kind in self._rows(
            spec,
            f"select j.key, count(*), max(j.type) from {spec.table}, json_each({spec.table}.{spec.raw_sql}) j "
            "group by j.key order by count(*) desc, j.key",
        ):
            example_value = raw_sample.get(str(key))
            fields.append(
                Field(
                    name=str(key),
                    where="raw record",
                    type={"integer": "number", "real": "number", "array": "list", "true": "yes/no", "false": "yes/no"}.get(
                        str(kind), str(kind)
                    ),
                    filled=_int(count),
                    example=None if example_value is None else json.dumps(example_value)[:160],
                )
            )
        return Fields(total=total, fields=tuple(fields))

    def records(
        self, source: str, query: str, offset: int, since: str | None = None, until: str | None = None
    ) -> Records:
        if not query.strip() and offset == 0 and since is None and until is None:
            return self._keep(("first-page", source), lambda: self._read_records(source, "", 0, None, None))
        return self._read_records(source, query, offset, since, until)

    def _read_records(
        self, source: str, query: str, offset: int, since: str | None, until: str | None
    ) -> Records:
        spec = self._spec(source)
        conditions: list[str] = []
        params: dict[str, object] = {}
        if query.strip():
            conditions.append("(" + " or ".join(f"coalesce({sql}, '') like :q" for sql in spec.search_sql) + ")")
            params["q"] = f"%{query.strip()}%"
        if since:
            conditions.append(f"substr({spec.time_sql}, 1, 10) >= :since")
            params["since"] = since
        if until:
            conditions.append(f"substr({spec.time_sql}, 1, 10) < :until")
            params["until"] = until
        where = ("where " + " and ".join(conditions)) if conditions else ""
        total = _int(self._rows(spec, f"select count(*) from {spec.table} {where}", params)[0][0])
        selected = ", ".join([spec.id_sql, *(column.sql for column in spec.columns)])
        rows = self._rows(
            spec,
            f"select {selected} from {spec.table} {where} order by {spec.order_sql or spec.time_sql} desc limit {PAGE_SIZE} offset {max(offset, 0)}",
            params,
        )
        next_offset = offset + PAGE_SIZE if offset + PAGE_SIZE < total else None
        return Records(
            columns=spec.columns,
            rows=tuple(tuple(row[1:]) for row in rows),
            ids=tuple(str(row[0]) for row in rows),
            total=total,
            offset=offset,
            next_offset=next_offset,
        )

    def record(self, source: str, record_id: str) -> RecordDetail:
        spec = self._spec(source)
        names = [str(row[0]) for row in self._rows(spec, f"select name from pragma_table_info('{spec.table}')")]
        link = spec.link_sql or "null"
        found = self._rows(
            spec,
            # The raw record may be kept in SQLite's binary JSON; json() reads it back as the text it was sent as.
            f"select {', '.join(f'json(\"{name}\")' if name == spec.raw_sql else f'\"{name}\"' for name in names)}, "
            f"{link} from {spec.table} where {spec.id_sql} = :id",
            {"id": record_id},
        )
        if not found:
            raise AppDataUnavailableError("That record isn't in your synced data.")
        row = found[0]
        raw: object = None
        values: list[tuple[str, object]] = []
        for name, value in zip(names, row[: len(names)]):
            if name == spec.raw_sql:
                try:
                    raw = json.loads(value) if isinstance(value, str) else value
                except ValueError:
                    raw = value
                continue
            values.append((name, value))
        link_value = row[len(names)]
        item_ref: str | None = None
        if source == "email":
            # The search index renders each email inside its conversation, and links it to Gmail by its message id.
            indexed = self._search.ask_sql(
                _GRID_STORE,
                "SELECT conversation_uuid, source_url FROM grid_rows "
                "WHERE provider = 'email' AND is_document = 0 AND upstream_id = :id LIMIT 1",
                {"id": record_id},
            ).get("rows")
            if isinstance(indexed, list) and indexed and isinstance(indexed[0], list):
                conversation, source_url = indexed[0][0], indexed[0][1]
                item_ref = conversation if isinstance(conversation, str) else None
                if isinstance(source_url, str) and source_url:
                    link_value = source_url
        return RecordDetail(
            id=record_id,
            values=tuple(values),
            raw=raw,
            link=link_value if isinstance(link_value, str) else None,
            link_label=spec.link_label,
            item_ref=item_ref,
        )
