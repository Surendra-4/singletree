import type { ReactNode } from "react";

/**
 * What a call printed or a note said, in the code font. A long one scrolls inside itself, so
 * it takes the focus for the keyboard to scroll it. `wrap` is for prose, which has no lines of
 * its own to keep.
 */
export function DetailBlock({ wrap, children }: { wrap?: boolean; children: ReactNode }) {
  return (
    // biome-ignore lint/a11y/noNoninteractiveTabindex: a block that scrolls takes focus so the keyboard can scroll it
    <div className={wrap ? "detail wrap" : "detail"} tabIndex={0}>
      {children}
    </div>
  );
}
