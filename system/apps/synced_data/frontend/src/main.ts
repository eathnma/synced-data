// The Synced data page, drawn with the design system Files uses (system/libs/workspace_ui), so the two read as
// one family: Files' sidebar rows, page header, buttons, switches, badges and list rows. Everything it shows is read
// from the app's server: the sources and their syncs, each one's records, settings and access.

import "./style.css";

import m from "mithril";

import { badgeClass, type BadgeTone } from "@imbue/workspace-ui/src/components/Badge";
import { Button, buttonClass } from "@imbue/workspace-ui/src/components/Button";
import { hoverTooltipAttrs } from "@imbue/workspace-ui/src/components/hoverTooltip";
import { alertDotIcon, icon, type IconName } from "@imbue/workspace-ui/src/components/icons";
import { Modal } from "@imbue/workspace-ui/src/components/Modal";
import { SegmentedControl } from "@imbue/workspace-ui/src/components/segmentedControl";

import { PERMISSION_RESOLUTIONS, sendToEmbedder, setEmbedderMessageHandler } from "@imbue/workspace-ui/src/embed";
import { matchesQuery } from "@imbue/workspace-ui/src/search";

import { serviceMarkUrl } from "./serviceMarks";
import { DataExplorer, isRecordOpen, prefetchData, profileOf } from "./explorer";

// ---- what the server says --------------------------------------------------------------------------------------

interface Sync {
  request_id: string;
  opened_at: string;
  closed_at: string | null;
  outcome: string | null;
  opened_by: string | null;
}

interface Source {
  source_id: string;
  name: string;
  kind: string;
  bytes_on_disk: number | null;
  is_syncing: boolean;
  is_paused: boolean;
  sync_started_at: string | null;
  last_synced_at: string | null;
  last_sync_outcome: string | null;
  last_sync_ended_at: string | null;
  recent_syncs: Sync[];
  progress: { stage: string | null; items_downloaded: number | null; stages_done: number; stages_total: number } | null;
}

interface Library {
  is_set_up: boolean;
  is_sample?: boolean;
  library_folder: string;
  total_bytes: number | null;
  other_bytes: number | null;
  sources: Source[];
}

interface LogLine {
  at: string;
  level: string;
  message: string;
}

interface SyncLog {
  opened_at: string;
  closed_at: string | null;
  outcome: string | null;
  is_log_kept: boolean;
  lines: LogLine[];
}

// ---- each source's settings and access, as the server reads them (settings.py) -----------------------------------

interface SourceSettings {
  range: string;
  big: string;
  syncing: "on" | "paused";
  calendars: string[] | null;
}

interface Access {
  account: string | null;
  can_read: boolean;
  can_change: boolean;
  is_full: boolean;
  through_computer: boolean;
}

interface SourceDetails {
  source_id: string;
  kind: string;
  settings: SourceSettings;
  access: Access | null;
  calendars: string[];
}

/** What a source's copy is made of, for the words around its settings. */
const NOUNS: Record<string, { plural: string; account: string }> = {
  email: { plural: "mail", account: "mail" },
  calendar: { plural: "events", account: "calendars" },
  strava: { plural: "activities", account: "activities" },
};

const details = new Map<string, SourceDetails>();
const detailErrors = new Map<string, string>();

async function loadDetails(sourceId: string): Promise<void> {
  try {
    const response = await fetch(`/api/sources/${encodeURIComponent(sourceId)}/details`, { cache: "no-store" });
    if (!response.ok) throw await failureOf(response, "Couldn't read this source's settings");
    details.set(sourceId, (await response.json()) as SourceDetails);
    detailErrors.delete(sourceId);
  } catch (error) {
    detailErrors.set(sourceId, error instanceof Error ? error.message : String(error));
  }
  m.redraw();
}

type Draft = SourceSettings;

// ---- state ------------------------------------------------------------------------------------------------------

let library: Library | null = null;
let loadError = false;
const starting = new Set<string>();

// ---- connected accounts and the services to connect (ported from Files: models/accounts.ts, models/connect.ts) ----

interface ConnectedAccount {
  key: string;
  scope: string;
  service: string;
  account: string | null;
  access: string;
  permissions: string[];
  data_type: string | null;
}

let accounts: ConnectedAccount[] | null = null;

async function loadAccounts(): Promise<void> {
  try {
    const response = await fetch("/api/accounts", { cache: "no-store" });
    if (response.ok) accounts = ((await response.json()) as { accounts: ConnectedAccount[] }).accounts;
  } catch {
    // The sidebar keeps the accounts it last read.
  }
  m.redraw();
}

/** The logo scope of each kind of data Synced data keeps. */
const KIND_SCOPES: Record<string, string> = { email: "google-gmail", calendar: "google-calendar", strava: "strava", slack: "slack" };

/** Connected accounts nothing is copied from yet: Synced data keeps no source of their kind. */
function uncopiedAccounts(): ConnectedAccount[] {
  const kept = new Set(sources().map((source) => source.kind));
  return (accounts ?? []).filter((account) => account.data_type === null || !kept.has(account.data_type));
}

interface ServiceOffer {
  service: string;
  name: string;
  scopes: string[];
  scope: string;
  permission: string;
}

type OfferState =
  | { kind: "idle" }
  | { kind: "asking" }
  | { kind: "waiting"; requestId: string }
  | { kind: "denied" }
  | { kind: "failed"; message: string };

const IDLE: OfferState = { kind: "idle" };

/** Workspace -> embedder: open Imbue Studio's approval card on one permission request, as Files and the chat do. */
const OPEN_REQUEST_MODAL = "minds:open-request-modal";
/** After the user approves a connection, how long until the accounts are read once more. */
const GRANTED_REREAD_MS = 6000;

async function failureOf(response: Response, fallback: string): Promise<Error> {
  try {
    const body = (await response.json()) as { detail?: unknown; error?: unknown };
    const detail = typeof body.detail === "string" ? body.detail : typeof body.error === "string" ? body.error : null;
    return new Error(detail ?? `${fallback} (${response.status}).`);
  } catch {
    return new Error(`${fallback} (${response.status}).`);
  }
}

/** The services the Add connection page lists, and where connecting each stands. */
class ConnectCatalog {
  services: ServiceOffer[] | null = null;
  error: string | null = null;
  query = "";
  private readonly states = new Map<string, OfferState>();
  private isLoading = false;

  stateOf(service: string): OfferState {
    return this.states.get(service) ?? IDLE;
  }

  setState(service: string, state: OfferState): void {
    this.states.set(service, state);
    m.redraw();
  }

  async load(): Promise<void> {
    if (this.services !== null || this.isLoading) return;
    this.isLoading = true;
    this.error = null;
    try {
      const response = await fetch("/api/services");
      if (!response.ok) throw await failureOf(response, "Couldn't read the services you can connect");
      this.services = ((await response.json()) as { services: ServiceOffer[] }).services;
    } catch (error) {
      this.error = error instanceof Error ? error.message : String(error);
    } finally {
      this.isLoading = false;
      m.redraw();
    }
  }

  async request(service: string): Promise<string> {
    const response = await fetch("/api/connection-requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ service }),
    });
    if (!response.ok) throw await failureOf(response, "Couldn't ask Imbue Studio to connect it");
    return ((await response.json()) as { request_id: string }).request_id;
  }

  /** Take in the user's answers Studio reports; the services granted. */
  noteResolutions(resolutions: unknown): string[] {
    if (!Array.isArray(resolutions)) return [];
    const granted: string[] = [];
    for (const entry of resolutions) {
      if (typeof entry !== "object" || entry === null) continue;
      const { requestId, resolution } = entry as { requestId?: unknown; resolution?: unknown };
      for (const [service, state] of this.states) {
        if (state.kind !== "waiting" || state.requestId !== requestId) continue;
        if (resolution === "granted") {
          this.states.set(service, IDLE);
          granted.push(service);
        } else if (resolution === "denied") {
          this.states.set(service, { kind: "denied" });
        }
      }
    }
    m.redraw();
    return granted;
  }
}

const connect = new ConnectCatalog();

/** Open Imbue Studio's approval card on a request filed from the Add connection page. */
function reviewRequest(requestId: string): void {
  sendToEmbedder(OPEN_REQUEST_MODAL, { requestId });
}

/** Ask Imbue Studio to connect `offer`, and open Studio's approval card on the request at once: its "Sign in &
 *  approve" opens the service's sign-in, and its account choice offers a new account beside any already here. */
