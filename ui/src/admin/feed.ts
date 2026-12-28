// One thing the dashboard keeps reading from the server: at once, then again a while after each
// answer, and only while the tab is visible. A read that fails leaves the last answer in place.

import { useEffect, useSyncExternalStore } from "react";

export interface Snapshot<T> {
  data: T | null;
  /** When `data` arrived, by this browser's clock. */
  at: number | null;
  /** What the latest read failed with. Null while the data is current. */
  error: unknown;
}

/** `last` is what the feed holds as the read begins. */
export type Read<T> = (signal: AbortSignal, last: T | null) => Promise<T>;

export interface Visibility {
  readonly visibilityState: DocumentVisibilityState;
  addEventListener(type: "visibilitychange", listener: () => void): void;
  removeEventListener(type: "visibilitychange", listener: () => void): void;
}

export interface Feed<T> {
  get: () => Snapshot<T>;
  subscribe: (listener: () => void) => () => void;
  /** Begin reading. What it returns ends it. */
  start: () => () => void;
  /** Read now, with `one` in place of the feed's own read when something else is asked for. */
  refresh: (one?: Read<T>) => void;
}

export function createFeed<T>(
  read: Read<T>,
  everyMs: number,
  onError: (error: unknown) => void = () => undefined,
  page: () => Visibility = () => document,
): Feed<T> {
  let snapshot: Snapshot<T> = { data: null, at: null, error: null };
  const listeners = new Set<() => void>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let reading: AbortController | null = null;
  let due = 0;
  let running = false;

  const set = (next: Snapshot<T>) => {
    snapshot = next;
    for (const listener of listeners) listener();
  };

  const schedule = () => {
    clearTimeout(timer);
    if (!running || reading || page().visibilityState !== "visible") return;
    timer = setTimeout(() => void run(), Math.max(0, due - Date.now()));
  };

  const run = async (one: Read<T> = read) => {
    clearTimeout(timer);
    reading?.abort();
    const mine = new AbortController();
    reading = mine;
    try {
      const data = await one(mine.signal, snapshot.data);
      if (mine.signal.aborted) return;
      set({ data, at: Date.now(), error: null });
    } catch (error) {
      if (mine.signal.aborted) return;
      set({ ...snapshot, error });
      onError(error);
    }
    reading = null;
    due = Date.now() + everyMs;
    schedule();
  };

  return {
    get: () => snapshot,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    start: () => {
      running = true;
      due = 0;
      // Shown again, the tab gets what fell due while it was hidden at once.
      const look = () => schedule();
      page().addEventListener("visibilitychange", look);
      if (page().visibilityState === "visible") void run();
      return () => {
        running = false;
        clearTimeout(timer);
        reading?.abort();
        reading = null;
        page().removeEventListener("visibilitychange", look);
      };
    },
    refresh: (one) => {
      if (running) void run(one);
    },
  };
}

/** The feed's latest answer, read for as long as the component is on the page. */
export function useFeed<T>(feed: Feed<T>): Snapshot<T> {
  useEffect(() => feed.start(), [feed]);
  return useSyncExternalStore(feed.subscribe, feed.get);
}
