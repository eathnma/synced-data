/**
 * The Strava view's model: the activities Synced data keeps of Strava that the search box and the filters leave,
 * latest first, a page at a time (`/__files/api/apps/strava/activities`) with the totals of all of them, the sports and
 * years to filter by, and the activity open beside them.
 */

import m from "mithril";

import { failureOf } from "./connections";

export const STRAVA_API = "/api/apps/strava";

export interface StravaActivity {
  id: string;
  name: string;
  sport: string;
  /** When it started, on the clock where it happened: `YYYY-MM-DDTHH:MM:SS`. */
  started: string;
  distance_m: number | null;
  moving_s: number | null;
  elapsed_s: number | null;
  elevation_m: number | null;
  url: string;
}

export interface StravaTotals {
  count: number;
  distance_m: number;
  moving_s: number;
  elevation_m: number;
}

export interface StravaActivityDetail {
  activity: StravaActivity;
  description: string | null;
  is_private: boolean;
  is_indoor: boolean;
  is_commute: boolean;
  raw: string;
}

const SEARCH_PAUSE_MS = 250;
const DAY_MS = 24 * 60 * 60 * 1000;

/** A time on the viewer's clock, as the server compares an activity's own clock: `YYYY-MM-DDTHH:MM:SS`. */
function localMoment(date: Date): string {
  const pad = (value: number): string => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  );
}

/** The time `when` names (`30d`, `90d`, `365d`, or a year), as the server's `from` and `until`. */
export function boundsOf(when: string, now: Date = new Date()): { from: string | null; until: string | null } {
  const days: Record<string, number> = { "30d": 30, "90d": 90, "365d": 365 };
  if (when in days) return { from: localMoment(new Date(now.getTime() - days[when] * DAY_MS)), until: null };
  if (/^\d{4}$/.test(when)) return { from: `${when}-01-01T00:00:00`, until: `${Number(when) + 1}-01-01T00:00:00` };
  return { from: null, until: null };
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export class StravaView {
  text = "";
  sport = "";
  when = "";
  activities: StravaActivity[] = [];
  totals: StravaTotals | null = null;
  nextOffset: number | null = null;
  isLoading = false;
  error: string | null = null;
  sports: { sport: string; count: number }[] | null = null;
  years: number[] = [];
  selected: string | null = null;
  detail: StravaActivityDetail | null = null;
  detailError: string | null = null;
  isRawShown = false;
  private generation = 0;
  private searchTimer: number | null = null;

  open(): void {
    if (this.totals === null && !this.isLoading && this.error === null) void this.reload();
    if (this.sports === null) void this.loadSummary();
  }

  setText(text: string): void {
    this.text = text;
    if (this.searchTimer !== null) window.clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => {
      this.searchTimer = null;
      void this.reload();
    }, SEARCH_PAUSE_MS);
  }

  setFilter(filter: "sport" | "when", value: string): void {
    this[filter] = value;
    void this.reload();
  }

  get isFiltered(): boolean {
    return this.text.trim() !== "" || this.sport !== "" || this.when !== "";
  }

  clearFilters(): void {
    this.text = "";
    this.sport = "";
    this.when = "";
    void this.reload();
  }

  async reload(): Promise<void> {
    this.generation += 1;
    this.activities = [];
    this.totals = null;
    this.nextOffset = null;
    await this.fetchPage(0, this.generation);
  }

  async more(): Promise<void> {
    if (this.nextOffset === null || this.isLoading) return;
    await this.fetchPage(this.nextOffset, this.generation);
  }

  private async fetchPage(offset: number, generation: number): Promise<void> {
    this.isLoading = true;
    this.error = null;
    m.redraw();
    try {
      const bounds = boundsOf(this.when);
      const params = new URLSearchParams({ q: this.text, offset: String(offset) });
      if (this.sport !== "") params.set("sport", this.sport);
      if (bounds.from !== null) params.set("from", bounds.from);
      if (bounds.until !== null) params.set("until", bounds.until);
      const response = await fetch(`${STRAVA_API}/activities?${params.toString()}`);
      if (!response.ok) throw await failureOf(response, "Couldn't read your activities");
      const page = (await response.json()) as {
        activities: StravaActivity[];
        totals: StravaTotals;
        next_offset: number | null;
      };
      if (generation !== this.generation) return;
      this.activities.push(...page.activities);
      this.totals = page.totals;
      this.nextOffset = page.next_offset;
    } catch (error) {
      if (generation === this.generation) this.error = messageOf(error);
    } finally {
      if (generation === this.generation) this.isLoading = false;
      m.redraw();
    }
  }

  private async loadSummary(): Promise<void> {
    try {
      const response = await fetch(`${STRAVA_API}/summary`);
      if (!response.ok) throw await failureOf(response, "Couldn't read your sports");
      const summary = (await response.json()) as { sports: { sport: string; count: number }[]; years: number[] };
      this.sports = summary.sports;
      this.years = summary.years;
    } catch {
      this.sports = [];
    }
    m.redraw();
  }

  async select(activityId: string): Promise<void> {
    this.selected = activityId;
    this.detail = null;
    this.detailError = null;
    this.isRawShown = false;
    m.redraw();
    try {
      const response = await fetch(`${STRAVA_API}/activity?${new URLSearchParams({ id: activityId }).toString()}`);
      if (!response.ok) throw await failureOf(response, "Couldn't open that activity");
      const detail = (await response.json()) as StravaActivityDetail;
      if (this.selected === activityId) this.detail = detail;
    } catch (error) {
      if (this.selected === activityId) this.detailError = messageOf(error);
    }
    m.redraw();
  }

  closeActivity(): void {
    this.selected = null;
    this.detail = null;
    this.detailError = null;
  }
}

/** A sport as people say it: "Virtual Ride" from Strava's `VirtualRide`. */
export function sportName(sport: string): string {
  return sport.replace(/([a-z])([A-Z])/g, "$1 $2");
}

export function kilometres(metres: number | null): string {
  if (metres === null) return "";
  const km = metres / 1000;
  return `${km.toLocaleString(undefined, { maximumFractionDigits: km < 100 ? 1 : 0 })} km`;
}

export function duration(seconds: number | null): string {
  if (seconds === null) return "";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours > 0 ? `${hours}h ${String(minutes).padStart(2, "0")}m` : `${minutes}m`;
}

export function metres(value: number | null): string {
  return value === null ? "" : `${Math.round(value).toLocaleString()} m`;
}

/** An activity's start on its own clock, as a list shows it. */
export function startedDate(started: string, isLong = false): string {
  const date = new Date(`${started}Z`);
  if (Number.isNaN(date.getTime())) return "";
  const options: Intl.DateTimeFormatOptions = isLong
    ? {
        weekday: "long",
        year: "numeric",
        month: "long",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
        timeZone: "UTC",
      }
    : { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" };
  return date.toLocaleString(undefined, options);
}
