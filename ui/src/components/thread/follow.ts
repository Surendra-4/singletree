// Keeps the newest output in view for a reader who is at the end, and leaves a reader who is
// anywhere else, or in a view that is rewound, exactly where they are. A reader who has come from
// another attempt at a message finds that message where it was.

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type WheelEvent } from "react";

/** How close to the end still counts as being there. */
const NEAR = 24;
/** How long what the reader opened is kept in view: a little longer than it takes to unfold. */
const UNFOLD_MS = 500;

const fromEnd = (element: HTMLElement) =>
  element.scrollHeight - element.scrollTop - element.clientHeight;
const atEnd = (element: HTMLElement) => fromEnd(element) < NEAR;

/**
 * `atNow`: the view is not rewound, so being at the end is being where the output arrives.
 * `sent` counts the messages on their way from here. `landing`: the thread opens with the block
 * `mark` selects ending `bottom` px under the pane's top edge, and not at its end.
 */
export function useFollow(
  output: unknown,
  atNow: boolean,
  sent: number,
  landing: { mark: string; bottom: number } | null,
) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  /** The reader is at the end and stays there as it moves. */
  const following = useRef(true);
  const mayFollow = useRef(atNow);
  mayFollow.current = atNow;
  const lastTop = useRef(0);
  /** What the reader opened or went to last, and until when its end is kept clear of the dock. */
  const unfolding = useRef<{ block: HTMLElement; until: number } | null>(null);
  /** The block the reader landed on. It stays where it is until the reader moves on. */
  const landed = useRef<{ block: Element; bottom: number } | null>(null);
  /** What a thread that ends too early for that is given under its end, in px. */
  const spare = useRef(0);
  /** The reader moved away from the end, or output arrived below a reader who is not there. */
  const [away, setAway] = useState(false);

  /** Leaves as much room under the thread as it takes to be scrolled to `top`, up to `most`. */
  const makeRoom = useCallback((top: number, most: number) => {
    const element = scroller.current;
    const column = content.current;
    if (!element || !column) return;
    const missing = top + element.clientHeight - column.offsetHeight;
    spare.current = Math.max(0, Math.min(most, missing));
    element.style.paddingBottom = `${spare.current}px`;
  }, []);

  const toEnd = useCallback(() => {
    const element = scroller.current;
    if (!element) return;
    makeRoom(0, 0);
    element.scrollTop = element.scrollHeight;
    lastTop.current = element.scrollTop;
  }, [makeRoom]);

  const stay = useCallback(() => {
    const element = scroller.current;
    if (!element || !landed.current) return;
    const { block, bottom } = landed.current;
    const now = block.getBoundingClientRect().bottom - element.getBoundingClientRect().top;
    const top = Math.max(0, element.scrollTop + now - bottom);
    makeRoom(top, Number.POSITIVE_INFINITY);
    element.scrollTop = top;
    lastTop.current = element.scrollTop;
    setAway(!atEnd(element));
  }, [makeRoom]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: a thread lands once, as it opens
  useLayoutEffect(() => {
    const block = landing && content.current?.querySelector(landing.mark);
    if (!block) return;
    following.current = false;
    landed.current = { block, bottom: landing.bottom };
  }, []);

  /** Scroll on until the end of `block` is clear of the dock, but never past its start. */
  const reveal = useCallback((block: HTMLElement) => {
    const element = scroller.current;
    if (!element) return;
    // The scroller's scroll padding is the room the pane's fade and the dock take. A block's
    // scroll margin is what it brings along under itself.
    const { scrollPaddingTop, scrollPaddingBottom } = getComputedStyle(element);
    const { scrollMarginBottom } = getComputedStyle(block);
    const pane = element.getBoundingClientRect();
    const box = block.getBoundingClientRect();
    const end = box.bottom + Number.parseFloat(scrollMarginBottom);
    const under = end - (pane.bottom - Number.parseFloat(scrollPaddingBottom));
    const room = box.top - (pane.top + Number.parseFloat(scrollPaddingTop));
    const by = Math.min(under, room);
    if (by > 0) {
      element.scrollTop += by;
      lastTop.current = element.scrollTop;
    }
  }, []);

  // New output is followed in the commit that shows it, so it never appears below the edge.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `output` is what the effect follows
  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    if (landed.current) stay();
    else if (following.current) toEnd();
    else if (!atEnd(element)) setAway(true);
  }, [output, toEnd, stay]);

  // Whatever else changes the height (a font arriving, a list unfolding) is seen here.
  useEffect(() => {
    const element = scroller.current;
    const column = content.current;
    if (!element || !column) return;
    let height = column.offsetHeight;
    const observer = new ResizeObserver(() => {
      const grew = column.offsetHeight > height;
      height = column.offsetHeight;
      const opened = unfolding.current;
      if (landed.current) {
        stay();
        return;
      }
      if (spare.current > 0) makeRoom(element.scrollTop, spare.current);
      if (following.current) toEnd();
      else if (opened !== null && performance.now() < opened.until) reveal(opened.block);
      // Growing is what an opened list does, and that must not pull the reader along.
      else if (!grew && spare.current === 0 && atEnd(element)) {
        following.current = mayFollow.current;
      }
      if (following.current || atEnd(element)) setAway(false);
    });
    observer.observe(column);
    return () => observer.disconnect();
  }, [toEnd, reveal, stay, makeRoom]);

  const onScroll = useCallback(() => {
    const element = scroller.current;
    if (!element) return;
    if (landed.current) {
      if (Math.abs(element.scrollTop - lastTop.current) <= 1) return;
      landed.current = null;
    }
    // The room under the end goes as the reader turns back from it.
    if (spare.current > 0) makeRoom(element.scrollTop, spare.current);
    if (element.scrollTop < lastTop.current && fromEnd(element) > 1) {
      // Only a move up by the reader lets go, and its first pixels do: many a browser starts a
      // scroll slowly. Growth below does not move the scroll position, and a thread that gets
      // shorter moves it to the very end.
      following.current = false;
      unfolding.current = null;
      setAway(!atEnd(element));
    } else if (atEnd(element)) {
      following.current = mayFollow.current && spare.current === 0;
      setAway(false);
    }
    lastTop.current = element.scrollTop;
  }, [makeRoom]);

  /** The wheel is heard before the scroll it starts, which following the output would undo. */
  const onWheel = useCallback((event: WheelEvent<HTMLDivElement>) => {
    const back = event.deltaY < 0 && !event.ctrlKey;
    if (back && event.currentTarget.scrollTop > 0) following.current = false;
  }, []);

  /**
   * The reader opened `block` to read it. From here on the thread stays where it is, except
   * that the end of the block comes up from under the dock while it unfolds. The room this
   * puts between the reader and the end is of their own making: it is not being away.
   */
  const opened = useCallback((block: HTMLElement | null) => {
    following.current = false;
    landed.current = null;
    unfolding.current = block && { block, until: performance.now() + UNFOLD_MS };
  }, []);

  /**
   * The reader went to `row`, somewhere in the thread. It is brought into view and stays there
   * until the reader moves on: the files that open beside the thread make its lines break anew,
   * which pushes the row down.
   */
  const goTo = useCallback((row: HTMLElement | null) => {
    following.current = false;
    landed.current = null;
    unfolding.current = row && { block: row, until: Number.POSITIVE_INFINITY };
    row?.scrollIntoView({ block: "nearest" });
    if (scroller.current) lastTop.current = scroller.current.scrollTop;
  }, []);

  const jump = useCallback(() => {
    following.current = true;
    landed.current = null;
    unfolding.current = null;
    setAway(false);
    toEnd();
  }, [toEnd]);

  // Whoever landed here and says something goes to the end with it.
  useLayoutEffect(() => {
    if (sent > 0 && landed.current) jump();
  }, [sent, jump]);

  return { scroller, content, away, onScroll, onWheel, opened, goTo, jump };
}
