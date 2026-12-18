// A connection's copied data shown as data -- the records as a table, the fields each record carries, when the
// records are from, and any one record whole with its raw record -- in place of an app-like view of it. Drawn with
// the workspace's design system, as Files is.

import m from "mithril";

import { icon } from "@imbue/workspace-ui/src/components/icons";
import { SegmentedControl } from "@imbue/workspace-ui/src/components/segmentedControl";

import { EmailView, readThread } from "./files/models/email";
import { StravaView } from "./files/models/strava";
import { sanitizedHtml } from "./files/views/dataPage";
import { reader as emailReader } from "./files/views/EmailPage";
import { reader as stravaReader } from "./files/views/StravaPage";

interface Column {
  name: string;
  kind: string;
  label: string;
}

export interface Profile {
  total: number;
  first: string | null;
  last: string | null;
  unit: "week" | "month" | "year";
  buckets: { key: string; count: number }[];
}

interface Field {
  name: string;
  where: string;
  type: string;
  filled: number;
  example: string | null;
}

interface Records {
  columns: Column[];
  rows: unknown[][];
  ids: string[];
  total: number;
  offset: number;
  next_offset: number | null;
}

interface RecordDetail {
  id: string;
  values: [string, unknown][];
  raw: unknown;
  link: string | null;
  link_label: string;
  item_ref: string | null;
}

type Mode = "records" | "fields";
/** An opened record shows the thing itself (the email, the event, the activity), or how it is stored. */
type ItemMode = "item" | "stored";

class Explorer {
  profile: Profile | null = null;
  fields: { total: number; fields: Field[] } | null = null;
  records: Records | null = null;
  detail: RecordDetail | null = null;
  selected: string | null = null;
  /** Where the records table was scrolled to when a record was opened, so going back lands there. */
  tableScroll = 0;
  /** Whether the whole list is drawn yet, or only the rows that fill the window. */
  isFullyDrawn = false;
  itemMode: ItemMode = "item";
  /** The opened email and activity, read and drawn as Files reads and draws them. */
  readonly emailItem = new EmailView();
  readonly stravaItem = new StravaView();
  mode: Mode = "records";
  query = "";
  offset = 0;
  /** The bar picked in the chart: the list shows only the records from its week, month or year. */
  range: { key: string; from: string; until: string } | null = null;
  error: string | null = null;
  isLoading = false;
  private searchTimer: number | undefined;

  constructor(readonly source: string) {}

  private async get<T>(path: string): Promise<T> {
    const response = await fetch(`/api/records/${this.source}/${path}`);
    if (!response.ok) {
      let detail = `Couldn't read this data (${response.status}).`;
      try {
        const body = (await response.json()) as { detail?: string; error?: string };
        detail = body.detail ?? body.error ?? detail;
      } catch {
        // The status says enough.
      }
      throw new Error(detail);
    }
    return (await response.json()) as T;
  }

  open(): void {
    if (this.profile === null) void this.loadProfile();
    if (this.records === null) void this.loadRecords();
  }

  async loadProfile(): Promise<void> {
    try {
      this.profile = await this.get<Profile>("profile");
    } catch (error) {
      this.error = String((error as Error).message);
    }
    m.redraw();
  }

  async loadFields(): Promise<void> {
    if (this.fields !== null) return;
    try {
      this.fields = await this.get<{ total: number; fields: Field[] }>("fields");
    } catch (error) {
      this.error = String((error as Error).message);
    }
    m.redraw();
  }

  private filterKey(): string {
    return `${this.query}\u0000${this.range?.key ?? ""}`;
  }

  private rowsPath(offset: number): string {
    const params = new URLSearchParams({ q: this.query, offset: String(offset) });
    if (this.range) {
      params.set("from", this.range.from);
      params.set("until", this.range.until);
    }
    return `rows?${params.toString()}`;
  }

  /** Narrow the list to one bar of the chart, or show every record again (null, or the bar already picked). */
  setRange(bucket: { key: string } | null, unit: Profile["unit"]): void {
    this.range = bucket === null || this.range?.key === bucket.key ? null : { key: bucket.key, ...bucketBounds(bucket.key, unit) };
    this.tableScroll = 0;
    void this.loadRecords();
  }

  /** The newest records for the filter as it stands, from the top. */
  async loadRecords(): Promise<void> {
    const key = this.filterKey();
    this.isLoading = true;
    m.redraw();
    try {
      const records = await this.get<Records>(this.rowsPath(0));
      if (key === this.filterKey()) {
        this.records = records;
        this.error = null;
      }
    } catch (error) {
      this.error = String((error as Error).message);
    } finally {
      this.isLoading = false;
      m.redraw();
    }
  }