async function connectService(offer: ServiceOffer): Promise<void> {
  connect.setState(offer.service, { kind: "asking" });
  try {
    const requestId = await connect.request(offer.service);
    connect.setState(offer.service, { kind: "waiting", requestId });
    reviewRequest(requestId);
  } catch (error) {
    connect.setState(offer.service, { kind: "failed", message: error instanceof Error ? error.message : String(error) });
  }
}

// The user answered a request in Studio's approval card: a connected app shows in the sidebar, and one Synced data
// can copy starts copying at once.
setEmbedderMessageHandler(PERMISSION_RESOLUTIONS, (message) => {
  const granted = connect.noteResolutions(message.resolutions);
  if (granted.length === 0) return;
  for (const service of granted) if (copyableKindOf(service) !== null) void startCopying(service);
  void loadAccounts();
  setTimeout(() => void loadAccounts(), GRANTED_REREAD_MS);
});

// ---- copying a connected account, with no chat (the server's copying.py) -----------------------------------------

interface CopyingState {
  kind: string;
  name: string;
  stage: "preparing" | "adding" | "starting" | "done" | "failed";
  message: string | null;
  request_ids: string[];
}

/** The services and scopes Synced data copies on its own, by the kind of data each is. */
const COPYABLE: [prefix: string, kind: string][] = [
  ["google-gmail", "email"],
  ["google-calendar", "calendar"],
  ["slack", "slack"],
  ["strava", "strava"],
];
const COPYING_POLL_MS = 1500;

/** The kind of data a service or scope (`google-gmail`, `google-gmail-api`) copies as, or null for one it can't. */
function copyableKindOf(service: string): string | null {
  return COPYABLE.find(([prefix]) => service === prefix || service.startsWith(`${prefix}-`))?.[1] ?? null;
}

const copyingJobs = new Map<string, CopyingState>();
let copyingTimer: number | null = null;

function isCopyingBusy(state: CopyingState | undefined): boolean {
  return state !== undefined && state.stage !== "done" && state.stage !== "failed";
}

/** What setting a source up is doing now, in the person's words. */
function copyingWords(state: CopyingState): string {
  if (state.stage === "preparing") return "Getting syncing ready. The first time takes a few minutes.";
  if (state.stage === "adding") return `Adding ${state.name}…`;
  if (state.stage === "starting") return "Starting the first copy…";
  if (state.stage === "failed") return state.message ?? "Copying couldn't be set up.";
  return "Copying has started.";
}

/** Start copying `service`, and follow it until it is set up; then open its page, where the first copy shows. */
async function startCopying(service: string): Promise<void> {
  const kind = copyableKindOf(service);
  if (kind === null) return;
  copyingJobs.set(kind, { kind, name: service, stage: "preparing", message: null, request_ids: [] });
  m.redraw();
  try {
    const response = await fetch("/api/copying", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ service }),
    });
    if (!response.ok) throw await failureOf(response, "Couldn't start copying it");
    copyingJobs.set(kind, (await response.json()) as CopyingState);
  } catch (error) {
    copyingJobs.set(kind, { kind, name: service, stage: "failed", message: error instanceof Error ? error.message : String(error), request_ids: [] });
  }
  m.redraw();
  followCopying();
}

function followCopying(): void {
  if (copyingTimer !== null) return;
  copyingTimer = window.setTimeout(() => void pollCopying(), COPYING_POLL_MS);
}

async function pollCopying(): Promise<void> {
  copyingTimer = null;
  const finished: CopyingState[] = [];
  try {
    const response = await fetch("/api/copying", { cache: "no-store" });
    if (response.ok) {
      const { jobs } = (await response.json()) as { jobs: CopyingState[] };
      for (const job of jobs) {
        const before = copyingJobs.get(job.kind);
        if (isCopyingBusy(before) && job.stage === "done") finished.push(job);
        copyingJobs.set(job.kind, job);
      }
    }
  } catch {
    // Read again next time round.
  }
  if (finished.length > 0) {
    const kind = finished[0].kind;
    if (library?.is_sample === true) {
      // The sample gives way to the person's own data: start the page over on it, so nothing made up is kept.
      location.hash = kind;
      location.reload();
      return;
    }
    await refresh();
    go(kind);
  }
  m.redraw();
  if ([...copyingJobs.values()].some(isCopyingBusy)) followCopying();
}

interface Route {
  page: string;
  tab: "overview" | "data" | "used-by";
}

function readRoute(): Route {
  const [page, tab] = decodeURIComponent(location.hash.slice(1)).split("/");
  return {
    page: page || "overview",
    tab: tab === "settings" || tab === "permissions" ? "overview" : tab === "used-by" ? "used-by" : "data",
  };
}

let route = readRoute();
let draft: { id: string; value: Draft } | null = null;
let savedNote = "";
let removing = false;
let shownLog: { source: Source; sync: Sync; log: SyncLog | null; failed: boolean } | null = null;

window.addEventListener("hashchange", () => {
  route = readRoute();
  removing = false;
  savedNote = "";
  document.querySelector(".sd-main")?.scrollTo(0, 0);
  m.redraw();
});

function go(page: string, tab: Route["tab"] = "data"): void {
  if (page === "add") void connect.load();
  const isConnection = page !== "overview" && page !== "add";
  location.hash = isConnection && tab === "overview" ? `${page}/settings` : isConnection && tab === "used-by" ? `${page}/used-by` : page;
}

function sources(): Source[] {
  return library?.sources ?? [];
}

// ---- formatting -------------------------------------------------------------------------------------------------

function formatBytes(bytes: number | null): string | null {
  if (!bytes) return null;
  const units = ["bytes", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value.toFixed(unit === 0 || value >= 100 ? 0 : 1)} ${units[unit]}`;
}

function parseTime(iso: string | null): Date | null {
  if (!iso) return null;
  const time = new Date(iso);
  return Number.isNaN(time.getTime()) ? null : time;
}

function ago(iso: string | null): string {
  const time = parseTime(iso);
  if (!time) return "";
  const seconds = Math.round((Date.now() - time.getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.round(hours / 24);
  return days < 14 ? `${days} day${days === 1 ? "" : "s"} ago` : time.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function fullDate(iso: string | null): string {
  const time = parseTime(iso);
  return time ? time.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
}

function duration(from: string | null, to: string | null): string {
  const start = parseTime(from);
  if (!start) return "";
  const end = parseTime(to) ?? new Date();
  const minutes = Math.max(1, Math.round((end.getTime() - start.getTime()) / 60000));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} hr ${minutes % 60} min`;
}

// ---- a source's state -------------------------------------------------------------------------------------------

function isBusy(source: Source): boolean {
  return source.is_syncing || starting.has(source.source_id);
}

interface Status {
  tone: BadgeTone;
  label: string;
  detail: string;
}

function statusOf(source: Source): Status {
  if (isBusy(source)) {
    const progress = source.progress;
    const count = progress?.items_downloaded ? `${progress.items_downloaded.toLocaleString()} so far` : "";
    return { tone: "neutral", label: "Syncing", detail: [progress?.stage, count].filter(Boolean).join(" · ") || "starting" };
  }
  if (source.is_paused) return { tone: "warning", label: "Paused", detail: "" };
  if (source.last_sync_outcome === "failed") return { tone: "danger", label: "Didn't finish", detail: ago(source.last_sync_ended_at) };
  if (source.last_synced_at) return { tone: "success", label: "Up to date", detail: `as of ${ago(source.last_synced_at)}` };
  return { tone: "neutral", label: "Not synced yet", detail: "" };
}

function badge(tone: BadgeTone, label: m.Children): m.Vnode {
  return m("span", { class: badgeClass(tone) }, label);
}

function markOf(scope: string, name: string, sizeClass: string, faint = ""): m.Vnode {
  const url = serviceMarkUrl(scope);
  if (url) return m("img", { src: url, alt: "", draggable: false, class: `${sizeClass} shrink-0 object-contain ${faint}` });
  return m("span", { class: `${sizeClass} flex shrink-0 items-center justify-center text-faint ${faint}` }, m.trust(icon("globe", { size: 16 })));
}

function sourceMark(source: Source, sizeClass: string, faint = ""): m.Vnode {
  return markOf(KIND_SCOPES[source.kind] ?? source.kind, source.name, sizeClass, faint);
}

// ---- syncing ----------------------------------------------------------------------------------------------------

