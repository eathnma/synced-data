/**
 * The Gmail view, shown in place of the folder when the sidebar's Gmail is chosen: the emails Synced data keeps of
 * Gmail, newest first, with a search box and filters (mailbox, sender, how far back) over them, and the conversation
 * chosen rendered beside the list, with the way back to it in Gmail.
 */

import { marked } from "marked";
import m from "mithril";

import { Button } from "@imbue/workspace-ui/src/components/Button";

import { MAILBOXES, SINCE, senderName, shortDate, type EmailMessage, type EmailView } from "../models/email";
import {
  backButton,
  countLine,
  filterRow,
  listHeader,
  listRowClass,
  nothingChosen,
  outLink,
  pageTitle,
  sanitizedHtml,
  searchField,
  selectField,
  spinner,
  twoPane,
} from "./dataPage";
import type { FilesController } from "./FilesController";

const GMAIL_URL = "https://mail.google.com/mail/u/0/";

/** The full-width list's columns: who sent it, its subject with the start of its text, and when. */
const LIST_GRID = "grid-cols-[minmax(120px,200px)_minmax(0,1fr)_96px]";

const renderedBodies = new Map<string, string>();

function renderedBody(threadId: string, body: string): string {
  let html = renderedBodies.get(threadId);
  if (html === undefined) {
    html = sanitizedHtml(marked.parse(body, { async: false }));
    renderedBodies.set(threadId, html);
  }
  return html;
}

// The rendered conversation's look: one section an email under a line naming who sent it and when, the page's own
// title left out (the reader heads it already).
const BODY_CLASS =
  "files-email-body break-words type-body text-primary " +
  "[&_h1.page-title]:hidden [&_.msg]:border-t [&_.msg]:border-default [&_.msg]:py-4 [&_.msg:first-of-type]:border-t-0 " +
  "[&_.msg:first-of-type]:pt-0 [&_h2]:mb-2 [&_h2]:flex [&_h2]:flex-wrap [&_h2]:items-baseline [&_h2]:gap-x-2 " +
  "[&_h2]:text-(length:--font-size-body) [&_h2]:font-semibold [&_h2_a]:text-primary [&_h2_a]:no-underline " +
  "[&_time]:font-normal [&_time]:text-faint [&_time]:text-(length:--font-size-row) [&_.source-link]:text-faint " +
  "[&_.source-link]:no-underline [&_p]:my-2 [&_a]:text-accent [&_a]:underline [&_ul]:my-2 [&_ul]:list-disc " +
  "[&_ul]:pl-5 [&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5 [&_blockquote]:my-2 [&_blockquote]:border-l-2 " +
  "[&_blockquote]:border-default [&_blockquote]:pl-3 [&_blockquote]:text-secondary [&_pre]:whitespace-pre-wrap " +
  "[&_table]:block [&_table]:max-w-full [&_table]:overflow-x-auto [&_hr]:my-3 [&_hr]:border-default";

function header(app: FilesController, view: EmailView): m.Children {
  const account = (app.model.accounts ?? []).find((each) => each.data_type === "email") ?? null;
  const senders: (readonly [string, string])[] = [["", "Anyone"]];
  for (const sender of view.senders ?? []) senders.push([sender.name, senderName(sender.name)]);
  // A sender picked from a search (not one of the most frequent) still shows as picked.
  if (view.sender !== "" && !senders.some(([value]) => value === view.sender)) {
    senders.push([view.sender, senderName(view.sender)]);
  }
  const count =
    view.total === null
      ? view.isLoading
        ? "Looking…"
        : ""
      : `${view.total.toLocaleString()} ${view.total === 1 ? "email" : "emails"}`;
  return [
    pageTitle({
      markScope: "google-gmail",
      title: "Gmail",
      openUrl: GMAIL_URL,
      openLabel: "Open Gmail",
      sync: { isSyncing: app.sync.isSyncingApp("email"), onSync: () => void app.sync.start("email") },
      search: searchField(view.text, "Search your emails", (text) => view.setText(text)),
      layout: app.hasRoomForColumns
        ? { value: app.dataLayoutOf("email"), onSelect: (layout) => app.setDataLayout("email", layout) }
        : undefined,
    }),
    filterRow(
      [
        selectField("mailbox", "Mailbox", view.mailbox, MAILBOXES, (value) => view.setFilter("mailbox", value)),
        selectField("sender", "From", view.sender, senders, (value) => view.setFilter("sender", value)),
        selectField("since", "When", view.since, SINCE, (value) => view.setFilter("since", value)),
      ],
      countLine(count, view.isFiltered, () => view.clearFilters()),
      account?.account,
    ),
  ];
}

