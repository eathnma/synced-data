/**
 * The parts every connected app's view is made of, so Gmail, Google Calendar, Strava and Slack read as one family:
 * a header with the app's logo, name and the way out to the app itself; a search box and filters; a line saying how
 * many there are; and a list beside the record chosen from it, the record in the list's place on a narrow window.
 * The list can instead fill the page as rows with columns, as the Files list view does; a record chosen from it then
 * takes the list's place, as on a narrow window.
 */

import DOMPurify from "dompurify";
import m from "mithril";

import { Button } from "@imbue/workspace-ui/src/components/Button";
import { icon } from "@imbue/workspace-ui/src/components/icons";
import { SegmentedControl } from "@imbue/workspace-ui/src/components/segmentedControl";

import type { DataLayout } from "../models/preferences";

import { serviceMarkUrl } from "./serviceMarks";

// Every link of synced content opens outside the window, and nothing in it may fetch on its own: no images (the
// page's policy would refuse a remote one anyway), styles, frames or forms.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});
const SANITIZE = {
  FORBID_TAGS: ["img", "style", "form", "input", "button", "textarea", "select", "iframe", "video", "audio", "svg"],
  FORBID_ATTR: ["style"],
};

/** HTML from a synced app, safe to show: links open outside, and nothing fetches on its own. */
export function sanitizedHtml(html: string): string {
  return DOMPurify.sanitize(html, SANITIZE);
}

/** A link out of the workspace, with the arrow that says so. */
export function outLink(href: string, label: string, className = ""): m.Vnode {
  return m(
    "a.files-out-link",
    {
      href,
      target: "_blank",
      rel: "noopener noreferrer",
      class: `flex shrink-0 items-center gap-1 text-(length:--font-size-row) text-secondary hover:text-primary ${className}`,
    },
    [label, m.trust(icon("arrow-up-right", { size: 13 }))],
  );
}

export interface PageHeaderAttrs {
  /** The scope the app's logo is found by (`google-gmail`, `strava`). */
  markScope: string;
  title: string;
  /** Which account, in grey beside the name. */
  subtitle?: string | null;
  openUrl?: string | null;
  openLabel?: string;
  /** The app's Sync button: whether its data is syncing, and what a click does. */
  sync?: { isSyncing: boolean; onSync: () => void };
  /** The search box, on the line of the app's name. */
  search?: m.Children;
  /** The switch between the list beside the record and the full-width list; absent where there is room for one only. */
  layout?: { value: DataLayout; onSelect: (layout: DataLayout) => void };
}

const LAYOUTS: readonly { value: DataLayout; label: string; icon: "panel-left" | "list" }[] = [
  { value: "split", label: "View beside the list", icon: "panel-left" },
  { value: "list", label: "View as list", icon: "list" },
];

function layoutSwitch(layout: { value: DataLayout; onSelect: (layout: DataLayout) => void }): m.Vnode {
  return m("div.files-data-layout", { class: "ml-2 flex shrink-0" }, [
    m(SegmentedControl<DataLayout>, {
      label: "View",
      segments: LAYOUTS.map((each) => ({
        value: each.value,
        label: each.label,
        icon: each.icon,
        attrs: { "data-data-layout": each.value },
      })),
      value: layout.value,
      onSelect: layout.onSelect,
    }),
  ]);
}

/** The Sync button at the top of an app's page: it updates that app's synced data, and turns while it does. */
function syncButton(sync: { isSyncing: boolean; onSync: () => void }): m.Vnode {
  return m(
    Button,
    {
      sm: true,
      "data-action": "sync-app",
      "aria-busy": sync.isSyncing ? "true" : undefined,
      disabled: sync.isSyncing,
      onclick: sync.onSync,
    },
    [
      m.trust(icon("refresh", { size: 13, className: `shrink-0 ${sync.isSyncing ? "animate-spin" : ""}` })),
      m("span", { class: "ml-1.5" }, sync.isSyncing ? "Syncing…" : "Sync"),
    ],
  );
}

export function pageTitle(attrs: PageHeaderAttrs): m.Vnode {
  // Inside Synced data the connection's own header already shows the logo, name, account, the way out and
  // the Sync button, so the view's header keeps only its search box and the layout switch.
  return m("div", { class: "flex items-center gap-2.5" }, [
    attrs.search !== undefined ? m("div", { class: "flex min-w-0 flex-1" }, attrs.search) : m("span", { class: "flex-1" }),
    attrs.layout ? layoutSwitch(attrs.layout) : null,
  ]);
}

/** The line under an app's name: its filters, how many there are, and which account they're from. */
export function filterRow(filters: m.Children, count: m.Children, account?: string | null): m.Vnode {
  return m("div.files-data-filters", { class: "flex flex-wrap items-center gap-2" }, [
    filters,
    m("div", { class: "ml-1" }, count),
    // Only where the line has room for it: never a line of its own.
    account
      ? m(
          "span.files-data-account",
          { class: "ml-auto hidden min-w-0 truncate type-helper text-faint @3xl:block" },
          account,
        )
      : null,
  ]);
}

export function searchField(value: string, placeholder: string, onInput: (value: string) => void): m.Vnode {
  return m(
    "label.files-data-search",
    {
      class:
        "flex h-8 min-w-40 flex-1 items-center gap-2 rounded-md border border-default bg-surface px-2.5 text-faint focus-within:border-accent",
    },
    [
      m.trust(icon("search", { size: 14, className: "shrink-0" })),
      m("input", {
        type: "search",
        placeholder,
        "aria-label": placeholder,
        value,
        class:
          "min-w-0 flex-1 bg-transparent text-(length:--font-size-row) text-primary outline-none placeholder:text-faint",
        oninput: (event: InputEvent) => onInput((event.target as HTMLInputElement).value),
      }),
    ],
  );
}