async function startSync(sourceId: string | null): Promise<void> {
  const targets = sourceId === null ? sources().map((source) => source.source_id) : [sourceId];
  targets.forEach((id) => starting.add(id));
  m.redraw();
  try {
    const response = await fetch("/api/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sourceId === null ? {} : { source_id: sourceId }),
    });
    if (!response.ok) throw await failureOf(response, "The sync couldn't be started");
    const started = ((await response.json()) as { request_ids?: string[] }).request_ids ?? [];
    if (started.length === 0) {
      // Nothing to sync (a paused source): it isn't syncing, so it doesn't show as starting.
      targets.forEach((id) => starting.delete(id));
      m.redraw();
      return;
    }
    setTimeout(() => void refresh(), 1000);
    // A sync with nothing to do ends before a read can see it running; stop showing it as starting.
    setTimeout(() => {
      targets.forEach((id) => starting.delete(id));
      m.redraw();
    }, 15000);
  } catch {
    targets.forEach((id) => starting.delete(id));
    m.redraw();
  }
}

let isPrefetched = false;

/** Once the page has drawn, read each connection's data in the background, one after another, so opening any of
 *  them shows its records at once. */
function prefetchAll(): void {
  if (isPrefetched || library === null) return;
  isPrefetched = true;
  const kinds = library.sources.map((source) => source.kind).filter((kind) => kind in DATA_VIEWS);
  kinds.forEach((kind, index) => setTimeout(() => prefetchData(kind), 300 + index * 250));
}

async function refresh(): Promise<void> {
  try {
    const response = await fetch("/api/library", { cache: "no-store" });
    if (!response.ok) throw new Error(String(response.status));
    library = (await response.json()) as Library;
    loadError = false;
    // A sync this page asked for stops showing as starting once a read sees it running.
    for (const source of library.sources) if (source.is_syncing) starting.delete(source.source_id);
    prefetchAll();
  } catch {
    loadError = true;
  }
  m.redraw();
}

// ---- sidebar: the same rows Files draws -------------------------------------------------------------------------

function rowClass(isCurrent: boolean, isFaint: boolean): string {
  return `flex h-7 w-full shrink-0 cursor-pointer items-center gap-2 rounded-md px-2 text-left text-(length:--font-size-row) ${
    isCurrent
      ? `bg-fill-active ${isFaint ? "text-faint" : "text-primary"}`
      : isFaint
        ? "text-faint hover:bg-fill-hover hover:text-secondary"
        : "text-secondary hover:bg-fill-hover hover:text-primary"
  }`;
}

function sectionHeading(label: string, extra: m.Children = null): m.Vnode {
  return m("div", { class: "flex h-8 shrink-0 items-center gap-1 px-2 pt-3 pb-1 type-section text-faint" }, [
    m("span", { class: "min-w-0 flex-1 truncate" }, label),
    extra,
  ]);
}

function sourceRow(source: Source): m.Vnode {
  const busy = isBusy(source);
  const status = statusOf(source);
  const isCurrent = route.page === source.source_id;
  return m(
    "button.sd-source-row",
    {
      type: "button",
      "data-source": source.source_id,
      "aria-current": isCurrent ? "true" : undefined,
      "aria-busy": busy ? "true" : undefined,
      class: rowClass(isCurrent, busy),
      onclick: () => go(source.source_id),
    },
    [
      sourceMark(source, "size-4", busy ? "opacity-60" : ""),
      m("span", { class: "min-w-0 flex-1 truncate" }, source.name),
      !busy && status.tone === "danger"
        ? m("span", { class: "flex shrink-0 text-warning", "aria-label": "Its last sync didn't finish" }, m.trust(alertDotIcon(12)))
        : null,
      busy ? m("span.spinner.spinner--sm", { role: "status", "aria-label": "Syncing" }) : null,
    ],
  );
}

function Sidebar(): m.Component {
  return {
    view() {
      const all = sources();
      const isOverview =
        route.page === "overview" ||
        (route.page !== "add" && !route.page.startsWith("account:") && !all.some((s) => s.source_id === route.page));
      return m("nav.sd-sidebar", { class: "flex w-[220px] shrink-0 flex-col bg-surface" }, [
        m("div", { class: "flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2 pt-1 pb-3" }, [
          sectionHeading("Synced data"),
          m(
            "button",
            { type: "button", "aria-current": isOverview ? "true" : undefined, class: rowClass(isOverview, false), onclick: () => go("overview") },
            [m.trust(icon("layout-grid", { size: 16, className: "shrink-0" })), m("span", { class: "min-w-0 flex-1 truncate" }, "Overview")],
          ),
          sectionHeading("Connected Apps"),
          all.map(sourceRow),
          uncopiedAccounts().map((account) => {
            const page = `account:${account.key}`;
            const isCurrent = route.page === page;
            return m(
              "button.sd-account-row",
              {
                type: "button",
                "data-account": account.key,
                title: `${account.service}${account.account ? ` (${account.account})` : ""}: connected, nothing copied here yet`,
                "aria-current": isCurrent ? "true" : undefined,
                class: rowClass(isCurrent, true),
                onclick: () => go(page),
              },
              [markOf(account.scope, account.service, "size-4", "opacity-60"), m("span", { class: "min-w-0 flex-1 truncate" }, account.service)],
            );
          }),
          m(
            "button.sd-add-connection",
            {
              type: "button",
              "aria-current": route.page === "add" ? "page" : undefined,
              class: `flex h-7 w-full shrink-0 cursor-pointer items-center gap-2 rounded-md px-2 text-left text-(length:--font-size-row) ${
                route.page === "add" ? "bg-fill-active text-primary" : "text-faint hover:bg-fill-hover hover:text-primary"
              }`,
              onclick: () => go("add"),
            },
            [m.trust(icon("plus", { size: 16, className: "shrink-0" })), m("span", { class: "truncate" }, "Add connection")],
          ),
        ]),
        library?.total_bytes
          ? null
          : null,
      ]);
    },
  };
}

// ---- shared page parts, as Files' connected app pages draw them -------------------------------------------------

function outLink(href: string, label: string): m.Vnode {
  return m(
    "a",
    {
      href,
      target: "_blank",
      rel: "noopener noreferrer",
      class: "ml-2 mr-1 flex shrink-0 items-center gap-1 text-(length:--font-size-row) text-secondary hover:text-primary",
    },
    [label, m.trust(icon("arrow-up-right", { size: 13 }))],
  );
}

function syncButton(busy: boolean, onSync: () => void, label = "Sync"): m.Vnode {
  return m(Button, { sm: true, "aria-busy": busy ? "true" : undefined, disabled: busy, onclick: onSync }, [
    m.trust(icon("refresh", { size: 13, className: `shrink-0 ${busy ? "animate-spin" : ""}` })),
    m("span", busy ? "Syncing…" : label),
  ]);
}

function sectionTitle(label: string): m.Vnode {
  return m("h2", { class: "mt-6 mb-1 type-section text-faint" }, label);
}

/** A line of a page's facts: a name on the left, what it is on the right, ruled off as Files' lists are. */
function factRow(label: string, value: m.Children, note: m.Children = null): m.Vnode {
  return m("div.sd-fact", { class: "flex min-h-11 items-center gap-4 border-b border-default py-2" }, [
    m("div", { class: "w-36 shrink-0 type-body text-secondary" }, label),
    m("div", { class: "flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1 type-body text-primary" }, [
      value,
      note === null ? null : m("span", { class: "type-helper text-faint" }, note),
    ]),
  ]);
}

const SYNC_GRID = "grid-cols-[minmax(110px,1fr)_minmax(120px,1fr)_minmax(80px,0.7fr)_minmax(90px,1fr)_72px]";

function syncList(source: Source): m.Children {
  const syncs = source.recent_syncs ?? [];
  if (syncs.length === 0) return m("div", { class: "py-3 type-body text-faint" }, "No syncs yet.");
  return m("div.sd-syncs", { class: "-mx-2" }, [
    m(
      "div",
      { class: `mx-2 grid ${SYNC_GRID} h-7 items-center gap-4 border-b border-subtle px-3 type-helper text-secondary` },
      ["Result", "Started", "Took", "Started from", ""].map((label) => m("div", { class: "truncate" }, label)),
    ),
    syncs.map((sync) => {
      const kind = sync.closed_at === null ? "running" : sync.outcome === "done" ? "done" : sync.outcome === "failed" ? "failed" : "stopped";
      const result = { running: "Running", done: "Finished", failed: "Didn't finish", stopped: "Stopped" }[kind];
      const by = sync.opened_by ?? "";
      const from = by.startsWith("agent-") ? "A chat" : by.toLowerCase().startsWith("synced") ? "Here" : by === "ui" ? "Manually" : by || "";
      return m(
        "button.sd-sync-row",
        {
          type: "button",
          class: `mx-2 grid ${SYNC_GRID} h-8 w-[calc(100%-1rem)] cursor-pointer items-center gap-4 rounded-md px-3 text-left text-(length:--font-size-row) hover:bg-fill-hover`,
          onclick: () => void openLog(source, sync),
        },
        [
          m("div", { class: "flex min-w-0 items-center gap-1.5" }, [
            kind === "failed"
              ? m("span", { class: "flex shrink-0 text-warning" }, m.trust(alertDotIcon(12)))
              : kind === "running"
                ? m("span.spinner.spinner--sm")
                : m.trust(icon("check", { size: 13, className: "shrink-0 text-success" })),
            m("span", { class: "truncate text-primary" }, result),
          ]),
          m("div", { class: "truncate text-secondary" }, fullDate(sync.opened_at)),
          m("div", { class: "truncate text-secondary" }, sync.closed_at ? duration(sync.opened_at, sync.closed_at) : "—"),
          m("div", { class: "truncate text-secondary" }, from),
          m("div", { class: "text-right type-helper text-accent" }, "View log"),
        ],
      );
    }),
  ]);
}

