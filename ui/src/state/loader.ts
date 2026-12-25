// Loads shared by key. However many parts of the interface ask for the same thing, one request
// is made; its result is kept for the next one who asks; and when the last one asking goes
// away before the request has ended, the request is stopped.

import { describeError } from "../api/client";

export type Loaded<T> =
  { state: "loading" } | { state: "ready"; data: T } | { state: "error"; message: string };

/** Lets a load read other resources. They are shared like any other, and stop with the load. */
export type Use = <T>(resource: Resource<T>) => Promise<T>;

export interface Resource<T> {
  /** Names what is loaded: two resources with the same key are the same thing. */
  key: string;
  load: (signal: AbortSignal, use: Use) => Promise<T>;
}

export type Loader = ReturnType<typeof createLoader>;

interface Entry {
  state: Loaded<unknown>;
  promise: Promise<unknown>;
  stop: AbortController;
  /** How many watchers and loads are waiting for, or showing, this entry. */
  holders: number;
  listeners: Set<() => void>;
}

const LOADING: Loaded<never> = { state: "loading" };
/** How many results the loader holds before it forgets the oldest that nobody is showing. */
const KEPT = 100;

export function createLoader() {
  // Oldest first: an entry moves to the end whenever it is asked for.
  const entries = new Map<string, Entry>();

  const show = (entry: Entry, state: Loaded<unknown>) => {
    entry.state = state;
    for (const listener of [...entry.listeners]) listener();
  };

  const launch = (entry: Entry, resource: Resource<unknown>) => {
    const stop = new AbortController();
    const used: (() => void)[] = [];
    const use: Use = <T>(needed: Resource<T>) => {
      const { entry: other, release } = hold(needed);
      used.push(release);
      // The key says what an entry holds, so this is the promise of that resource's load.
      return other.promise as Promise<T>;
    };
    const release = () => {
      for (const one of used.splice(0)) one();
    };
    const settle = (state: Loaded<unknown>) => {
      release();
      if (!stop.signal.aborted) show(entry, state);
    };
    stop.signal.addEventListener("abort", release, { once: true });
    entry.stop = stop;
    entry.promise = new Promise((resolve) => resolve(resource.load(stop.signal, use))).then(
      (data) => {
        settle({ state: "ready", data });
        return data;
      },
      (error: unknown) => {
        settle({ state: "error", message: describeError(error) });
        throw error;
      },
    );
    // Whoever watches reads the failure from the state; a load that uses this one awaits it.
    entry.promise.catch(() => undefined);
    show(entry, LOADING);
  };

  /** Forget the oldest results that nobody holds, down to the number that is kept. */
  const trim = () => {
    let spare = entries.size - KEPT;
    for (const [key, entry] of entries) {
      if (spare <= 0) break;
      if (entry.holders > 0) continue;
      entries.delete(key);
      spare -= 1;
    }
  };

  function hold<T>(resource: Resource<T>): { entry: Entry; release: () => void } {
    const { key } = resource;
    const known = entries.get(key);
    const entry: Entry = known ?? {
      state: LOADING,
      promise: Promise.resolve(),
      stop: new AbortController(),
      holders: 0,
      listeners: new Set(),
    };
    entries.delete(key);
    entries.set(key, entry);
    // A failure is not kept: whoever asks next tries again.
    if (!known || entry.state.state === "error") launch(entry, resource);
    entry.holders += 1;
    let held = true;
    const release = () => {
      if (!held) return;
      held = false;
      entry.holders -= 1;
      if (entry.holders > 0) return;
      if (entry.state.state === "ready") {
        trim();
        return;
      }
      entry.stop.abort();
      if (entries.get(key) === entry) entries.delete(key);
    };
    return { entry, release };
  }

  return {
    /**
     * Load `resource`, unless it is loaded or loading already, and call `onChange` whenever its
     * state changes. Call the function this returns when the resource is no longer shown.
     */
    watch<T>(resource: Resource<T>, onChange: () => void): () => void {
      const { entry, release } = hold(resource);
      entry.listeners.add(onChange);
      return () => {
        entry.listeners.delete(onChange);
        release();
      };
    },

    /** The state of `resource` now. Reading does not start a load: `watch` does. */
    read<T>(resource: Resource<T>): Loaded<T> {
      // The key says what an entry holds, so this is the state of that resource's load.
      return (entries.get(resource.key)?.state ?? LOADING) as Loaded<T>;
    },

    /** Load a resource that failed once more, for those who are watching it. */
    retry<T>(resource: Resource<T>): void {
      const entry = entries.get(resource.key);
      if (entry?.state.state === "error") launch(entry, resource);
    },

    /** Stop every load and forget every result, for when the server is another one. */
    clear(): void {
      for (const entry of entries.values()) entry.stop.abort();
      entries.clear();
    },
  };
}
