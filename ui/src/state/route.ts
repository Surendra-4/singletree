// The part of the address after the `#`, which says what the main pane shows, and the one path
// that shows something else: the admin page.

export const isAdminPath = (path: string): boolean => /^\/admin\/?$/.test(path);

/** Where the interface goes by itself. */
export type Place = { view: "new" } | { view: "memory" } | { view: "session"; id: string };

/** `missing` is an address that names no place. Only the user can bring one. */
export type Route = Place | { view: "missing" };

const START = new Set(["", "#", "#/", "#/new"]);

export function routeOf(hash: string): Route {
  if (START.has(hash)) return { view: "new" };
  if (hash === "#/memory") return { view: "memory" };
  const id = /^#\/s\/([^/]+)$/.exec(hash)?.[1];
  if (id === undefined) return { view: "missing" };
  try {
    return { view: "session", id: decodeURIComponent(id) };
  } catch {
    // A `%` that starts no escape, as in an address that was cut short.
    return { view: "missing" };
  }
}

export function hashOf(place: Place): string {
  return place.view === "session" ? `#/s/${encodeURIComponent(place.id)}` : `#/${place.view}`;
}
