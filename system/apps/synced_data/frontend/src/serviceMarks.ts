// Files' service logos (system/apps/files/frontend/src/views/serviceMarks.ts): Imbue Studio's own
// service-icon set, folded into the page's script and drawn from data URLs, so a page showing every service at once
// makes no burst of image requests. A scope is a latchkey service name plus a transport suffix (`slack-api`), and the
// logo files are named by the service, so the service is the scope's longest hyphen-prefix with a logo.

// The set ships with the mngr assets this workspace vendors (system/vendor/mngr-assets), as Files reads it.
const MARK_SOURCES = import.meta.glob<string>(
  [
    "../../../../vendor/mngr-assets/apps/minds/imbue/minds/desktop_client/static/service_icons/*.svg",
    "!**/*-on-dark.svg",
  ],
  {
    eager: true,
    query: "?raw",
    import: "default",
  },
);

const MARK_SOURCE_BY_SERVICE: ReadonlyMap<string, string> = new Map(
  Object.entries(MARK_SOURCES).map(([filePath, source]): [string, string] => [
    filePath.slice(filePath.lastIndexOf("/") + 1, -".svg".length),
    source,
  ]),
);

const markUrls = new Map<string, string>();

function markUrlOf(service: string): string {
  let url = markUrls.get(service);
  if (url === undefined) {
    url = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(MARK_SOURCE_BY_SERVICE.get(service) ?? "")}`;
    markUrls.set(service, url);
  }
  return url;
}

/** The logo URL for `scope`'s service, or null when the set has none for it. */
export function serviceMarkUrl(scope: string): string | null {
  const parts = scope.split("-");
  for (let count = parts.length; count > 0; count--) {
    const service = parts.slice(0, count).join("-");
    if (MARK_SOURCE_BY_SERVICE.has(service)) return markUrlOf(service);
  }
  return null;
}
