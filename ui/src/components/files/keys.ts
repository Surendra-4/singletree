// Keyboard movement in the panel's lists: one tab stop per list, the arrows move inside it.

import { type KeyboardEvent, useRef, useState } from "react";

/** The row a key moves to from row `from` of `count`, or null when the key does not move. */
export function stepTo(key: string, from: number, count: number): number | null {
  if (count === 0) return null;
  if (key === "ArrowDown") return Math.min(from + 1, count - 1);
  if (key === "ArrowUp") return Math.max(from - 1, 0);
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}

/**
 * A list with one tab stop: the row last focused, else the selected one, else the first. Put
 * `list` on the element that holds the rows, and on each row `tabIndex(id)`, `row(id, index)`
 * and a key handler that calls `onKey`.
 */
export function useRoving<List extends HTMLElement>(
  ids: readonly string[],
  selected: string | null,
) {
  const list = useRef<List>(null);
  const [last, setLast] = useState<string | null>(null);
  const stop = [last, selected].find((id) => id !== null && ids.includes(id)) ?? ids[0];

  const focus = (index: number): void => {
    list.current?.querySelector<HTMLElement>(`[data-index="${index}"]`)?.focus();
  };

  return {
    list,
    focus,
    /** Moves the focus when the key is one that moves it. */
    onKey: (event: KeyboardEvent<HTMLElement>, index: number): void => {
      const to = stepTo(event.key, index, ids.length);
      if (to === null) return;
      event.preventDefault();
      focus(to);
    },
    /** A row's `tabIndex`: the list's one tab stop, or reachable by the arrows alone. */
    tabIndex: (id: string): 0 | -1 => (id === stop ? 0 : -1),
    row: (id: string, index: number) => ({
      "data-index": index,
      onFocus: () => setLast(id),
    }),
  };
}
