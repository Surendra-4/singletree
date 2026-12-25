import { useVirtualizer } from "@tanstack/react-virtual";
import { type CSSProperties, Fragment, type ReactNode, useLayoutEffect, useRef } from "react";

/** The height of a line of code in px, as the stylesheet's `--code-line` sets it. */
export const LINE_HEIGHT = 20;

/**
 * The scrolling area for a diff or a file. Only the rows near the viewport are in the page, so
 * a change of thousands of lines scrolls like a short one. The area is as wide as the longest
 * line from the start: a row's tint reaches the end at any scroll position, and the width does
 * not change as rows come and go.
 */
export function Lines<Row>({
  label,
  rows,
  heightOf,
  numbers,
  columns,
  lastLine,
  children,
}: {
  label: string;
  rows: readonly Row[];
  /** A row's height in px. Left out, every row is one line high. */
  heightOf?: (row: Row) => number;
  /** How many number columns a row has: one for a file, two for a diff. */
  numbers: 1 | 2;
  /** The longest line in character cells. */
  columns: number;
  /** The highest line number, which sets the width of the number columns. */
  lastLine: number;
  children: (row: Row, index: number) => ReactNode;
}) {
  const scroller = useRef<HTMLElement>(null);
  const virtual = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: (index) => {
      const row = rows[index];
      return row !== undefined && heightOf ? heightOf(row) : LINE_HEIGHT;
    },
    paddingStart: 8,
    paddingEnd: 24,
    overscan: 20,
  });
  // The virtualizer keeps a height per position. Other rows can have other heights there.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the heights were taken from `rows`
  useLayoutEffect(() => virtual.measure(), [virtual, rows]);

  const items = virtual.getVirtualItems();
  const style = {
    "--numbers": numbers,
    "--digits": String(lastLine).length,
    "--columns": columns,
    paddingTop: items[0]?.start ?? 0,
    paddingBottom: virtual.getTotalSize() - (items.at(-1)?.end ?? 0),
  } as CSSProperties;

  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling area takes the focus so that the keyboard can scroll it
    <section ref={scroller} className="lines" aria-label={label} tabIndex={0}>
      <div className="lines-body" style={style}>
        {items.map((item) => {
          const row = rows[item.index];
          return row === undefined ? null : (
            <Fragment key={item.index}>{children(row, item.index)}</Fragment>
          );
        })}
      </div>
    </section>
  );
}