  /** The next records after those shown, added to the end of the list as it is scrolled near its end. */
  async loadMore(): Promise<void> {
    const records = this.records;
    if (records === null || records.next_offset === null || this.isLoading) return;
    const key = this.filterKey();
    this.isLoading = true;
    m.redraw();
    try {
      const more = await this.get<Records>(this.rowsPath(records.next_offset));
      if (key === this.filterKey() && this.records === records) {
        this.records = {
          ...records,
          rows: [...records.rows, ...more.rows],
          ids: [...records.ids, ...more.ids],
          total: more.total,
          next_offset: more.next_offset,
        };
      }
    } catch (error) {
      this.error = String((error as Error).message);
    } finally {
      this.isLoading = false;
      m.redraw();
    }
  }

  search(text: string): void {
    this.query = text;
    this.offset = 0;
    window.clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => void this.loadRecords(), 250);
  }


  private readonly details = new Map<string, Promise<RecordDetail>>();

  /** One record whole, read once and kept; for an email, its conversation is read on behind it. */
  readDetail(id: string): Promise<RecordDetail> {
    let read = this.details.get(id);
    if (read === undefined) {
      read = this.get<RecordDetail>(`record?id=${encodeURIComponent(id)}`);
      read.then(
        (detail) => {
          if (this.source === "email" && detail.item_ref) void readThread(detail.item_ref).catch(() => undefined);
        },
        () => this.details.delete(id),
      );
      this.details.set(id, read);
    }
    return read;
  }

  /** Start reading a record the pointer rests on, so a click opens it at once. */
  prefetch(id: string): void {
    void this.readDetail(id).catch(() => undefined);
  }

  async select(id: string | null): Promise<void> {
    this.selected = id;
    this.detail = null;
    m.redraw();
    if (id === null) return;
    if (this.source === "strava") void this.stravaItem.select(id);
    try {
      const detail = await this.readDetail(id);
      if (this.selected === id) {
        this.detail = detail;
        if (this.source === "email" && detail.item_ref) void this.emailItem.select(detail.item_ref);
      }
    } catch (error) {
      this.error = String((error as Error).message);
    }
    m.redraw();
  }
}

const explorers = new Map<string, Explorer>();

/** Whether one of a connection's records is open across its Data page. */
export function isRecordOpen(source: string): boolean {
  return (explorers.get(source)?.selected ?? null) !== null;
}

/** Read a connection's summary and first records ahead of its Data tab being opened. */
/** A source's summary (how many records, the days they span), once read; null until then. */
export function profileOf(source: string): Profile | null {
  return explorers.get(source)?.profile ?? null;
}

export function prefetchData(source: string): void {
  explorerOf(source).open();
}

function explorerOf(source: string): Explorer {
  let explorer = explorers.get(source);
  if (explorer === undefined) {
    explorer = new Explorer(source);
    explorers.set(source, explorer);
  }
  return explorer;
}

// ---- values, by what kind they are ------------------------------------------------------------------------------

const MONO = "font-mono text-[12px] tabular-nums";