// ---- a connection's page ----------------------------------------------------------------------------------------

// ---- the copied data itself (explorer.ts) ---------------------------------------------------------------------------

/** The kinds of data with a Data page: their records as a list, any one opened whole. */
const DATA_VIEWS: Record<string, true> = { email: true, calendar: true, strava: true, slack: true };

function tabsOf(source: Source): readonly { value: Route["tab"]; label: string }[] {
  const data = DATA_VIEWS[source.kind];
  const usedIn = { value: "used-by", label: "Used in" } as const;
  return data ? [{ value: "data", label: "Data" }, usedIn, ...TABS] : [...TABS, usedIn];
}

const TABS: readonly { value: Route["tab"]; label: string }[] = [{ value: "overview", label: "Settings" }];

function segments<V extends string>(label: string, options: readonly [V, string][], value: V, onSelect: (value: V) => void): m.Children {
  return m(SegmentedControl<V>, {
    label,
    segments: options.map(([optionValue, text]) => ({ value: optionValue, label: text })),
    value,
    onSelect,
  });
}

function checkList(items: readonly [string, number | null][], chosen: string[], onToggle: (name: string) => void): m.Vnode {
  return m(
    "div.sd-checks",
    { class: "-mx-2 grid w-[calc(100%+1rem)] grid-cols-[repeat(auto-fill,minmax(180px,1fr))] gap-x-4" },
    items.map(([name, count]) =>
      m("label", { class: "flex h-8 cursor-pointer items-center gap-2 rounded-md px-2 text-(length:--font-size-row) hover:bg-fill-hover" }, [
        m("input", {
          type: "checkbox",
          class: "size-3.5 shrink-0 accent-(--color-accent)",
          checked: chosen.includes(name),
          onchange: () => onToggle(name),
        }),
        m("span", { class: `min-w-0 flex-1 truncate ${chosen.includes(name) ? "text-primary" : "text-faint"}` }, name),
        count === null ? null : m("span", { class: "shrink-0 type-helper text-faint tabular-nums" }, count.toLocaleString()),
      ]),
    ),
  );
}

function toggle(list: string[], name: string): void {
  const at = list.indexOf(name);
  if (at >= 0) list.splice(at, 1);
  else list.push(name);
}

// ---- a connection's Overview, laid out as Imbue Studio's permission settings ----------------------------------
//
// One column, no rules: groups are told apart by their headings and the room around them. A setting is a name and
// what it means on the left with its control at the right edge; a list (labels, calendars, syncs) is one quiet line
// each, so a long list stays short. Every row starts on the header's left edge.

let disconnectError = "";
let isDisconnecting = false;

const ROW_TEXT = "text-(length:--font-size-row)";

function summaryStat(label: string, value: m.Children, note: m.Children = null): m.Vnode {
  return m("div", { class: "flex min-w-0 flex-col gap-0.5" }, [
    m("span", { class: "type-helper text-faint" }, label),
    m("span", { class: "flex h-7 items-center text-[17px] font-semibold text-primary tabular-nums" }, value),
    note === null ? null : m("span", { class: "type-helper text-faint" }, note),
  ]);
}

/** An on/off switch: a small pill whose knob slides right, and fills with the accent, when on. */
function toggleSwitch(label: string, isOn: boolean, onChange: (isOn: boolean) => void): m.Vnode {
  return m(
    "button.sd-switch",
    {
      type: "button",
      role: "switch",
      "aria-checked": isOn ? "true" : "false",
      "aria-label": label,
      class: `relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full transition-colors duration-(--dur-base) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent ${
        isOn ? "bg-accent" : "bg-fill-active"
      }`,
      onclick: () => onChange(!isOn),
    },
    m("span", {
      class: `size-4 rounded-full bg-white shadow-[0_1px_2px_rgba(0,0,0,0.2)] transition-transform duration-(--dur-base) ${isOn ? "translate-x-[18px]" : "translate-x-0.5"}`,
    }),
  );
}

/** A setting: its name, and what it means under it, on the left; its control or value at the right edge. */
function settingRow(title: m.Children, detail: m.Children, right: m.Children = null, attrs: Record<string, unknown> = {}): m.Vnode {
  return m("div.sd-row", { ...attrs, class: "flex min-h-14 items-center gap-x-8 py-2" }, [
    m("div", { class: "min-w-0 flex-1" }, [
      m("div", { class: `${ROW_TEXT} text-primary` }, title),
      detail === null ? null : m("div", { class: "mt-0.5 type-helper text-faint" }, detail),
    ]),
    right === null ? null : m("div", { class: "flex shrink-0 items-center gap-2" }, right),
  ]);
}

/** A quiet text action for a group's heading line, as Imbue Studio puts "Revoke all" there. */
function headingAction(label: string, onclick: () => void, isOut = false): m.Vnode {
  return m(
    "button.sd-heading-action",
    { type: "button", class: `flex cursor-pointer items-center gap-1 ${ROW_TEXT} text-secondary hover:text-primary`, onclick },
    [label, isOut ? m.trust(icon("arrow-up-right", { size: 12 })) : null],
  );
}

