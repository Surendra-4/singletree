// The label of a mark on the line: in a few words what the mark stands for, and that a press on it
// rewinds the view. It is there as soon as the pointer or the keyboard is on the mark. The thread
// has one label and draws it over the pane: inside a block it would be cut off at the block's
// edge.

import {
  type FocusEvent,
  type PointerEvent,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { create } from "zustand";
import { useRewind } from "../../state/rewind";
import type { Part } from "../../state/thread";
import { Worded } from "./Worded";

/** How long the label stays after the pointer has left its mark: enough to go over to the label. */
const LEAVE_MS = 120;
/** The room between the label and its mark beside it, and above or under it. */
const BESIDE = 10;
const APART = 4;
/** The least room to the pane's edge. At the top the label may reach over the bar's empty foot. */
const EDGE = 8;
const TOP = -12;
/** With less room than this on the left of the line, the label stands above its mark. */
const ROOM = 160;
const WIDEST = 360;

interface Label {
  mark: Element;
  parts: readonly Part[];
  /** What the words end with, in brackets. A label too long for its room is cut before it. */
  note: string;
  /** A press on the mark rewinds the view. */
  rewinds: boolean;
}

const useLabel = create<{ label: Label | null }>()(() => ({ label: null }));

let leaving: ReturnType<typeof setTimeout> | undefined;

function show(label: Label | null) {
  clearTimeout(leaving);
  useLabel.setState({ label });
}

const hide = () => show(null);
const stay = () => clearTimeout(leaving);

function leave() {
  clearTimeout(leaving);
  leaving = setTimeout(hide, LEAVE_MS);
}

/** What a mark is given to have its label. */
export const labelled = (parts: readonly Part[], rewinds: boolean, note = "") => ({
  onPointerEnter: (event: PointerEvent<HTMLElement>) =>
    show({ mark: event.currentTarget, parts, note, rewinds }),
  onPointerLeave: leave,
  onFocus: (event: FocusEvent<HTMLElement>) => {
    if (event.currentTarget.matches(":focus-visible")) {
      show({ mark: event.currentTarget, parts, note, rewinds });
    }
  },
  onBlur: hide,
});

/**
 * Puts the label where it covers nothing of what its mark stands for, which is on the right of
 * the line: on the left of the line when the pane has the room, and otherwise above the message
 * or the stack of ticks the mark is in, or under the mark when there is no room above either.
 */
function place(box: HTMLElement, mark: Element, pane: Element) {
  const around = pane.getBoundingClientRect();
  const at = mark.getBoundingClientRect();
  if (at.bottom <= around.top || at.top >= around.bottom) return hide();
  const line = at.left - around.left;
  const room = line - BESIDE - EDGE;
  const beside = room >= ROOM;
  const left = Math.max(EDGE, line - BESIDE);
  box.dataset.side = beside ? "left" : "above";
  box.style.maxWidth = `${Math.min(WIDEST, beside ? room : around.width - left - EDGE)}px`;
  // Words that do not fit are cut before what they end with in brackets, not in it: see line.css.
  // A few px of height are rounding, a cut line is a whole line.
  box.removeAttribute("data-cut");
  const what = box.querySelector(".what");
  if (what && box.querySelector(".kept")) {
    const cut = what.scrollWidth > what.clientWidth || what.scrollHeight > what.clientHeight + 4;
    box.toggleAttribute("data-cut", cut);
  }

  const { offsetWidth: width, offsetHeight: height } = box;
  let top: number;
  if (beside) top = (at.top + at.bottom - height) / 2 - around.top;
  else {
    const stands = mark.closest(".user, .ticks") ?? mark;
    top = Math.max(TOP, stands.getBoundingClientRect().top - around.top - height - APART);
    if (top + height > at.top - around.top) top = at.bottom - around.top + APART;
  }
  box.style.left = `${beside ? line - BESIDE - width : left}px`;
  box.style.top = `${Math.max(TOP, Math.min(top, around.height - height))}px`;
}

/** The label of whichever mark the pointer or the keyboard is on. */
export function MarkLabel({
  scroller,
  content,
}: {
  scroller: RefObject<HTMLElement | null>;
  content: RefObject<HTMLElement | null>;
}) {
  const label = useLabel((s) => s.label);
  const at = useRewind((s) => s.at);
  const box = useRef<HTMLDivElement>(null);

  // A press has used the label up, and whatever else moves the view moves the marks away from it.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `at` is what the effect follows
  useLayoutEffect(hide, [at]);
  useEffect(() => hide, []);

  // It is placed as soon as it is drawn, and again when the pane scrolls or changes its size.
  useLayoutEffect(() => {
    const element = box.current;
    const pane = scroller.current;
    if (!label || !element || !pane || !content.current) return;
    const follow = () => place(element, label.mark, pane);
    follow();
    const observer = new ResizeObserver(follow);
    observer.observe(pane);
    observer.observe(content.current);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") hide();
    };
    pane.addEventListener("scroll", follow);
    window.addEventListener("keydown", onKey);
    return () => {
      observer.disconnect();
      pane.removeEventListener("scroll", follow);
      window.removeEventListener("keydown", onKey);
    };
  }, [label, scroller, content]);

  if (!label) return null;
  return (
    <div
      ref={box}
      className="mark-label"
      role="tooltip"
      onPointerEnter={stay}
      onPointerLeave={leave}
    >
      <span className="what">
        <span>
          <Worded parts={label.parts} />
        </span>
        {label.note && <span className="kept">{label.note}</span>}
      </span>
      {label.rewinds && <span className="act">Rewind to here</span>}
    </div>
  );
}