function parseJson(value: unknown): unknown {
  if (typeof value !== "string" || !/^[[{]/.test(value)) return value;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

function stamp(value: unknown): string {
  if (typeof value !== "string" || value === "") return "";
  // As stored, to the minute: the date and time the service gave, without reformatting it into prose.
  return value.replace("T", " ").slice(0, 16);
}

/** A time as people write it: "Dec 17, 2:06 AM", with the year only when it isn't this one. */
function friendlyTime(value: unknown): string {
  if (typeof value !== "string" || value === "") return "";
  const time = new Date(value.length === 10 ? `${value}T00:00:00` : value.replace(/([+-]\d{2})(\d{2})$/, "$1:$2"));
  if (Number.isNaN(time.getTime())) return value;
  const sameYear = time.getFullYear() === new Date().getFullYear();
  const day = time.toLocaleDateString(undefined, { month: "short", day: "numeric", year: sameYear ? undefined : "numeric" });
  return value.length === 10 ? day : `${day}, ${time.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`;
}

const SYSTEM_LABELS: Record<string, string> = {
  INBOX: "Inbox",
  SENT: "Sent",
  DRAFT: "Draft",
  SPAM: "Spam",
  TRASH: "Trash",
  STARRED: "Starred",
  IMPORTANT: "Important",
  UNREAD: "",
  CHAT: "Chat",
};

/** A Gmail label as Gmail shows it: "CATEGORY_UPDATES" is "Updates", "INBOX" is "Inbox". */
function labelName(id: string): string {
  if (id in SYSTEM_LABELS) return SYSTEM_LABELS[id];
  if (id.startsWith("CATEGORY_")) return id.slice(9).charAt(0) + id.slice(10).toLowerCase();
  if (id.startsWith("Label_")) return "";
  return id;
}

function bytes(value: unknown): string {
  if (typeof value !== "number") return "";
  if (value < 1000) return `${value} B`;
  if (value < 1e6) return `${(value / 1e3).toFixed(1)} KB`;
  return `${(value / 1e6).toFixed(1)} MB`;
}

function cell(kind: string, value: unknown): m.Children {
  if (value === null || value === undefined || value === "") return m("span", { class: "text-faint" }, "—");
  switch (kind) {
    case "time":
      return m("span", { class: "text-secondary tabular-nums" }, friendlyTime(value));
    case "people": {
      const people = parseJson(value);
      if (!Array.isArray(people)) return String(value);
      const first = people[0] as { name?: string; email?: string } | undefined;
      const name = first?.name || first?.email || "";
      return [name, people.length > 1 ? m("span", { class: "text-faint" }, ` +${people.length - 1}`) : null];
    }
    case "list": {
      const items = parseJson(value);
      if (!Array.isArray(items)) return String(value);
      return m("span", { class: "truncate text-secondary" }, items.map((item) => labelName(String(item))).filter(Boolean).join(", "));
    }
    case "tag":
      return m("span", { class: "text-secondary" }, String(value));
    case "bool":
      return value === 1 || value === true ? m("span", { class: "text-secondary" }, "Yes") : m("span", { class: "text-faint" }, "—");
    case "bytes":
      return m("span", { class: "text-secondary tabular-nums" }, bytes(value));
    case "km":
      return m("span", { class: "text-secondary tabular-nums" }, typeof value === "number" ? `${(value / 1000).toFixed(1)} km` : String(value));
    case "metres":
      return m("span", { class: "text-secondary tabular-nums" }, typeof value === "number" ? `${Math.round(value)} m` : String(value));
    case "duration": {
      if (typeof value !== "number") return String(value);
      const hours = Math.floor(value / 3600);
      const minutes = Math.round((value % 3600) / 60);
      return m("span", { class: "text-secondary tabular-nums" }, hours ? `${hours}h ${String(minutes).padStart(2, "0")}m` : `${minutes}m`);
    }
    case "number":
      return m("span", { class: "text-secondary tabular-nums" }, String(value));
    case "id":
      return m("span", { class: `${MONO} text-faint` }, String(value));
    default:
      return String(value);
  }
}

const IS_END = new Set(["bytes", "km", "metres", "duration", "number"]);

function columnWidth(kind: string): string {
  return (
    {
      time: "150px",
      people: "minmax(120px,1fr)",
      text: "minmax(160px,2fr)",
      list: "minmax(120px,1.2fr)",
      tag: "minmax(80px,0.8fr)",
      bool: "84px",
      bytes: "76px",
      km: "84px",
      metres: "72px",
      duration: "76px",
      number: "64px",
      id: "minmax(90px,0.8fr)",
    }[kind] ?? "minmax(100px,1fr)"
  );
}

// ---- when the records are from: one series of bars --------------------------------------------------------------

// The reference palette's single-series blue (dataviz palette, sequential 450), checked against the page surface.
const BAR_COLOR = "#2a78d6";

function dayAfter(day: string, days: number, months = 0, years = 0): string {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(Date.UTC(year + years, month - 1 + months, date + days)).toISOString().slice(0, 10);
}

/** The first day a bar covers, and the day after its last. */
function bucketBounds(key: string, unit: Profile["unit"]): { from: string; until: string } {
  if (unit === "week") return { from: key, until: dayAfter(key, 7) };
  if (unit === "month") return { from: `${key}-01`, until: dayAfter(`${key}-01`, 0, 1) };
  return { from: `${key}-01-01`, until: `${Number(key) + 1}-01-01` };
}

function bucketLabel(key: string, unit: Profile["unit"]): string {
  if (unit === "year") return key;
  const date = new Date(`${unit === "month" ? `${key}-01` : key}T00:00:00`);
  return unit === "month"
    ? date.toLocaleDateString(undefined, { month: "short", year: "numeric" })
    : `Week of ${date.toLocaleDateString(undefined, { month: "short", day: "numeric" })}`;
}

/** Records per week, month or year, as one row of bars across the whole width: each bar a column that grows to fit,
 *  rounded at its top, a hairline of room between them, and its count on hover. */
function Histogram(): m.Component<{ profile: Profile; explorer: Explorer }> {
  let hovered: number | null = null;
  return {
    view({ attrs: { profile, explorer } }) {
      const buckets = profile.buckets;
      if (buckets.length === 0) return null;
      const max = Math.max(...buckets.map((bucket) => bucket.count), 1);
      const picked = explorer.range === null ? -1 : buckets.findIndex((bucket) => bucket.key === explorer.range?.key);
      const shown = hovered !== null ? buckets[hovered] : picked >= 0 ? buckets[picked] : null;
      const isLit = (index: number): boolean => (hovered !== null ? hovered === index || picked === index : picked < 0 || picked === index);
      return m("div.sd-histogram", { class: "flex w-full flex-col gap-1.5" }, [
        m("div", { class: "flex items-baseline justify-between type-helper text-faint" }, [
          m("span", `Records per ${profile.unit}`),
          shown
            ? m("span", { class: "text-primary tabular-nums" }, `${bucketLabel(shown.key, profile.unit)} · ${shown.count.toLocaleString()}`)
            : m("span", { class: "tabular-nums" }, `Click a bar to see its records · most in one ${profile.unit}: ${max.toLocaleString()}`),
        ]),
        m(
          "div",
          {
            role: "img",
            "aria-label": `Records per ${profile.unit}, from ${bucketLabel(buckets[0].key, profile.unit)} to ${bucketLabel(buckets[buckets.length - 1].key, profile.unit)}`,
            class: "flex h-14 items-end gap-0.5 border-b border-default",
            onmouseleave: () => (hovered = null),
          },
          buckets.map((bucket, index) =>
            // The hit target is the whole column, taller than its bar.
            m(
              "div",
              {
                key: bucket.key,
                role: "button",
                tabindex: bucket.count ? 0 : -1,
                "aria-pressed": picked === index ? "true" : "false",
                "aria-label": `${bucketLabel(bucket.key, profile.unit)}: ${bucket.count.toLocaleString()} records. Show only these`,
                "data-bucket": bucket.key,
                class: `flex h-full min-w-0 flex-1 items-end ${bucket.count ? "cursor-pointer" : "cursor-default"}`,
                onmouseenter: () => (hovered = index),
                onclick: () => bucket.count && explorer.setRange(bucket, profile.unit),
                onkeydown: (event: KeyboardEvent) => {
                  if ((event.key === "Enter" || event.key === " ") && bucket.count) {
                    event.preventDefault();
                    explorer.setRange(bucket, profile.unit);
                  }
                },
              },
              m("div", {
                class: "w-full rounded-t-[4px] transition-opacity duration-(--dur-fast)",
                style: `height:${bucket.count === 0 ? 0 : Math.max(2, (bucket.count / max) * 100)}%;background:${BAR_COLOR};opacity:${isLit(index) ? 1 : 0.35}`,
              }),
            ),
          ),
        ),
        m("div", { class: "flex justify-between type-tag text-faint" }, [
          m("span", bucketLabel(buckets[0].key, profile.unit)),
          m("span", bucketLabel(buckets[buckets.length - 1].key, profile.unit)),
        ]),
      ]);
    },
  };
}

// ---- the parts of the view --------------------------------------------------------------------------------------

function stat(label: string, value: m.Children): m.Vnode {
  return m("div", { class: "flex min-w-0 flex-col gap-0.5" }, [
    m("span", { class: "type-helper text-faint" }, label),
    m("span", { class: "type-heading text-primary tabular-nums" }, value),
  ]);
}

function dayOf(value: string | null): string {
  if (!value) return "—";
  return new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function searchBox(explorer: Explorer): m.Vnode {
  return m(
    "label.sd-records-search",
    { class: "flex h-10 min-w-48 flex-1 cursor-text items-center gap-2 text-faint focus-within:text-secondary" },
    [
      m.trust(icon("search", { size: 14, className: "shrink-0" })),
      m("input", {
        type: "search",
        placeholder: "Filter records",
        "aria-label": "Filter records",
        value: explorer.query,
        class: "min-w-0 flex-1 bg-transparent text-(length:--font-size-row) text-primary outline-none placeholder:text-faint",
        oninput: (event: InputEvent) => explorer.search((event.target as HTMLInputElement).value),
      }),
    ],
  );
}

function openRecord(explorer: Explorer, id: string, event: Event): void {
  const scroller = (event.currentTarget as HTMLElement).closest(".sd-table-scroll");
  explorer.tableScroll = scroller instanceof HTMLElement ? scroller.scrollTop : 0;
  void explorer.select(id);
}

function listEnd(explorer: Explorer): m.Children {
  const records = explorer.records;
  if (records === null || records.rows.length === 0) return null;
  if (records.next_offset !== null) {
    return m("div.sd-more", { class: "flex h-12 items-center justify-center" }, explorer.isLoading ? m("div.spinner.spinner--sm") : null);
  }
  return m("div", { class: "flex h-12 items-center justify-center type-helper text-faint" }, `All ${records.total.toLocaleString()} shown`);
}

function recordsTable(explorer: Explorer): m.Children {
  const records = explorer.records;
  if (records === null) {
    return m(
      "div.sd-records-loading",
      { "aria-busy": "true" },
      Array.from({ length: 14 }, (_, index) =>
        m("div", { key: index, class: "flex h-8 items-center gap-6 border-b border-subtle px-5" }, [
          m("div", { class: "h-2.5 w-28 animate-pulse rounded bg-fill-active" }),
          m("div", { class: "h-2.5 w-32 animate-pulse rounded bg-fill-active" }),
          m("div", { class: "h-2.5 flex-1 animate-pulse rounded bg-fill-active", style: `max-width:${260 + ((index * 53) % 180)}px` }),
        ]),
      ),
    );
  }
  const template = records.columns.map((column) => columnWidth(column.kind)).join(" ");
  const style = `grid-template-columns:${template}`;
  return m("div.sd-records-table", { role: "table", class: `min-w-0 ${explorer.isLoading ? "opacity-60" : ""}` }, [
    m(
      "div",
      { role: "row", style, class: "sticky top-0 z-(--z-content) grid h-7 items-center gap-3 border-b border-subtle bg-surface px-5 type-helper text-secondary" },
      records.columns.map((column) =>
        m("div", { role: "columnheader", class: `truncate ${IS_END.has(column.kind) ? "text-right" : ""}` }, column.label),
      ),
    ),
    records.rows.length === 0
      ? m("div", { class: "px-4 py-3 type-body text-faint" }, "No records match.")
      : records.rows.slice(0, explorer.isFullyDrawn ? records.rows.length : 30).map((row, index) => {
          const id = records.ids[index];
          const isSelected = explorer.selected === id;
          return m(
            "div.sd-record-row",
            {
              key: id,
              role: "row",
              tabindex: 0,
              "data-record": id,
              style,
              class: `grid h-8 cursor-pointer items-center gap-3 border-b border-subtle px-5 text-(length:--font-size-row) ${
                isSelected ? "bg-fill-active" : "hover:bg-fill-hover"
              }`,
              onclick: (event: MouseEvent) => openRecord(explorer, id, event),
              onmouseenter: () => explorer.prefetch(id),
              onkeydown: (event: KeyboardEvent) => {
                if (event.key === "Enter") openRecord(explorer, id, event);
              },
            },
            records.columns.map((column, columnIndex) =>
              m("div", { role: "cell", class: `min-w-0 truncate ${IS_END.has(column.kind) ? "text-right" : ""}` }, cell(column.kind, row[columnIndex])),
            ),
          );
        }),
  ]);
}

const ITEM_LABELS: Record<string, string> = { email: "Email", calendar: "Event", strava: "Activity" };

type CalendarTime = { dateTime?: string; date?: string; timeZone?: string } | undefined;

function whenOf(start: CalendarTime, end: CalendarTime): string {
  if (start?.date) {
    const day = new Date(`${start.date}T00:00:00`);
    return `${day.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" })} · all day`;
  }
  if (!start?.dateTime) return "";
  const from = new Date(start.dateTime);
  const to = end?.dateTime ? new Date(end.dateTime) : null;
  const day = from.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" });
  const time = (date: Date): string => date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return `${day} · ${time(from)}${to ? ` – ${time(to)}` : ""}`;
}

const WEEKDAYS: Record<string, string> = { MO: "Monday", TU: "Tuesday", WE: "Wednesday", TH: "Thursday", FR: "Friday", SA: "Saturday", SU: "Sunday" };

/** A calendar repeat rule as people say it: "Every week on Sunday, until Feb 22, 2027". Falls back to the rule. */
function repeatInWords(rules: string): string {
  const rule = rules.split("\n").find((line) => line.startsWith("RRULE:"));
  if (!rule) return rules;
  const parts = Object.fromEntries(rule.slice(6).split(";").map((part) => part.split("=") as [string, string]));
  const unit = { DAILY: "day", WEEKLY: "week", MONTHLY: "month", YEARLY: "year" }[parts.FREQ as string];
  if (!unit) return rules;
  const every = Number(parts.INTERVAL ?? "1");
  let text = every > 1 ? `Every ${every} ${unit}s` : `Every ${unit}`;
  if (parts.BYDAY) text += ` on ${parts.BYDAY.split(",").map((day: string) => WEEKDAYS[day.slice(-2)] ?? day).join(", ")}`;
  if (parts.UNTIL) {
    const until = parts.UNTIL as string;
    const day = new Date(`${until.slice(0, 4)}-${until.slice(4, 6)}-${until.slice(6, 8)}T00:00:00`);
    text += `, until ${day.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}`;
  } else if (parts.COUNT) {
    text += `, ${parts.COUNT} times`;
  }
  return text;
}

function eventFact(label: string, value: m.Children): m.Children {
  if (value === null || value === undefined || value === "") return null;
  return m("div", { class: "grid grid-cols-[112px_minmax(0,1fr)] gap-4 py-1.5" }, [
    m("span", { class: "type-body text-secondary" }, label),
    m("span", { class: "min-w-0 break-words type-body text-primary" }, value),
  ]);
}

/** An event as Google Calendar sent it, drawn as an event: its title and time, then where, who and how to join. */
function eventItem(raw: unknown, link: string | null): m.Children {
  if (typeof raw !== "object" || raw === null) return m("p", { class: "type-body text-secondary" }, "This event has no details.");
  const event = raw as Record<string, unknown>;
  const attendees = Array.isArray(event.attendees) ? (event.attendees as { email?: string; displayName?: string; responseStatus?: string; self?: boolean }[]) : [];
  const answer: Record<string, string> = { accepted: "going", declined: "not going", tentative: "maybe", needsAction: "no answer" };
  const conference = event.conferenceData as { entryPoints?: { uri?: string; entryPointType?: string }[] } | undefined;
  const meeting = (event.hangoutLink as string | undefined) ?? conference?.entryPoints?.find((entry) => entry.entryPointType === "video")?.uri;
  const organizer = event.organizer as { email?: string; displayName?: string } | undefined;
  const recurrence = Array.isArray(event.recurrence) ? (event.recurrence as string[]).join("\n") : "";
  return [
    m("div", { class: "flex items-start gap-3" }, [
      m("h2", { class: "min-w-0 flex-1 type-heading text-primary" }, (event.summary as string | undefined) || "(No title)"),
      link
        ? m("a", { href: link, target: "_blank", rel: "noopener noreferrer", class: "mt-0.5 flex shrink-0 items-center gap-1 text-(length:--font-size-row) text-secondary hover:text-primary" }, [
            "Open in Google Calendar",
            m.trust(icon("arrow-up-right", { size: 13 })),
          ])
        : null,
    ]),
    m("div", { class: "mt-1 type-body text-secondary" }, [
      whenOf(event.start as CalendarTime, event.end as CalendarTime),
      event.status === "cancelled" ? " · cancelled" : "",
    ]),
    m("div", { class: "mt-4" }, [
      eventFact("Where", event.location as string | undefined),
      eventFact("Organizer", organizer ? organizer.displayName || organizer.email : null),
      eventFact(
        "Meeting",
        meeting ? m("a", { href: meeting, target: "_blank", rel: "noopener noreferrer", class: "text-accent hover:underline" }, "Join the meeting") : null,
      ),
      eventFact(
        attendees.length ? `People (${attendees.length})` : "People",
        attendees.length
          ? m(
              "div",
              { class: "flex flex-col gap-0.5" },
              attendees.map((person) =>
                m("span", [
                  person.displayName || person.email || "Someone",
                  m("span", { class: "ml-2 type-helper text-faint" }, answer[person.responseStatus ?? ""] ?? ""),
                ]),
              ),
            )
          : null,
      ),
      eventFact("Repeats", recurrence ? repeatInWords(recurrence) : null),
    ]),
    typeof event.description === "string" && event.description.trim()
      ? m("div", { class: "mt-5" }, [
          m("h3", { class: "mb-1.5 type-section text-faint" }, "Description"),
          m("div", { class: "break-words whitespace-pre-wrap type-body text-primary [&_a]:text-accent [&_a]:underline" }, m.trust(sanitizedHtml(event.description))),
        ])
      : null,
  ];
}

/** A Slack message as Slack shows one: who wrote it and when, in which channel, its text, and how it was answered. */
function slackItem(detail: RecordDetail): m.Children {
  const message = (typeof detail.raw === "object" && detail.raw !== null ? detail.raw : {}) as Record<string, unknown>;
  const value = (name: string): unknown => detail.values.find(([key]) => key === name)?.[1];
  const sent = typeof value("sent_at") === "string" ? new Date(String(value("sent_at"))) : null;
  const reactions = Array.isArray(message.reactions) ? (message.reactions as { name?: string; count?: number }[]) : [];
  const replies = Number(value("replies") ?? 0);
  return [
    m("div", { class: "flex items-start gap-3" }, [
      m("h2", { class: "min-w-0 flex-1 type-heading text-primary" }, String(message.channel ?? value("channel") ?? "Message")),
    ]),
    m("div", { class: "mt-1 type-body text-secondary" }, sent ? sent.toLocaleString(undefined, { weekday: "long", month: "long", day: "numeric", hour: "numeric", minute: "2-digit" }) : ""),
    m("div", { class: "mt-5" }, [
      m("div", { class: "type-body font-semibold text-primary" }, String(message.user_name ?? value("author") ?? "")),
      m("p", { class: "mt-1 break-words whitespace-pre-wrap type-body text-primary" }, String(message.text ?? value("text") ?? "")),
    ]),
    reactions.length || replies
      ? m("div", { class: "mt-3 flex flex-wrap items-center gap-2 type-helper text-faint" }, [
          reactions.map((reaction) => m("span", { class: "rounded-full border border-default px-2 py-0.5" }, `:${reaction.name ?? ""}: ${reaction.count ?? 1}`)),
          replies ? m("span", `${replies} ${replies === 1 ? "reply" : "replies"}`) : null,
        ])
      : null,
  ];
}

function itemView(explorer: Explorer, detail: RecordDetail | null): m.Children {
  if (explorer.source === "email") {
    if (detail === null) return m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
    if (!detail.item_ref) return m("p", { class: "type-body text-secondary" }, "This email isn't rendered yet; it will be after the next sync. Its stored record is here meanwhile.");
    return emailReader(explorer.emailItem, false);
  }
  if (explorer.source === "strava") return stravaReader(explorer.stravaItem, false);
  if (detail === null) return m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
  if (explorer.source === "slack") return slackItem(detail);
  return eventItem(detail.raw, detail.link);
}

function valueText(value: unknown): string {
  const parsed = parseJson(value);
  if (typeof parsed === "object" && parsed !== null) return JSON.stringify(parsed, null, 2);
  return value === null ? "null" : String(value);
}

/** One record across the whole tab, in place of the table: every column it is stored with beside the raw record as the
 *  service sent it, with the way back to the table, and to the records either side of it. */
function RecordPage(): m.Component<{ explorer: Explorer }> {
  let onKeydown: ((event: KeyboardEvent) => void) | null = null;
  return {
    oncreate({ attrs: { explorer } }) {
      onKeydown = (event: KeyboardEvent) => {
        if (event.key === "Escape") {
          void explorer.select(null);
          m.redraw();
        }
      };
      document.addEventListener("keydown", onKeydown);
    },
    onremove() {
      if (onKeydown !== null) document.removeEventListener("keydown", onKeydown);
    },
    view({ attrs: { explorer } }) {
      const detail = explorer.detail;
      // The thing itself and how it is stored, side by side where there is room, the stored record under it where not.
      const stored =
        detail === null
          ? null
          : m("aside.sd-stored", { class: "min-w-0" }, [
              m("h3", { class: "type-section text-faint" }, "Stored record"),
              m("p", { class: "mt-0.5 mb-3 type-helper text-faint" }, "How your copy keeps it, and exactly what the service sent."),
              m(
                "div.sd-values",
                { class: "mb-4" },
                detail.values.map(([name, value]) =>
                  m("div", { class: "grid grid-cols-[136px_minmax(0,1fr)] gap-3 py-1" }, [
                    m("span", { class: "truncate font-mono text-[11.5px] text-faint", title: name }, name),
                    m("span", { class: `font-mono text-[11.5px] break-words whitespace-pre-wrap ${value === null ? "text-faint" : "text-secondary"}` }, valueText(value)),
                  ]),
                ),
              ),
              m(
                "pre.sd-raw",
                { class: "overflow-auto rounded-md bg-surface-secondary p-3 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all text-secondary" },
                JSON.stringify(detail.raw, null, 2),
              ),
            ]);
      return m("div.sd-record-page", { class: "flex h-full min-h-0 flex-col" }, [
        m(
          "div.sd-item",
          { "data-item": explorer.source, class: "sd-page-in min-h-0 flex-1 overflow-y-auto" },
          [
            m("div", { class: "px-5 pt-3.5" }, [
              m(
                "button.sd-record-back",
                {
                  type: "button",
                  class: "flex h-7 cursor-pointer items-center gap-1 text-(length:--font-size-row) text-secondary hover:text-primary",
                  onclick: () => {
                    void explorer.select(null);
                  },
                },
                [m.trust(icon("chevron-left", { size: 14, className: "-ml-[3px]" })), "Back"],
              ),
            ]),
            m("div", { class: "grid grid-cols-1 gap-x-10 gap-y-10 px-5 pt-3 pb-10 min-[1200px]:grid-cols-[minmax(0,780px)_minmax(280px,1fr)]" }, [
              m("div.sd-item-body", { class: "min-w-0" }, itemView(explorer, detail)),
              stored,
            ]),
          ],
        ),
      ]);
    },
  };
}

/** The Data tab: what a connection has copied, as data. */
export function DataExplorer(): m.Component<{ source: string; bytes: string | null }> {
  return {
    oninit({ attrs: { source } }) {
      const explorer = explorerOf(source);
      explorer.isFullyDrawn = explorer.tableScroll > 0;
      explorer.open();
    },
    oncreate({ attrs: { source } }) {
      const explorer = explorerOf(source);
      if (explorer.isFullyDrawn) return;
      requestAnimationFrame(() =>
        setTimeout(() => {
          explorer.isFullyDrawn = true;
          m.redraw();
        }, 0),
      );
    },
    view({ attrs: { source, bytes: size } }) {
      const explorer = explorerOf(source);
      const profile = explorer.profile;
      if (explorer.selected !== null) {
        return m("div.sd-explorer", { "data-source": source, class: "flex h-full min-h-0 flex-col" }, m(RecordPage, { explorer }));
      }
      return m("div.sd-explorer", { "data-source": source, class: "flex h-full min-h-0 flex-col" }, [
        m("div.sd-profile", { class: "flex shrink-0 flex-col gap-5 px-5 pt-2 pb-4" }, [
          m("div", { class: "flex flex-wrap items-end gap-x-8 gap-y-3" }, [
            stat("Records", profile ? profile.total.toLocaleString() : "…"),
            stat("Oldest", profile ? dayOf(profile.first) : "…"),
            stat("Newest", profile ? dayOf(profile.last) : "…"),
            stat("Space", size ?? "—"),
          ]),
          profile
            ? m(Histogram, { profile, explorer })
            : m("div", { class: "flex w-full flex-col gap-1.5", "aria-hidden": "true" }, [
                m("div", { class: "h-3 w-28 animate-pulse rounded bg-fill-active" }),
                m("div", { class: "h-14 w-full animate-pulse rounded bg-fill-faint" }),
                m("div", { class: "h-3" }),
              ]),
        ]),
        m("div.sd-search-row", { class: "flex shrink-0 items-center gap-3 border-t border-default px-5" }, [
          searchBox(explorer),
          explorer.range && profile
            ? m("span.sd-range", { class: "flex shrink-0 items-center gap-1 rounded-full bg-fill-active py-0.5 pr-1 pl-2.5 type-helper text-primary" }, [
                bucketLabel(explorer.range.key, profile.unit),
                m(
                  "button",
                  { type: "button", "aria-label": "Show every record", class: "flex size-4 cursor-pointer items-center justify-center rounded-full text-faint hover:text-primary", onclick: () => explorer.setRange(null, profile.unit) },
                  m.trust(icon("close", { size: 11 })),
                ),
              ])
            : null,
          (explorer.query.trim() || explorer.range) && explorer.records !== null
            ? m("span", { class: "shrink-0 type-helper text-faint tabular-nums" }, `${explorer.records.total.toLocaleString()} ${explorer.records.total === 1 ? "match" : "matches"}`)
            : null,
        ]),
        explorer.error ? m("div", { class: "px-5 pb-2 type-helper text-danger" }, explorer.error) : null,
        m("div", { class: "flex min-h-0 flex-1 border-t border-default" }, [
          m(
            "div.sd-table-scroll",
            {
              class: "min-h-0 min-w-0 flex-1 overflow-auto",
              oncreate: ({ dom }: m.VnodeDOM) => {
                (dom as HTMLElement).scrollTop = explorer.tableScroll;
              },
              // Near the end of what is loaded, the next records are read and added: one long list, no pages.
              onscroll: (event: Event) => {
                const scroller = event.currentTarget as HTMLElement;
                if (scroller.scrollTop + scroller.clientHeight > scroller.scrollHeight - 600) void explorer.loadMore();
              },
            },
            [recordsTable(explorer), listEnd(explorer)],
          ),
        ]),
      ]);
    },
  };
}