export function selectField(
  name: string,
  label: string,
  value: string,
  options: readonly (readonly [string, string])[],
  onChange: (value: string) => void,
): m.Vnode {
  // The browser's own arrow sits hard against the edge and differs from one system to the next, so it is hidden and
  // the design's chevron drawn over the select instead, with room on both sides.
  return m("span.files-data-filter-box", { class: "relative flex shrink-0 items-center" }, [
    m(
      "select.files-data-filter",
      {
        "data-filter": name,
        "aria-label": label,
        class:
          "h-8 max-w-48 cursor-pointer appearance-none truncate rounded-md border border-default bg-surface py-0 pr-8 pl-2.5 text-(length:--font-size-row) text-primary hover:bg-fill-hover focus-visible:border-accent focus-visible:outline-none",
        value,
        onchange: (event: Event) => onChange((event.target as HTMLSelectElement).value),
      },
      options.map(([optionValue, text]) => m("option", { value: optionValue }, text)),
    ),
    m.trust(icon("chevron-down", { size: 14, className: "pointer-events-none absolute right-2.5 text-faint" })),
  ]);
}

/** How many there are, and the way back to all of them when a search or filter narrowed them. */
export function countLine(text: string, isFiltered: boolean, onClear: () => void): m.Vnode {
  return m("div.files-data-count", { class: "flex items-center gap-2 type-helper text-faint" }, [
    text,
    isFiltered
      ? m("button", { type: "button", class: "cursor-pointer text-accent hover:underline", onclick: onClear }, "Clear")
      : null,
  ]);
}

export function spinner(): m.Vnode {
  return m("div", { class: "flex justify-center pt-12" }, m("div.spinner"));
}

export function backButton(label: string, onclick: () => void): m.Vnode {
  return m(
    "button.files-data-back",
    {
      type: "button",
      class:
        "mb-3 flex cursor-pointer items-center gap-1 text-(length:--font-size-row) text-secondary hover:text-primary",
      onclick,
    },
    [m.trust(icon("chevron-left", { size: 14 })), label],
  );
}

/** The raw record a view's details came from, behind a quiet toggle, pretty-printed as it was received. */
export function rawRecord(raw: string, isShown: boolean, onToggle: () => void): m.Children {
  return [
    m(
      "button.files-raw-toggle",
      {
        type: "button",
        class: "mt-6 cursor-pointer type-helper text-faint hover:text-secondary",
        onclick: onToggle,
      },
      isShown ? "Hide raw record" : "Show raw record",
    ),
    isShown
      ? m(
          "pre.files-raw-record",
          {
            class:
              "mt-2 max-h-[480px] overflow-auto rounded-md border border-default bg-surface-secondary p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-secondary",
          },
          raw,
        )
      : null,
  ];
}

export interface TwoPaneAttrs {
  name: string;
  isNarrow: boolean;
  /** The full-width list with columns: the record chosen from it takes its place, under the header. */
  isList?: boolean;
  isReading: boolean;
  header: m.Children;
  list: m.Children;
  reader: m.Children;
}

/** The header over a list and the record chosen from it; on a narrow window, or with the full-width list, the record
 *  takes the list's place. */
export function twoPane(attrs: TwoPaneAttrs): m.Vnode {
  const { name, isNarrow, isReading } = attrs;
  const isList = attrs.isList === true && !isNarrow;
  const isSingle = isNarrow || isList;
  return m(`div.files-data-page.files-${name}-page`, { class: "flex h-full min-h-0 flex-col" }, [
    isNarrow && isReading
      ? null
      : m("div.files-data-header", { class: "@container flex shrink-0 flex-col gap-3 px-5 pt-4 pb-3" }, attrs.header),
    m("div", { class: "flex min-h-0 flex-1 border-t border-default" }, [
      isSingle && isReading
        ? null
        : m(
            `div.files-data-list.files-${name}-list`,
            {
              "data-layout": isList ? "list" : "split",
              class: `min-h-0 overflow-y-auto ${isSingle ? "flex-1" : "w-[40%] min-w-72 max-w-[460px] border-r border-default"}`,
            },
            attrs.list,
          ),
      isSingle && !isReading
        ? null
        : m(
            `div.files-data-reader.files-${name}-reader`,
            { class: "min-h-0 min-w-0 flex-1 overflow-y-auto px-6 py-5" },
            attrs.reader,
          ),
    ]),
  ]);
}

/** A column of the full-width list: its name, and whether its values (numbers, dates) sit at its right edge. */
export interface ListColumn {
  label: string;
  isEnd?: boolean;
}

/** The full-width list's header, over rows laid out on the same `grid` columns. */
export function listHeader(columns: readonly ListColumn[], gridClass: string): m.Vnode {
  return m(
    "div.files-data-list-header",
    {
      role: "row",
      class: `sticky top-0 z-(--z-content) mx-2 grid ${gridClass} h-7 items-center gap-4 border-b border-subtle bg-surface px-3 type-helper text-secondary`,
    },
    columns.map((column) => m("div", { class: `truncate ${column.isEnd === true ? "text-right" : ""}` }, column.label)),
  );
}

/** The classes of a row of the full-width list. */
export function listRowClass(gridClass: string, isSelected: boolean): string {
  return `mx-2 grid ${gridClass} h-8 w-[calc(100%-1rem)] cursor-pointer items-center gap-4 rounded-md px-3 text-left text-(length:--font-size-row) ${
    isSelected ? "bg-fill-active" : "hover:bg-fill-hover"
  }`;
}

/** The reader with nothing chosen. */
export function nothingChosen(text: string): m.Vnode {
  return m("div", { class: "flex h-full items-center justify-center px-6 type-body text-faint" }, text);
}
