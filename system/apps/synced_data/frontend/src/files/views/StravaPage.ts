/**
 * The Strava view, shown in place of the folder when the sidebar's Strava is chosen: the activities Synced data keeps
 * of Strava, latest first, with the totals of whatever the search box and filters (sport, when) leave, and the activity
 * chosen in full beside the list: its numbers, its notes, the way back to it on Strava, and the raw record.
 */

import m from "mithril";

import { Button } from "@imbue/workspace-ui/src/components/Button";

import {
  duration,
  kilometres,
  metres,
  sportName,
  startedDate,
  type StravaActivity,
  type StravaView,
} from "../models/strava";
import {
  backButton,
  countLine,
  filterRow,
  listHeader,
  listRowClass,
  nothingChosen,
  outLink,
  pageTitle,
  rawRecord,
  searchField,
  selectField,
  spinner,
  twoPane,
} from "./dataPage";
import type { FilesController } from "./FilesController";

const STRAVA_URL = "https://www.strava.com/athlete/training";

/** The full-width list's columns: the activity, its sport, its day, and its distance, time moving and climb. */
const LIST_GRID = "grid-cols-[minmax(0,1fr)_minmax(90px,140px)_minmax(110px,140px)_84px_84px_72px]";

function header(app: FilesController, view: StravaView): m.Children {
  const sports: (readonly [string, string])[] = [["", "All sports"]];
  for (const sport of view.sports ?? []) sports.push([sport.sport, `${sportName(sport.sport)} (${sport.count})`]);
  const when: (readonly [string, string])[] = [
    ["", "Any time"],
    ["30d", "Past month"],
    ["90d", "Past 3 months"],
    ["365d", "Past year"],
    ...view.years.map((year): readonly [string, string] => [String(year), String(year)]),
  ];
  const totals = view.totals;
  const count =
    totals === null
      ? view.isLoading
        ? "Looking…"
        : ""
      : [
          `${totals.count.toLocaleString()} ${totals.count === 1 ? "activity" : "activities"}`,
          kilometres(totals.distance_m),
          `${Math.round(totals.moving_s / 3600).toLocaleString()} h moving`,
          `${metres(totals.elevation_m)} climbed`,
        ].join(" · ");
  return [
    pageTitle({
      markScope: "strava",
      title: "Strava",
      openUrl: STRAVA_URL,
      openLabel: "Open Strava",
      sync: { isSyncing: app.sync.isSyncingApp("strava"), onSync: () => void app.sync.start("strava") },
      search: searchField(view.text, "Search your activities", (text) => view.setText(text)),
      layout: app.hasRoomForColumns
        ? { value: app.dataLayoutOf("strava"), onSelect: (layout) => app.setDataLayout("strava", layout) }
        : undefined,
    }),
    filterRow(
      [
        selectField("sport", "Sport", view.sport, sports, (value) => view.setFilter("sport", value)),
        selectField("when", "When", view.when, when, (value) => view.setFilter("when", value)),
      ],
      countLine(count, view.isFiltered, () => view.clearFilters()),
    ),
  ];
}

function activityRow(view: StravaView, activity: StravaActivity): m.Vnode {
  const isSelected = view.selected === activity.id;
  const numbers = [kilometres(activity.distance_m), duration(activity.moving_s), metres(activity.elevation_m)]
    .filter((part) => part !== "" && part !== "0 km" && part !== "0 m")
    .join(" · ");
  return m(
    "button.files-activity-row",
    {
      key: activity.id,
      type: "button",
      "data-activity": activity.id,
      "aria-current": isSelected ? "true" : undefined,
      class: `flex w-full cursor-pointer flex-col gap-0.5 border-b border-default px-4 py-2.5 text-left ${
        isSelected ? "bg-fill-active" : "hover:bg-fill-hover"
      }`,
      onclick: () => void view.select(activity.id),
    },
    [
      m("div", { class: "flex items-baseline gap-2" }, [
        m(
          "span",
          { class: "min-w-0 flex-1 truncate text-(length:--font-size-row) font-semibold text-primary" },
          activity.name,
        ),
        m("span", { class: "shrink-0 type-helper text-faint" }, startedDate(activity.started)),
      ]),
      m("div", { class: "truncate type-helper text-faint" }, [
        sportName(activity.sport),
        numbers ? ` · ${numbers}` : "",
      ]),
    ],
  );
}

/** An activity as a row of the full-width list; a number it has none of is left blank. */
function activityListRow(view: StravaView, activity: StravaActivity): m.Vnode {
  const number = (text: string): string => (text === "0 km" || text === "0 m" ? "" : text);
  return m(
    "button.files-activity-row.files-activity-list-row",
    {
      key: activity.id,
      type: "button",
      "data-activity": activity.id,
      "aria-current": view.selected === activity.id ? "true" : undefined,
      class: listRowClass(LIST_GRID, view.selected === activity.id),
      onclick: () => void view.select(activity.id),
    },
    [
      m("span", { class: "truncate font-semibold text-primary" }, activity.name),
      m("span", { class: "truncate text-secondary" }, sportName(activity.sport)),
      m("span", { class: "truncate text-secondary" }, startedDate(activity.started)),
      m("span", { class: "truncate text-right text-secondary tabular-nums" }, number(kilometres(activity.distance_m))),
      m("span", { class: "truncate text-right text-secondary tabular-nums" }, duration(activity.moving_s)),
      m("span", { class: "truncate text-right text-secondary tabular-nums" }, number(metres(activity.elevation_m))),
    ],
  );
}

