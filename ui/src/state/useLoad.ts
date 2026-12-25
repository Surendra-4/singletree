import { useCallback, useEffect, useState } from "react";
import { describeError } from "../api/client";

export type Loaded<T> =
  | { state: "idle" }
  | { state: "loading" }
  | { state: "ready"; data: T }
  | { state: "error"; message: string; retry: () => void };

// Snapshots never change, so anything read from one is kept for the life of the page.
const cache = new Map<string, unknown>();
const CACHE_LIMIT = 200;

/**
 * Load `key` with `load`, and again whenever the key changes. A null key loads nothing.
 * Results are kept by key, so pass `cacheable: false` for data that can change under one key.
 */
export function useLoad<T>(
  key: string | null,
  load: () => Promise<T>,
  cacheable = true,
): Loaded<T> {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ key: string; value: Loaded<T> } | null>(null);
  const retry = useCallback(() => {
    setResult(null);
    setAttempt((n) => n + 1);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `load` is a fresh closure each render; the key names what it loads
  useEffect(() => {
    if (key === null) return;
    if (cacheable && cache.has(key)) return;
    let stale = false;
    load().then(
      (data) => {
        if (cacheable) {
          if (cache.size >= CACHE_LIMIT) cache.delete(cache.keys().next().value ?? "");
          cache.set(key, data);
        }
        if (!stale) setResult({ key, value: { state: "ready", data } });
      },
      (error) => {
        if (!stale)
          setResult({ key, value: { state: "error", message: describeError(error), retry } });
      },
    );
    return () => {
      stale = true;
    };
  }, [key, attempt, cacheable]);

  if (key === null) return { state: "idle" };
  if (cacheable && cache.has(key)) return { state: "ready", data: cache.get(key) as T };
  if (result?.key === key) return result.value;
  return { state: "loading" };
}
