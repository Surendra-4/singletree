import { useRef } from "react";
import { useApp } from "./app";

type AppState = ReturnType<typeof useApp.getState>;

/**
 * A value worked out from the store. It keeps its identity for as long as it stays equal by
 * value, so what is drawn from it is not drawn again for an event that does not change it.
 */
export function useDerived<T>(select: (state: AppState) => T): T {
  const last = useRef<{ key: string; value: T } | null>(null);
  return useApp((state) => {
    const value = select(state);
    const key = JSON.stringify(value);
    if (last.current?.key === key) return last.current.value;
    last.current = { key, value };
    return value;
  });
}
