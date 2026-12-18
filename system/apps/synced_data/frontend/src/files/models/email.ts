/**
 * The Gmail view's model: the emails Synced data keeps of Gmail that the search box and the filters leave
 * (`/__files/api/apps/email/messages`, a page at a time), the senders to filter by, and the conversation open beside
 * them, rendered.
 */

import m from "mithril";

import { failureOf } from "./connections";

export const EMAIL_API = "/api/apps/email";

/** The mailboxes the view filters by, as the server names them, and as the person knows them. */
export const MAILBOXES: readonly (readonly [string, string])[] = [
  ["", "All mail"],
  ["inbox", "Inbox"],
  ["primary", "Primary"],
  ["promotions", "Promotions"],
  ["updates", "Updates"],
  ["social", "Social"],
  ["sent", "Sent"],
  ["starred", "Starred"],
  ["important", "Important"],
  ["spam", "Spam"],
];

/** How far back the view looks. */
export const SINCE: readonly (readonly [string, string])[] = [
  ["", "Any time"],
  ["7d", "Past week"],
  ["30d", "Past month"],
  ["90d", "Past 3 months"],
  ["365d", "Past year"],
];

export interface EmailMessage {
  id: string;
  /** The conversation it is part of. */
  thread: string;
  subject: string;
  sender: string;
  snippet: string;
  sent_at: string;
  url: string | null;
}

interface EmailPage {
  messages: EmailMessage[];
  total: number;
  next_offset: number | null;
}

export interface EmailSender {
  name: string;
  count: number;
}

export interface EmailThread {
  id: string;
  subject: string;
  account: string | null;
  url: string | null;
  /** Markdown, with the sync engine's HTML shapes in it: a person, a time, one section an email. */
  body: string;
}

/** How long typing pauses before the search runs. */
const SEARCH_PAUSE_MS = 250;

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// Synced data: each conversation is read once and kept, so one read ahead of a click (a pointer resting on its row) makes
// the click open it at once.
const threads = new Map<string, Promise<EmailThread>>();

export function readThread(thread: string): Promise<EmailThread> {
  let read = threads.get(thread);
  if (read === undefined) {
    read = (async () => {
      const response = await fetch(`${EMAIL_API}/threads/${encodeURIComponent(thread)}`);
      if (!response.ok) throw await failureOf(response, "Couldn't open that email");
      return (await response.json()) as EmailThread;
    })();
    read.catch(() => threads.delete(thread));
    threads.set(thread, read);
  }
  return read;
}

export class EmailView {
  text = "";
  mailbox = "";
  sender = "";
  since = "";
  /** One row a conversation: its newest email the search left. */
  messages: EmailMessage[] = [];
  total: number | null = null;
  nextOffset: number | null = null;
  isLoading = false;
  error: string | null = null;
  senders: EmailSender[] | null = null;
  /** The conversation open beside the list. */
  selected: string | null = null;
  thread: EmailThread | null = null;
  threadError: string | null = null;
  /** Each search outdates the pages of the one before it. */
  private generation = 0;
  private searchTimer: number | null = null;

  /** Read the first page and the senders, once: coming back to the view keeps where it was. */
  open(): void {
    if (this.total === null && !this.isLoading && this.error === null) void this.reload();
    if (this.senders === null) void this.loadSenders();
  }

  setText(text: string): void {
    this.text = text;
    if (this.searchTimer !== null) window.clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => {
      this.searchTimer = null;
      void this.reload();
    }, SEARCH_PAUSE_MS);
  }

  setFilter(filter: "mailbox" | "sender" | "since", value: string): void {
    this[filter] = value;
    void this.reload();
  }

  get isFiltered(): boolean {
    return this.text.trim() !== "" || this.mailbox !== "" || this.sender !== "" || this.since !== "";
  }

  clearFilters(): void {
    this.text = "";
    this.mailbox = "";
    this.sender = "";
    this.since = "";
    void this.reload();
  }

  async reload(): Promise<void> {
    this.generation += 1;
    this.messages = [];
    this.total = null;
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
      const params = new URLSearchParams({ q: this.text, offset: String(offset) });
      if (this.mailbox !== "") params.set("mailbox", this.mailbox);
      if (this.sender !== "") params.set("sender", this.sender);
      if (this.since !== "") params.set("since", this.since);
      const response = await fetch(`${EMAIL_API}/messages?${params.toString()}`);
      if (!response.ok) throw await failureOf(response, "Couldn't read your emails");
      const page = (await response.json()) as EmailPage;
      if (generation !== this.generation) return;
      const shown = new Set(this.messages.map((message) => message.thread));
      for (const message of page.messages) {
        if (shown.has(message.thread)) continue;
        shown.add(message.thread);
        this.messages.push(message);
      }
      this.total = page.total;
      this.nextOffset = page.next_offset;
    } catch (error) {
      if (generation === this.generation) this.error = messageOf(error);
    } finally {
      if (generation === this.generation) this.isLoading = false;
      m.redraw();
    }
  }

  private async loadSenders(): Promise<void> {
    try {
      const response = await fetch(`${EMAIL_API}/senders`);
      if (!response.ok) throw await failureOf(response, "Couldn't read who your emails are from");
      this.senders = ((await response.json()) as { senders: EmailSender[] }).senders;
    } catch {
      this.senders = [];
    }
    m.redraw();
  }

  async select(thread: string): Promise<void> {
    this.selected = thread;
    this.thread = null;
    this.threadError = null;
    m.redraw();
    try {
      const opened = await readThread(thread);
      if (this.selected === thread) this.thread = opened;
    } catch (error) {
      if (this.selected === thread) this.threadError = messageOf(error);
    }
    m.redraw();
  }

  closeThread(): void {
    this.selected = null;
    this.thread = null;
    this.threadError = null;
  }
}

/** The name an email is signed with, without the address: "Google" from "Google <no-reply@accounts.google.com>". */
export function senderName(sender: string): string {
  const named = /^\s*"?([^"<]*?)"?\s*<[^>]+>\s*$/.exec(sender);
  if (named !== null && named[1] !== "") return named[1];
  return sender.replace(/^<|>$/g, "");
}

/** When an email was sent, as a list shows it: the time today, the day this year, the date before. */
export function shortDate(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  }
  if (date.getFullYear() === now.getFullYear()) {
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  return date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}
