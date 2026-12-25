import { type RefObject, useEffect, useRef, useState } from "react";
import { useApp } from "../../state/app";
import type { Loaded, Resource } from "../../state/loader";
import { useRewind } from "../../state/rewind";
import { useResource } from "../../state/useResource";

type AppState = ReturnType<typeof useApp.getState>;

/**
 * A value worked out from the store. It keeps its identity for as long as it stays equal by
 * value, so the panel is not drawn again for every event of a run that changes no file.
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

/**
 * `useResource`, except that while the next resource loads, what the one before it gave stays.
 * The point shown can move step by step: the panel then goes from one point's files to the
 * next's without an empty moment in between. `of` is the tag that was passed with the resource
 * whose result this is, for what has to be read together with it.
 */
export function useSettled<T, Tag>(
  resource: Resource<T> | null,
  tag: Tag,
): { result: Loaded<T> | null; of: Tag } {
  const now = useResource(resource);
  const [settled, setSettled] = useState({ result: now, of: tag });
  const loading = now?.state === "loading";
  if (!loading && now !== settled.result) setSettled({ result: now, of: tag });
  return loading && settled.result?.state === "ready" ? settled : { result: now, of: tag };
}

/**
 * Focus for a panel that opens beside what the user was doing. When it was opened from the
 * keyboard the focus moves into it, to the element marked `data-autofocus`, except when it only
 * came along with a view that is rewound: the user is on the line then, and stays there. When it
 * closes while it has the focus, the focus goes back to what opened it.
 */
export function usePanelFocus(panel: RefObject<HTMLElement | null>): void {
  const opener = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const focused = document.activeElement;
    // An effect that runs again (React's strict mode) finds the focus already inside.
    if (focused instanceof HTMLElement && !panel.current?.contains(focused)) {
      opener.current = focused;
      if (focused.matches(":focus-visible") && !useRewind.getState().broughtFiles) {
        panel.current?.querySelector<HTMLElement>("[data-autofocus]")?.focus();
      }
    }
    return () => {
      // The panel is gone from the page by now, and the focus with it if it was inside.
      if (document.activeElement === document.body && opener.current?.isConnected) {
        opener.current.focus();
      }
    };
  }, [panel]);
}