function messageRow(view: EmailView, message: EmailMessage): m.Vnode {
  const isSelected = view.selected === message.thread;
  return m(
    "button.files-email-row",
    {
      key: message.thread,
      type: "button",
      "data-thread": message.thread,
      "aria-current": isSelected ? "true" : undefined,
      class: `flex w-full cursor-pointer flex-col gap-0.5 border-b border-default px-4 py-2.5 text-left ${
        isSelected ? "bg-fill-active" : "hover:bg-fill-hover"
      }`,
      onclick: () => void view.select(message.thread),
    },
    [
      m("div", { class: "flex items-baseline gap-2" }, [
        m(
          "span",
          { class: "min-w-0 flex-1 truncate text-(length:--font-size-row) font-semibold text-primary" },
          senderName(message.sender) || "(unknown sender)",
        ),
        m("span", { class: "shrink-0 type-helper text-faint" }, shortDate(message.sent_at)),
      ]),
      m("div", { class: "truncate text-(length:--font-size-row) text-primary" }, message.subject),
      m("div", { class: "truncate type-helper text-faint" }, message.snippet),
    ],
  );
}

/** A message as a row of the full-width list. */
function messageListRow(view: EmailView, message: EmailMessage): m.Vnode {
  return m(
    "button.files-email-row.files-email-list-row",
    {
      key: message.thread,
      type: "button",
      "data-thread": message.thread,
      "aria-current": view.selected === message.thread ? "true" : undefined,
      class: listRowClass(LIST_GRID, view.selected === message.thread),
      onclick: () => void view.select(message.thread),
    },
    [
      m("span", { class: "truncate font-semibold text-primary" }, senderName(message.sender) || "(unknown sender)"),
      m("span", { class: "truncate" }, [
        m("span", { class: "text-primary" }, message.subject),
        message.snippet ? m("span", { class: "text-faint" }, ` · ${message.snippet}`) : null,
      ]),
      m("span", { class: "truncate text-right text-secondary tabular-nums" }, shortDate(message.sent_at)),
    ],
  );
}

function list(view: EmailView, isList: boolean): m.Children {
  if (view.error !== null && view.messages.length === 0) {
    return m("div.files-data-error", { class: "px-4 py-6 type-body text-secondary" }, [
      view.error,
      m(Button, { sm: true, extra: "ml-3", onclick: () => void view.reload() }, "Try again"),
    ]);
  }
  if (view.messages.length === 0) {
    return view.isLoading
      ? spinner()
      : m("div.files-data-none", { class: "px-4 py-6 type-body text-faint" }, "No emails match.");
  }
  return [
    isList
      ? [
          listHeader([{ label: "From" }, { label: "Subject" }, { label: "Date", isEnd: true }], LIST_GRID),
          m(
            "div",
            { class: "pt-1" },
            view.messages.map((message) => messageListRow(view, message)),
          ),
        ]
      : view.messages.map((message) => messageRow(view, message)),
    view.nextOffset === null
      ? null
      : m(
          "div",
          { class: "flex justify-center py-3" },
          m(
            Button,
            { sm: true, disabled: view.isLoading, onclick: () => void view.more() },
            view.isLoading ? "Loading…" : "Show more",
          ),
        ),
  ];
}

export function reader(view: EmailView, isNarrow: boolean): m.Children {
  if (view.selected === null) return nothingChosen("Choose an email to read it here.");
  const back = isNarrow ? backButton("Back to emails", () => view.closeThread()) : null;
  if (view.threadError !== null) return [back, m("div", { class: "type-body text-secondary" }, view.threadError)];
  const thread = view.thread;
  if (thread === null) return [back, spinner()];
  return [
    back,
    m("div", { class: "mb-4 flex items-start gap-3" }, [
      m("h2.files-email-subject", { class: "min-w-0 flex-1 type-heading text-primary" }, thread.subject),
      thread.url === null ? null : outLink(thread.url, "Open in Gmail", "files-open-in-gmail mt-0.5"),
    ]),
    m("div", { class: BODY_CLASS }, m.trust(renderedBody(thread.id, thread.body))),
  ];
}

export function EmailPage(): m.Component<{ app: FilesController }> {
  return {
    oninit({ attrs: { app } }) {
      app.email.open();
    },
    view({ attrs: { app } }) {
      const view = app.email;
      const isNarrow = !app.hasRoomForColumns;
      const isList = !isNarrow && app.dataLayoutOf("email") === "list";
      return twoPane({
        name: "email",
        isNarrow,
        isList,
        isReading: view.selected !== null,
        header: header(app, view),
        list: list(view, isList),
        reader: reader(view, isNarrow || isList),
      });
    },
  };
}
