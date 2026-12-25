import { useCallback, useSyncExternalStore } from "react";
import { loader } from "./app";
import type { Loaded, Resource } from "./loader";

/**
 * The state of `resource`, which is loaded for as long as the component shows it and stopped
 * when the component turns to another one. Null loads nothing. `loader.retry(resource)` loads
 * one that failed again.
 */
export function useResource<T>(resource: Resource<T> | null): Loaded<T> | null {
  const key = resource?.key ?? null;
  // biome-ignore lint/correctness/useExhaustiveDependencies: `resource` is a new object each render; its key names what it loads
  const subscribe = useCallback(
    (onChange: () => void) => (resource ? loader.watch(resource, onChange) : () => undefined),
    [key],
  );
  return useSyncExternalStore(subscribe, () => (resource ? loader.read(resource) : null));
}
