// The part of Files' models/preferences.ts the ported data views use: each view's layout, remembered.

export type DataLayout = "split" | "list";

const DATA_LAYOUT_KEY = "synced-data-layout:";

export function loadDataLayout(storage: Storage, page: string): DataLayout {
  return storage.getItem(DATA_LAYOUT_KEY + page) === "list" ? "list" : "split";
}

export function saveDataLayout(storage: Storage, page: string, layout: DataLayout): void {
  storage.setItem(DATA_LAYOUT_KEY + page, layout);
}
