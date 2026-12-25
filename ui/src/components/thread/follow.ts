// Keeps the newest output in view for a reader who is at the end, and leaves a reader who is
// anywhere else exactly where they are.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

/** How close to the end still counts as being there. */
const NEAR = 24;

const atEnd = (element: HTMLElement) =>
  element.scrollHeight - element.scrollTop - element.clientHeight < NEAR;

export function useFollow(output: unknown) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  /** The reader is at the end and stays there as it moves. */
  const following = useRef(true);
  const lastTop = useRef(0);
  const [away, setAway] = useState(false);

  const toEnd = useCallback(() => {
    const element = scroller.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
    lastTop.current = element.scrollTop;
  }, []);

  // New output is followed in the commit that shows it, so it never appears below the edge.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `output` is what the effect follows
  useLayoutEffect(() => {
    if (following.current) toEnd();
  }, [output, toEnd]);

  // Whatever else changes the height (a font arriving, a list unfolding) is seen here.
  useEffect(() => {
    const element = scroller.current;
    const column = content.current;
    if (!element || !column) return;
    let height = column.offsetHeight;
    const observer = new ResizeObserver(() => {
      const grew = column.offsetHeight > height;
      height = column.offsetHeight;
      if (following.current) toEnd();
      // Growing is what an opened list does, and that must not pull the reader along.
      else if (!grew && atEnd(element)) following.current = true;
      setAway(!following.current && !atEnd(element));
    });
    observer.observe(column);
    return () => observer.disconnect();
  }, [toEnd]);

  const onScroll = useCallback(() => {
    const element = scroller.current;
    if (!element) return;
    // Only a move up by the reader lets go. Growth below does not move the scroll position.
    if (atEnd(element)) following.current = true;
    else if (element.scrollTop < lastTop.current - 1) following.current = false;
    lastTop.current = element.scrollTop;
    setAway(!following.current);
  }, []);

  /** The reader opened something to read it: from here on it must stay where it is. */
  const release = useCallback(() => {
    following.current = false;
  }, []);

  const jump = useCallback(() => {
    following.current = true;
    setAway(false);
    toEnd();
  }, [toEnd]);

  return { scroller, content, away, onScroll, release, jump };
}