function group(title: string, action: m.Children, rows: m.Children): m.Vnode {
  return m("section.sd-group", { "data-group": title, class: "mt-9 first:mt-1" }, [
    m("div", { class: "flex h-6 items-center gap-3" }, [m("h2", { class: "min-w-0 flex-1 type-section text-faint" }, title), action]),
    m("div", { class: "mt-1" }, rows),
  ]);
}

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function dayOf(day: string | null): string {
  if (!day) return "";
  return new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

/** "Your copy covers Sep 17 – Dec 17, 2026", from the source's summary once it has been read. */
function coverage(source: Source): string | null {
  const profile = profileOf(source.kind);
  if (!profile || !profile.first || !profile.last) return null;
  return `Your copy covers ${dayOf(profile.first)} – ${dayOf(profile.last)}.`;
}

function copiesGroups(source: Source, info: SourceDetails): m.Children {
  const d = draftOf(source.source_id, info);
  const ask = headingAction("Ask in a chat", () => void startChat(changeSourcePrompt(source)));
  const keepSyncing = settingRow(
    "Keep syncing",
    "Paused keeps what's copied but fetches nothing new.",
    toggleSwitch("Keep syncing", d.syncing === "on", (isOn) => (d.syncing = isOn ? "on" : "paused")),
  );
  if (info.kind === "email") {
    return group("Sync settings", ask, [
      settingRow(
        "How far back",
        coverage(source) ?? "Going further back brings older mail in on the next sync.",
        segments("How far back", [["3m", "3 months"], ["1y", "1 year"], ["5y", "5 years"], ["all", "Everything"]], d.range, (v) => (d.range = v)),
      ),
      settingRow(
        "Big messages",
        "Attachments count toward a message's size.",
        segments("Big messages", [["none", "Copy all"], ["25", "Skip over 25 MB"], ["10", "Skip over 10 MB"]], d.big, (v) => (d.big = v)),
      ),
      keepSyncing,
    ]);
  }
  if (info.kind === "calendar") {
    const chosen = d.calendars ?? info.calendars;
    return [
      group("Sync settings", ask, [
        settingRow(
          "How far back",
          // The warning only once a change is picked, so the row stays one line of explanation like the others.
          d.range !== info.settings.range ? "Going back less takes older events out of your copy." : (coverage(source) ?? "How far back events are copied."),
          segments("How far back", [["1y", "1 year"], ["3y", "3 years"], ["all", "Everything"]], d.range, (v) => (d.range = v)),
        ),
        keepSyncing,
      ]),
      info.calendars.length === 0
        ? null
        : group(
            "Calendars",
            null,
            info.calendars.map((name) =>
              settingRow(
                name,
                chosen.includes(name) ? "Copied" : "Not copied",
                toggleSwitch(`Copy the calendar ${name}`, chosen.includes(name), () => {
                  const next = [...chosen];
                  toggle(next, name);
                  d.calendars = next.length === info.calendars.length ? null : next;
                }),
                { "data-calendar": name },
              ),
            ),
          ),
    ];
  }
  return group("Sync settings", ask, [
    settingRow("How far back", "Every activity is copied.", m("span", { class: `${ROW_TEXT} text-secondary` }, "Everything")),
    keepSyncing,
  ]);
}

function syncingGroup(source: Source): m.Vnode {
  const syncs = source.recent_syncs ?? [];
  const viewLog = (sync: Sync): m.Vnode =>
    m("button", { type: "button", class: `cursor-pointer ${ROW_TEXT} text-secondary hover:text-primary`, onclick: () => void openLog(source, sync) }, "View log");
  return group("Recent syncs", null, [
    syncs.length === 0
      ? settingRow("No syncs yet", "Syncs show here once they run.")
      : syncs.map((sync) => {
          const kind = sync.closed_at === null ? "running" : sync.outcome === "done" ? "done" : sync.outcome === "failed" ? "failed" : "stopped";
          const result = { running: "Running now", done: "Finished", failed: "Didn't finish", stopped: "Stopped" }[kind];
          const took = sync.closed_at ? ` · took ${duration(sync.opened_at, sync.closed_at)}` : "";
          return settingRow(
            fullDate(sync.opened_at),
            m("span", { class: kind === "failed" ? "text-warning" : "" }, `${result}${took}`),
            viewLog(sync),
            { "data-sync": sync.request_id },
          );
        }),
  ]);
}

/** What reading and changing mean for each kind of account, under each Access row. */
const ACCESS_WORDS: Record<string, { read: string; change: string }> = {
  email: { read: "See your mail and its labels.", change: "Send, delete, label or move mail." },
  calendar: { read: "See your calendars and their events.", change: "Add, change or delete events." },
  slack: { read: "See your channels and messages.", change: "Post, edit or delete messages." },
  strava: { read: "See your activities and their details.", change: "Edit or delete activities." },
};

function accessGroup(source: Source, info: SourceDetails): m.Vnode {
  const access = info.access;
  const noun = NOUNS[info.kind]?.account ?? "data";
  const status = (allowed: boolean, isWarning = false): m.Vnode =>
    m("span", { class: `${ROW_TEXT} ${allowed ? (isWarning ? "text-warning" : "text-success") : "text-faint"}` }, allowed ? "Allowed" : "Not allowed");
  return group(
    "Access",
    m("span", { class: "type-helper text-faint" }, "Change it in Imbue Studio's settings"),
    access === null
      ? settingRow("Couldn't read the permission", "Imbue Studio didn't answer just now. Try again in a minute.")
      : [
          settingRow("Account", "The account this connection copies from.", m("span", { class: `${ROW_TEXT} text-secondary` }, access.account ?? `Your ${source.name} account`)),
          settingRow(`Read your ${noun}`, ACCESS_WORDS[info.kind]?.read ?? "See what this connection copies.", status(access.can_read)),
          settingRow(
            `Change your ${noun}`,
            access.can_change
              ? "Synced data only reads, but this connection isn't limited to reading."
              : (ACCESS_WORDS[info.kind]?.change ?? "Change anything in your account."),
            status(access.can_change, true),
          ),
          access.through_computer
            ? settingRow(
                "Goes through your computer",
                `${source.name} blocks servers, so Imbue Studio must be open on your computer to sync.`,
                m("span", { class: `${ROW_TEXT} text-secondary` }, "On"),
              )
            : null,
        ],
  );
}

async function disconnectSource(source: Source): Promise<void> {
  isDisconnecting = true;
  disconnectError = "";
  m.redraw();
  try {
    const response = await fetch(`/api/sources/${encodeURIComponent(source.source_id)}/disconnect`, { method: "POST" });
    if (!response.ok) throw await failureOf(response, `Couldn't disconnect ${source.name}`);
    removing = false;
    details.delete(source.source_id);
    await refresh();
    go("overview");
  } catch (error) {
    disconnectError = error instanceof Error ? error.message : String(error);
  } finally {
    isDisconnecting = false;
    m.redraw();
  }
}

function disconnectGroup(source: Source): m.Vnode {
  const what = `Stops copying ${source.name} into this workspace and takes its copy out of Synced data, set aside rather than erased. Nothing in your ${source.name} account is touched. To take away its access too, disconnect it in Imbue Studio.`;
  return group("Disconnect", null, [
    m("p", { class: "max-w-[600px] type-body text-secondary" }, what),
    m(
      "div",
      { class: "mt-3 flex items-center gap-3" },
      removing
        ? [
            m(Button, { sm: true, variant: "destructive", disabled: isDisconnecting, onclick: () => void disconnectSource(source) }, isDisconnecting ? "Disconnecting…" : `Disconnect ${source.name}`),
            m(Button, { sm: true, variant: "ghost", disabled: isDisconnecting, onclick: () => (removing = false) }, "Keep it"),
            m("span", { class: "type-helper text-faint" }, "Are you sure?"),
          ]
        : m(Button, { sm: true, variant: "destructive", onclick: () => (removing = true) }, "Disconnect"),
    ),
    disconnectError ? m("p", { class: "mt-2 type-helper text-danger" }, disconnectError) : null,
  ]);
}

// ---- a connection's Used by page: the workspace's apps that read its data (used_by.py) ----------------------------

interface AppUsingData {
  name: string;
  display_name: string;
  description: string | null;
  icon: string | null;
  label: string | null;
  reads: string;
}

const usedBy = new Map<string, AppUsingData[]>();
const usedByErrors = new Map<string, string>();

async function loadUsedBy(sourceId: string): Promise<void> {
  try {
    const response = await fetch(`/api/sources/${encodeURIComponent(sourceId)}/used-by`, { cache: "no-store" });
    if (!response.ok) throw await failureOf(response, "Couldn't read which apps use this data");
    usedBy.set(sourceId, ((await response.json()) as { apps: AppUsingData[] }).apps);
    usedByErrors.delete(sourceId);
  } catch (error) {
    usedByErrors.set(sourceId, error instanceof Error ? error.message : String(error));
  }
  m.redraw();
}

/** Where another app of the workspace is served: this page's own address with that app's name in front. */
function appAddress(label: string): string | null {
  const host = window.location.host;
  if (!host.includes(".")) return null;
  return `${window.location.protocol}//${host.replace(/^[^.]+/, label)}/`;
}

function usedByTab(source: Source): m.Children {
  const apps = usedBy.get(source.source_id);
  if (apps === undefined) {
    if (!usedByErrors.has(source.source_id)) void loadUsedBy(source.source_id);
    return usedByErrors.has(source.source_id)
      ? m("p", { class: "type-body text-secondary" }, usedByErrors.get(source.source_id))
      : m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
  }
  const build = (): void =>
    void startChat(
      `Build me an app in this workspace that uses my ${source.name} data from Synced data (source id "${source.source_id}"). Ask me what I'd like it to do.`,
    );
  if (apps.length === 0) {
    return group("Used in", null, [
      settingRow(
        `No app uses your ${source.name} data yet`,
        "Apps you build in this workspace that read it show up here.",
        m(Button, { sm: true, onclick: build }, [m.trust(icon("bot", { size: 14, className: "shrink-0" })), m("span", "Build one in chat")]),
      ),
    ]);
  }
  return group(
    "Used in",
    headingAction("Build another in chat", build),
    apps.map((app) => {
      const address = app.label ? appAddress(app.label) : null;
      return m("div.sd-row.sd-app-row", { "data-app": app.name, class: "flex min-h-16 items-center gap-4 py-2.5" }, [
        app.icon
          ? m("img", { src: app.icon, alt: "", class: "size-9 shrink-0 rounded-lg object-contain" })
          : m("span", { class: "flex size-9 shrink-0 items-center justify-center rounded-lg bg-fill-active text-secondary" }, app.display_name[0]),
        m("div", { class: "min-w-0 flex-1" }, [
          m("div", { class: `${ROW_TEXT} text-primary` }, app.display_name),
          m("div", { class: "mt-0.5 type-helper text-faint" }, [app.reads, app.description ? ` · ${app.description}` : ""]),
        ]),
        address
          ? m("a.sd-open-app", { href: address, target: "_blank", rel: "noopener", class: `shrink-0 ${buttonClass("secondary", { sm: true })}` }, "Open")
          : null,
      ]);
    }),
  );
}

function overviewTab(source: Source): m.Children {
  const info = details.get(source.source_id);
  if (info === undefined) {
    if (!detailErrors.has(source.source_id)) void loadDetails(source.source_id);
    return detailErrors.has(source.source_id)
      ? m("p", { class: "type-body text-secondary" }, detailErrors.get(source.source_id))
      : m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
  }
  return [copiesGroups(source, info), syncingGroup(source), accessGroup(source, info), disconnectGroup(source), saveBar(source, info)];
}

function draftOf(id: string, info: SourceDetails): Draft {
  if (draft === null || draft.id !== id) draft = { id, value: structuredClone(info.settings) };
  return draft.value;
}

function changeSourcePrompt(source: Source): string {
  return `I'd like to change how my ${source.name} source in Synced data syncs (source id "${source.source_id}"). Show me what it copies now, and ask me what to change.`;
}

let isSaving = false;
let saveError = "";

async function saveSettings(source: Source, info: SourceDetails, d: Draft): Promise<void> {
  const saved = info.settings;
  const body: Record<string, unknown> = {};
  if (d.range !== saved.range) body.range = d.range;
  if (d.big !== saved.big) body.big = d.big;
  if (d.syncing !== saved.syncing) body.syncing = d.syncing;
  if (JSON.stringify(d.calendars) !== JSON.stringify(saved.calendars)) {
    if (d.calendars === null) body.every_calendar = true;
    else body.calendars = d.calendars;
  }
  isSaving = true;
  saveError = "";
  m.redraw();
  try {
    const response = await fetch(`/api/sources/${encodeURIComponent(source.source_id)}/settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw await failureOf(response, "Couldn't save the change");
    details.set(source.source_id, { ...info, settings: (await response.json()) as SourceSettings });
    draft = null;
    savedNote = "Saved. It applies from the next sync.";
    setTimeout(() => {
      savedNote = "";
      m.redraw();
    }, 3000);
    void refresh();
  } catch (error) {
    saveError = error instanceof Error ? error.message : String(error);
  } finally {
    isSaving = false;
    m.redraw();
  }
}

/** Saving what it copies: a bar along the bottom of the page, only while a change is waiting to be saved. */
function saveBar(source: Source, info: SourceDetails): m.Children {
  const d = draftOf(source.source_id, info);
  const dirty = JSON.stringify(d) !== JSON.stringify(info.settings);
  if (!dirty && !savedNote && !saveError) return null;
  return m("div.sd-save", { class: "sticky bottom-0 mt-6 flex items-center gap-2 bg-surface py-3 shadow-[0_-12px_12px_-12px_rgba(0,0,0,0.12)]" }, [
    m("span", { class: `mr-auto type-helper ${saveError ? "text-danger" : "text-faint"}` }, saveError || savedNote || "Unsaved changes. They apply from the next sync."),
    dirty ? m(Button, { sm: true, disabled: isSaving, onclick: () => { draft = null; saveError = ""; } }, "Discard") : null,
    dirty
      ? m(Button, { sm: true, variant: "primary", disabled: isSaving, onclick: () => void saveSettings(source, info, d) }, isSaving ? "Saving…" : "Save changes")
      : null,
  ]);
}

/** The Sync button, carrying where syncing stands: a dot on its corner in the state's colour (green when up to date,
 *  amber or red when the last sync stopped or failed), the icon turning while a sync runs, and the words in its
 *  tooltip. */
function syncButtonWithState(source: Source): m.Vnode {
  const status = statusOf(source);
  const busy = isBusy(source);
  const dot = { success: "bg-success", danger: "bg-danger", warning: "bg-warning", neutral: "bg-faint", accent: "bg-accent" }[status.tone];
  const tip = busy
    ? "Syncing now…"
    : status.tone === "success"
      ? `Up to date · synced ${ago(source.last_synced_at)}`
      : `${status.label}${status.detail ? ` · ${status.detail}` : ""}`;
  return m(
    Button,
    {
      sm: true,
      extra: "sd-sync-button relative",
      "aria-busy": busy ? "true" : undefined,
      "aria-label": `Sync ${source.name}. ${tip}`,
      disabled: busy,
      onclick: () => void startSync(source.source_id),
      ...hoverTooltipAttrs(tip, "below"),
    },
    [
      m.trust(icon("refresh", { size: 13, className: `shrink-0 ${busy ? "animate-spin" : ""}` })),
      m("span", busy ? "Syncing…" : "Sync"),
      busy ? null : m("span.sd-sync-dot", { "data-tone": status.tone, class: `absolute -top-1 -right-1 size-2.5 rounded-full ring-2 ring-surface ${dot}` }),
    ],
  );
}

function ConnectionPage(): m.Component<{ source: Source }> {
  return {
    view({ attrs: { source } }) {
      const tab = route.tab;
      const recordOpen = tab === "data" && isRecordOpen(source.kind);
      return m("div.sd-connection", { "data-source": source.source_id, class: "flex h-full min-h-0 flex-col" }, [
        // A record open on the Data tab fills the whole page: no header over it, its own way back at its top.
        recordOpen
          ? null
          : m("div.sd-header", { class: "flex shrink-0 flex-col gap-3 px-5 pt-3.5 pb-3" }, [
              m("div", { class: "flex h-7 min-w-0 items-baseline gap-2.5" }, [
                m("span", { class: "flex self-center" }, sourceMark(source, "size-6")),
                m("h1", { class: "min-w-0 truncate type-heading text-primary" }, source.name),
                m("span", { class: "flex-1" }),
                m("div.sd-sync", { class: "flex shrink-0 items-center" }, syncButtonWithState(source)),
              ]),
              m("div.sd-tabs", { class: "-ml-[3px] flex" }, [
                m(SegmentedControl<Route["tab"]>, {
                  label: "Page",
                  segments: tabsOf(source).map((each) => ({ value: each.value, label: each.label, attrs: { "data-tab": each.value } })),
                  value: tab,
                  onSelect: (value: Route["tab"]) => go(source.source_id, value),
                }),
              ]),
            ]),
        tab === "data" && DATA_VIEWS[source.kind]
          ? m("div.sd-data", { "data-kind": source.kind, class: "sd-page-in min-h-0 flex-1" }, m(DataExplorer, { source: source.kind, bytes: formatBytes(source.bytes_on_disk), key: source.kind }))
          : tab === "used-by"
            ? m("div.sd-body.sd-used-by", { class: "sd-page-in min-h-0 flex-1 overflow-y-auto px-5 pt-5 pb-10" }, m("div", { class: "max-w-[720px]" }, usedByTab(source)))
            : m("div.sd-body", { class: "sd-page-in min-h-0 flex-1 overflow-y-auto px-5 pt-5 pb-10" }, [
                m("div", { class: "max-w-[720px]" }, overviewTab(source)),
              ]),
      ]);
    },
  };
}

// ---- the overview: every connection in one list -----------------------------------------------------------------

const OVERVIEW_GRID = "grid-cols-[minmax(0,1.6fr)_minmax(100px,0.8fr)_minmax(80px,0.6fr)_minmax(110px,0.8fr)_32px]";
const SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"];

function OverviewPage(): m.Component {
  return {
    view() {
      const all = sources();
      const anyBusy = all.some(isBusy);
      const total = library?.total_bytes ?? 0;
      const parts = all
        .map((source, index) => ({ label: source.name, bytes: source.bytes_on_disk ?? 0, color: SERIES[index % SERIES.length] }))
        .filter((part) => part.bytes > 0);
      if (library?.other_bytes) parts.push({ label: "Other", bytes: library.other_bytes, color: "var(--color-border-default, #ccc)" });
      return m("div.sd-overview", { class: "flex h-full min-h-0 flex-col" }, [
        m("div.sd-header", { class: "flex shrink-0 flex-col gap-3 px-5 pt-3.5 pb-3" }, [
          m("div", { class: "flex h-7 items-baseline gap-2.5" }, [
            m("h1", { class: "shrink-0 type-heading text-primary" }, "Synced data"),
            m("span", { class: "flex-1" }),
            all.length ? syncButton(anyBusy, () => void startSync(null), "Sync all") : null,
          ]),
          total
            ? m("div", { class: "flex flex-col gap-1.5" }, [
                m(
                  "div.sd-space-bar",
                  { class: "flex h-1.5 gap-px overflow-hidden rounded-full bg-fill-active", role: "img", "aria-label": parts.map((p) => `${p.label} ${formatBytes(p.bytes)}`).join(", ") },
                  parts.map((part) => m("span", { title: `${part.label}: ${formatBytes(part.bytes)}`, style: `flex:${part.bytes} 0 0;background:${part.color}` })),
                ),
                m("div", { class: "flex flex-wrap items-center gap-x-4 gap-y-1 type-helper text-faint" }, [
                  m("span", { class: "text-secondary" }, `${formatBytes(total)} kept here`),
                  parts.map((part) => m("span", { class: "flex items-center gap-1.5" }, [m("span", { class: "size-2 rounded-full", style: `background:${part.color}` }), `${part.label} ${formatBytes(part.bytes)}`])),
                ]),
              ])
            : null,
        ]),
        m("div", { class: "min-h-0 flex-1 overflow-y-auto border-t border-default pt-1" }, [
          m(
            "div",
            { class: `sticky top-0 z-(--z-content) mx-2 grid ${OVERVIEW_GRID} h-7 items-center gap-4 border-b border-subtle bg-surface px-3 type-helper text-secondary` },
            [m("div", "Name"), m("div", "Last synced"), m("div", "Size"), m("div", "Status"), m("div")],
          ),
          all.length === 0
            ? m("div", { class: "px-5 py-3 type-body text-faint" }, "Nothing connected yet. Use Add connection to copy an account here.")
            : all.map((source) => {
                const status = statusOf(source);
                const busy = isBusy(source);
                return m(
                  "div.sd-overview-row",
                  {
                    role: "button",
                    tabindex: 0,
                    "data-source": source.source_id,
                    class: `mx-2 grid ${OVERVIEW_GRID} h-9 w-[calc(100%-1rem)] cursor-pointer items-center gap-4 rounded-md px-3 text-left text-(length:--font-size-row) hover:bg-fill-hover`,
                    onclick: () => go(source.source_id),
                    onkeydown: (event: KeyboardEvent) => {
                      if (event.key === "Enter") go(source.source_id);
                    },
                  },
                  [
                    m("div", { class: "flex min-w-0 items-center gap-2" }, [sourceMark(source, "size-4", busy ? "opacity-60" : ""), m("span", { class: `truncate ${busy ? "text-faint" : "text-primary"}` }, source.name)]),
                    m("div", { class: "truncate text-secondary" }, busy ? "Now" : ago(source.last_synced_at) || "Never"),
                    m("div", { class: "text-secondary tabular-nums" }, formatBytes(source.bytes_on_disk) ?? "—"),
                    m("div", { class: "flex" }, badge(status.tone, status.label)),
                    m(
                      "button",
                      {
                        type: "button",
                        title: `Sync ${source.name}`,
                        "aria-label": `Sync ${source.name}`,
                        disabled: busy,
                        class: `flex size-6 items-center justify-center rounded ${busy ? "text-secondary" : "cursor-pointer text-faint hover:bg-fill-active hover:text-secondary"}`,
                        onclick: (event: MouseEvent) => {
                          event.stopPropagation();
                          void startSync(source.source_id);
                        },
                      },
                      m.trust(icon("refresh", { size: 13, className: busy ? "animate-spin" : "" })),
                    ),
                  ],
                );
              }),
        ]),
      ]);
    },
  };
}

// ---- Add connection: ported from Files (system/apps/files/frontend/src/views/AddConnectionPage.ts) ---------------

const ADD_CONNECTION_INTRO =
  "Bring another app's data into this workspace. Imbue Studio asks you to approve each connection and sign in, and you can change its permissions at any time.";

function offerRow(offer: ServiceOffer, isConnected: boolean): m.Vnode {
  const state = connect.stateOf(offer.service);
  const label = isConnected ? "Add account" : "Connect";
  let action: m.Children = m(Button, { sm: true, "data-action": "connect", onclick: () => void connectService(offer) }, label);
  let note: string | null = null;
  const kind = copyableKindOf(offer.service);
  const job = kind === null ? undefined : copyingJobs.get(kind);
  if (job !== undefined && job.stage !== "done") {
    action = isCopyingBusy(job)
      ? m("span.spinner.spinner--sm", { role: "status", "aria-label": "Setting up" })
      : m(Button, { sm: true, "data-action": "copy-again", onclick: () => void startCopying(offer.service) }, "Try again");
    note = copyingWords(job);
  } else if (state.kind === "asking") {
    action = m(Button, { sm: true, disabled: true }, "Asking…");
  } else if (state.kind === "waiting") {
    // Studio's card says what to do; the row only offers it again, should the card have been closed.
    action = m(Button, { sm: true, onclick: () => reviewRequest(state.requestId) }, "Open sign-in");
  } else if (state.kind === "denied") {
    note = "Not connected: the request wasn't approved.";
  } else if (state.kind === "failed") {
    note = state.message;
  }
  return m(
    "div.sd-service-row",
    { key: offer.service, "data-service": offer.service, class: "flex min-h-14 items-center gap-3 border-b border-default py-2" },
    [
      markOf(offer.service, offer.name, "size-5"),
      m("div", { class: "min-w-0 flex-1" }, [
        m("div", { class: "truncate type-body text-primary" }, offer.name),
        note === null ? null : m("div.sd-service-note", { class: "type-helper text-faint" }, note),
      ]),
      action,
    ],
  );
}

function addSectionHeading(label: string): m.Vnode {
  return m("h2", { class: "mt-6 mb-1 type-section text-faint" }, label);
}

/** The small search box over the services to connect: it keeps the ones whose name has every word typed. */
function serviceSearchBox(): m.Vnode {
  return m(
    "label.sd-service-search",
    { class: "mt-3 mb-2 flex h-8 items-center gap-2 rounded-md border border-default bg-surface px-2.5 text-faint focus-within:border-accent" },
    [
      m.trust(icon("search", { size: 14, className: "shrink-0" })),
      m("input", {
        type: "search",
        placeholder: "Search services",
        "aria-label": "Search the services to connect",
        value: connect.query,
        class: "min-w-0 flex-1 bg-transparent text-(length:--font-size-row) text-primary outline-none placeholder:text-faint",
        oninput: (event: InputEvent) => (connect.query = (event.target as HTMLInputElement).value),
      }),
    ],
  );
}

let askNote = "";

/** Start a chat in which an agent connects a service the list doesn't have: the one searched for, or one it asks about. */
function askInChat(query: string): void {
  const service = query.trim();
  const message = service
    ? `I'd like to connect ${service} to this workspace so Synced data can copy it. It isn't in the Add connection list. Work out how to connect it, ask me for anything you need, and set up the copy.`
    : "I'd like to connect a service that isn't in Synced data's Add connection list. Ask me which one, then work out how to connect it and set up the copy.";
  askNote = startChat(message) ? "" : "Open Synced data in the workspace to start a chat from here.";
}

function AddConnectionPage(): m.Component {
  return {
    oninit() {
      void connect.load();
    },
    view() {
      const services = connect.services;
      let body: m.Children;
      if (services === null) {
        body =
          connect.error === null
            ? m("div", { class: "flex justify-center pt-12" }, m("div.spinner"))
            : m("div.sd-connect-error", { class: "pt-6 type-body text-secondary" }, [
                connect.error,
                m(Button, { sm: true, extra: "ml-3", onclick: () => void connect.load() }, "Try again"),
              ]);
      } else {
        const connectedScopes = new Set((accounts ?? []).map((account) => account.scope));
        const isConnected = (offer: ServiceOffer): boolean => offer.scopes.some((scope) => connectedScopes.has(scope));
        const connected = services.filter(isConnected);
        const query = connect.query.trim();
        const others = services.filter((offer) => !isConnected(offer) && matchesQuery(query, offer.name, offer.service));
        body = [
          connected.length === 0
            ? null
            : m("section.sd-add-account", [addSectionHeading("Add another account"), connected.map((offer) => offerRow(offer, true))]),
          // As much room above it as Add another account has below the intro, so the two lists read apart.
          m("section.sd-connect-new", { class: connected.length === 0 ? "" : "pt-4" }, [
            addSectionHeading("Connect a new service"),
            serviceSearchBox(),
            others.length === 0
              ? m("div.sd-service-none", { class: "py-3 type-body text-faint" }, `No listed service matches “${query}”. Use Ask in chat, at the top, to connect it anyway.`)
              : others.map((offer) => offerRow(offer, false)),
          ]),
        ];
      }
      return m("div.sd-add", { class: "sd-page-in h-full overflow-y-auto px-5 pt-3.5 pb-12" }, [
        m("div.sd-add-head", { class: "flex h-7 items-baseline gap-2.5" }, [
          m("h1", { class: "type-heading text-primary" }, "Add connection"),
          m("span", { class: "flex-1" }),
          m(
            Button,
            {
              sm: true,
              extra: "sd-ask-chat",
              ...hoverTooltipAttrs(connect.query.trim() ? `Ask an agent to connect ${connect.query.trim()}` : "Ask an agent to connect a service that isn't listed", "below"),
              onclick: () => askInChat(connect.query),
            },
            [m.trust(icon("bot", { size: 14, className: "shrink-0" })), m("span", "Ask in chat")],
          ),
        ]),
        askNote ? m("p", { class: "mt-1 type-helper text-faint" }, askNote) : null,
        m("div", { class: "max-w-[720px]" }, [
          m("p", { class: "mt-3 mb-2 type-body text-secondary" }, ADD_CONNECTION_INTRO),
          body,
        ]),
      ]);
    },
  };
}

// ---- a connected account nothing is copied from yet --------------------------------------------------------------

/** Starts a chat with `text` through the workspace, which owns chats. */
function startChat(text: string): boolean {
  const shell = (window as unknown as { shellConnection?: { hasShell(): boolean; startWithText(text: string): void } }).shellConnection;
  if (!shell?.hasShell()) return false;
  shell.startWithText(text);
  return true;
}

let chatNote = "";

/** Copy an account Synced data copies on its own: one button, and where setting it up stands. */
function copyHere(account: ConnectedAccount): m.Vnode {
  const kind = copyableKindOf(account.scope) ?? "";
  const job = copyingJobs.get(kind);
  const busy = isCopyingBusy(job);
  return m("div.sd-copy-here", { class: "mt-4 flex flex-wrap items-center gap-3" }, [
    m(
      Button,
      { sm: true, variant: "primary", disabled: busy, "data-action": "start-copying", onclick: () => void startCopying(account.scope) },
      [busy ? m("span.spinner.spinner--sm") : null, m("span", busy ? "Setting up…" : `Copy ${account.service} here`)],
    ),
    m(
      "span.sd-copy-note",
      { class: `type-helper ${job?.stage === "failed" ? "text-warning" : "text-faint"}` },
      job === undefined ? "Sets up the copy and starts its first sync." : copyingWords(job),
    ),
  ]);
}

/** Copy an account Synced data can't copy on its own yet: a chat sets it up. */
function copyInChat(account: ConnectedAccount): m.Vnode {
  return m("div", { class: "mt-4 flex flex-wrap items-center gap-3" }, [
    m(
      Button,
      {
        sm: true,
        variant: "primary",
        onclick: () => {
          const text = `I'd like Synced data to start copying my ${account.service}${account.account ? ` (${account.account})` : ""}. It's already connected. Set up the copy and start the first sync.`;
          chatNote = startChat(text) ? "" : "Open Synced data in the workspace to start a chat from here.";
        },
      },
      `Copy ${account.service} here`,
    ),
    m("span", { class: "type-helper text-faint" }, chatNote || "Opens a chat that sets up the copy and starts its first sync."),
  ]);
}

function AccountPage(): m.Component<{ account: ConnectedAccount }> {
  return {
    view({ attrs: { account } }) {
      return m("div.sd-account", { "data-account": account.key, class: "flex h-full min-h-0 flex-col" }, [
        m("div.sd-header", { class: "flex shrink-0 flex-col gap-3 px-5 pt-3.5 pb-3" }, [
          m("div", { class: "flex h-7 items-baseline gap-2.5" }, [
            m("span", { class: "flex self-center" }, markOf(account.scope, account.service, "size-6")),
            m("h1", { class: "shrink-0 pt-[3.5px] type-heading text-primary" }, account.service),
            m("span", { class: "min-w-0 truncate type-body text-faint" }, account.account ?? ""),
            m("span", { class: "flex-1" }),
          ]),
        ]),
        m("div.sd-body", { class: "min-h-0 flex-1 overflow-y-auto px-5 pt-1 pb-6" }, [
          m("div", { class: "max-w-[820px]" }, [
            m("div", { class: "border-t border-default" }, [
              factRow("Status", badge("neutral", "Connected"), "nothing copied here yet"),
              factRow("Allowed", account.access, account.permissions.join(", ")),
            ]),
            copyableKindOf(account.scope) === null ? copyInChat(account) : copyHere(account),
          ]),
        ]),
      ]);
    },
  };
}

// ---- one sync's log, in the shared dialog -----------------------------------------------------------------------

async function openLog(source: Source, sync: Sync): Promise<void> {
  shownLog = { source, sync, log: null, failed: false };
  m.redraw();
  try {
    const response = await fetch(`/api/syncs/${encodeURIComponent(sync.request_id)}/log?levels=error,warn,info`);
    if (!response.ok) throw new Error(String(response.status));
    if (shownLog?.sync === sync) shownLog.log = (await response.json()) as SyncLog;
  } catch {
    if (shownLog?.sync === sync) shownLog.failed = true;
  }
  m.redraw();
}

function logDialog(): m.Children {
  if (shownLog === null) return null;
  const { source, sync, log, failed } = shownLog;
  const close = (): void => {
    shownLog = null;
  };
  const result = sync.closed_at === null ? "Running" : sync.outcome === "done" ? "Finished" : sync.outcome === "failed" ? "Didn't finish" : "Stopped";
  let body: m.Children;
  if (failed) body = m("p", { class: "type-body text-secondary" }, "Couldn't read this sync's log just now.");
  else if (log === null) body = m("div", { class: "flex justify-center py-8" }, m("div.spinner"));
  else if (!log.is_log_kept) body = m("p", { class: "type-body text-secondary" }, "No log was kept for this sync.");
  else if (log.lines.length === 0) body = m("p", { class: "type-body text-secondary" }, "This sync wrote nothing worth showing.");
  else
    body = m(
      "div",
      { class: "max-h-[420px] overflow-auto rounded-md border border-default bg-surface-secondary p-3 font-mono text-[12px] leading-relaxed" },
      log.lines.map((line) =>
        m("div", { class: "flex gap-3" }, [
          m("span", { class: "shrink-0 text-faint" }, parseTime(line.at)?.toLocaleTimeString() ?? ""),
          m("span", { class: `w-10 shrink-0 ${line.level === "error" ? "text-danger" : line.level === "warn" ? "text-warning" : "text-faint"}` }, line.level),
          m("span", { class: "min-w-0 break-words whitespace-pre-wrap text-secondary" }, line.message),
        ]),
      ),
    );
  return m(Modal, {
    onDismiss: close,
    onEscape: close,
    width: 720,
    title: `${source.name} sync · ${result}`,
    actions: [m(Button, { sm: true, onclick: close }, "Close")],
  }, [
    m("p", { class: "mb-3 type-helper text-faint" }, `Started ${fullDate(sync.opened_at)}${sync.closed_at ? ` · took ${duration(sync.opened_at, sync.closed_at)}` : ""}`),
    body,
  ]);
}

// ---- the page ---------------------------------------------------------------------------------------------------

function SyncedData(): m.Component {
  return {
    view() {
      const source = sources().find((each) => each.source_id === route.page);
      let page: m.Children;
      if (library === null) page = loadError ? m("div", { class: "p-6 type-body text-secondary" }, "Couldn't read your synced data just now.") : m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
      else if (route.page === "add") page = m(AddConnectionPage);
      else if (route.page.startsWith("account:")) {
        const account = (accounts ?? []).find((each) => `account:${each.key}` === route.page);
        page = account ? m(AccountPage, { account, key: account.key }) : m(OverviewPage);
      }
      else if (source) page = m(ConnectionPage, { source, key: source.source_id });
      else page = m(OverviewPage);
      return m("div.sd-app", { class: "flex h-screen min-h-0 bg-surface text-primary" }, [
        m(Sidebar),
        m("main.sd-main", { class: "relative flex min-w-0 flex-1 flex-col overflow-hidden border-l border-default" }, [
          // Its own box: a connection's page is keyed, and keyed and unkeyed siblings can't share a parent.
          m("div.sd-page", { class: "flex min-h-0 flex-1 flex-col" }, page),
        ]),
        logDialog(),
      ]);
    },
  };
}

const root = document.getElementById("app");
if (root !== null) {
  m.mount(root, SyncedData);
  void refresh();
  void loadAccounts();
  if (route.page === "add") void connect.load();
  setInterval(() => {
    if (!document.hidden) void loadAccounts();
  }, 30000);
  setInterval(() => {
    if (!document.hidden) void refresh();
  }, 5000);
}

export type { IconName };