function list(view: StravaView, isList: boolean): m.Children {
  if (view.error !== null && view.activities.length === 0) {
    return m("div.files-data-error", { class: "px-4 py-6 type-body text-secondary" }, [
      view.error,
      m(Button, { sm: true, extra: "ml-3", onclick: () => void view.reload() }, "Try again"),
    ]);
  }
  if (view.activities.length === 0) {
    return view.isLoading
      ? spinner()
      : m("div.files-data-none", { class: "px-4 py-6 type-body text-faint" }, "No activities match.");
  }
  return [
    isList
      ? [
          listHeader(
            [
              { label: "Activity" },
              { label: "Sport" },
              { label: "Date" },
              { label: "Distance", isEnd: true },
              { label: "Moving", isEnd: true },
              { label: "Climb", isEnd: true },
            ],
            LIST_GRID,
          ),
          m(
            "div",
            { class: "pt-1" },
            view.activities.map((activity) => activityListRow(view, activity)),
          ),
        ]
      : view.activities.map((activity) => activityRow(view, activity)),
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

function stat(label: string, value: string): m.Vnode | null {
  if (value === "") return null;
  return m("div.files-activity-stat", { class: "flex flex-col gap-0.5 rounded-md border border-default px-3 py-2" }, [
    m("span", { class: "type-helper text-faint" }, label),
    m("span", { class: "type-body font-semibold text-primary" }, value),
  ]);
}

/** Speed for a ride, pace for a run or a walk, from the distance and the time moving. */
function paceOrSpeed(activity: StravaActivity): [string, string] | null {
  if (
    activity.distance_m === null ||
    activity.moving_s === null ||
    activity.distance_m <= 0 ||
    activity.moving_s <= 0
  ) {
    return null;
  }
  if (/Run|Walk|Hike/.test(activity.sport)) {
    const secondsPerKm = activity.moving_s / (activity.distance_m / 1000);
    const minutes = Math.floor(secondsPerKm / 60);
    return ["Pace", `${minutes}:${String(Math.round(secondsPerKm % 60)).padStart(2, "0")} /km`];
  }
  const kmPerHour = activity.distance_m / 1000 / (activity.moving_s / 3600);
  return ["Average speed", `${kmPerHour.toFixed(1)} km/h`];
}

export function reader(view: StravaView, isNarrow: boolean): m.Children {
  if (view.selected === null) return nothingChosen("Choose an activity to see it here.");
  const back = isNarrow ? backButton("Back to activities", () => view.closeActivity()) : null;
  if (view.detailError !== null) return [back, m("div", { class: "type-body text-secondary" }, view.detailError)];
  const detail = view.detail;
  if (detail === null) return [back, spinner()];
  const activity = detail.activity;
  const pace = paceOrSpeed(activity);
  const flags = [
    detail.is_indoor ? "Indoor" : "",
    detail.is_commute ? "Commute" : "",
    detail.is_private ? "Private" : "",
  ]
    .filter((flag) => flag !== "")
    .join(" · ");
  return [
    back,
    m("div", { class: "flex items-start gap-3" }, [
      m("h2.files-activity-name", { class: "min-w-0 flex-1 type-heading text-primary" }, activity.name),
      outLink(activity.url, "Open in Strava", "files-open-in-strava mt-0.5"),
    ]),
    m("div", { class: "mt-1 type-body text-secondary" }, [
      sportName(activity.sport),
      " · ",
      startedDate(activity.started, true),
      flags ? ` · ${flags}` : "",
    ]),
    m("div.files-activity-stats", { class: "mt-5 grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2" }, [
      stat("Distance", activity.distance_m ? kilometres(activity.distance_m) : ""),
      stat("Moving time", duration(activity.moving_s)),
      stat("Elapsed time", duration(activity.elapsed_s)),
      stat("Elevation gain", activity.elevation_m ? metres(activity.elevation_m) : ""),
      pace === null ? null : stat(pace[0], pace[1]),
    ]),
    detail.description
      ? m("div", { class: "mt-5" }, [
          m("h3", { class: "mb-1.5 type-section text-faint" }, "Notes"),
          m(
            "div.files-activity-notes",
            { class: "whitespace-pre-wrap break-words type-body text-primary" },
            detail.description,
          ),
        ])
      : null,
    rawRecord(detail.raw, view.isRawShown, () => (view.isRawShown = !view.isRawShown)),
  ];
}

export function StravaPage(): m.Component<{ app: FilesController }> {
  return {
    oninit({ attrs: { app } }) {
      app.strava.open();
    },
    view({ attrs: { app } }) {
      const view = app.strava;
      const isNarrow = !app.hasRoomForColumns;
      const isList = !isNarrow && app.dataLayoutOf("strava") === "list";
      return twoPane({
        name: "strava",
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
