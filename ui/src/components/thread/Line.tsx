// The marks on the line that runs down the left of the conversation: a node for each message,
// a tick for each call of an agent block, and the row that says where a rewound view stands.
// Where the line is drawn, and that it is not drawn on a phone, is in line.css, which the thread
// loads after its own styles.

import { type KeyboardEvent, memo, type RefObject, useLayoutEffect, useRef, useState } from "react";
import { firstWords } from "../../format";
import { useRewind } from "../../state/rewind";
import type { Entry, ToolEntry } from "../../state/thread";
import { stepTo } from "../files/keys";
import { Ring } from "../Ring";
import { labelled } from "./MarkLabel";
import { callMark, tickName, tickNote, tickParts } from "./words";

/** From this many calls on, the ticks of a block stand closer together. */
const DENSE_FROM = 21;

/** A call the log has closed: it went through, failed, or never ran. An open one has no tick yet. */
export const isClosedCall = (entry: Entry): entry is ToolEntry =>
  entry.kind === "tool" &&
  entry.outcome !== "proposed" &&
  entry.outcome !== "waiting" &&
  entry.outcome !== "running";

/** Only a call the workspace was recorded after is a point the files can go back to. */
const isPoint = (entry: Entry): entry is ToolEntry & { afterSeq: number } =>
  entry.kind === "tool" && entry.recorded === true && entry.afterSeq !== null;

/**
 * The one tick that the Tab key stops at, of a stack or of a work list that is unfolded: the one
 * last focused, else the one the view is rewound to, else the first. The arrows reach the others.
 */
export function useTickStop(entries: readonly Entry[], here: number | null) {
  const [last, setLast] = useState<string | null>(null);
  const points = entries.filter(isPoint);
  const stop =
    points.find((point) => point.key === last) ??
    points.find((point) => point.afterSeq === here) ??
    points[0];
  return { stop: stop?.key, onFocused: setLast };
}

/** The arrow keys go along the ticks of a block: over both of its stacks, or down its list. */
function moveAlong(event: KeyboardEvent<HTMLButtonElement>) {
  const tick = event.currentTarget;
  const around = tick.closest(".steps, .agent");
  if (!around) return;
  const inList = around.matches(".steps");
  const ticks = [
    ...around.querySelectorAll<HTMLElement>(inList ? "button.tick" : ".ticks > button"),
  ];
  const to = stepTo(event.key, ticks.indexOf(tick), ticks.length);
  if (to === null) return;
  event.preventDefault();
  ticks[to]?.focus();
}

/** The tick whose button is leaving the page with the focus on it, until the commit is over. */
let leaving: string | null = null;

/**
 * When the point of a rewound view passes a tick, the tick changes from one stack of its block to
 * the other and is a new button there. The focus goes along.
 */
function useKeptFocus(button: RefObject<HTMLButtonElement | null>, key: string) {
  useLayoutEffect(() => {
    const element = button.current;
    if (leaving === key) element?.focus({ preventScroll: true });
    return () => {
      if (element === null || element !== document.activeElement) return;
      leaving = key;
      queueMicrotask(() => {
        leaving = null;
      });
    };
  }, [button, key]);
}

/**
 * The tick of one call. `here` marks the call whose end the view is rewound to. It stands in
 * the stack of its block, and level with its own line in a work list that is unfolded.
 */
export function Tick({
  entry,
  here,
  stop,
  onFocused,
}: {
  entry: ToolEntry;
  here: boolean;
  /** The Tab key stops at this tick: see `useTickStop`. */
  stop: boolean;
  onFocused: (key: string) => void;
}) {
  const to = useRewind((s) => s.to);
  const button = useRef<HTMLButtonElement>(null);
  useKeptFocus(button, entry.key);
  const point = isPoint(entry);
  const label = labelled(tickParts(entry), point && !here, tickNote(entry));
  const failed = callMark(entry)?.tone === "bad" || undefined;
  if (!point) return <span className="tick" data-failed={failed} aria-hidden="true" {...label} />;
  return (
    <button
      ref={button}
      type="button"
      className="tick"
      data-recorded=""
      data-failed={failed}
      tabIndex={stop ? 0 : -1}
      aria-label={tickName(entry)}
      aria-current={here || undefined}
      {...label}
      onFocus={(event) => {
        label.onFocus(event);
        onFocused(entry.key);
      }}
      onKeyDown={moveAlong}
      onClick={() => to(entry.afterSeq)}
    />
  );
}

/** The ticks of some calls of one block, oldest first. `of` is how many calls the block has. */
export const Ticks = memo(function Ticks({
  calls,
  of,
  here,
  future,
}: {
  calls: readonly ToolEntry[];
  of: number;
  /** The view is rewound to a point before these calls, in the middle of their block. */
  future?: boolean;
  /** The event the view is rewound to, if it is the end of one of these calls. */
  here: number | null;
}) {
  const { stop, onFocused } = useTickStop(calls, here);
  if (calls.length === 0) return null;
  const toolbar = {
    role: "toolbar",
    "aria-orientation": "vertical",
    "aria-label": "Steps to rewind to",
  } as const;
  return (
    <div
      className="ticks"
      data-dense={of >= DENSE_FROM || undefined}
      data-future={future || undefined}
      {...(stop === undefined ? {} : toolbar)}
    >
      {calls.map((entry) => (
        <Tick
          key={entry.key}
          entry={entry}
          here={here !== null && entry.afterSeq === here}
          stop={entry.key === stop}
          onFocused={onFocused}
        />
      ))}
    </div>
  );
});

/**
 * The node of a message. It rewinds to `seq`, the point before the message, when there is one.
 * `here`: the view is at that point.
 */
export function Node({ seq, text, here }: { seq: number | null; text: string; here: boolean }) {
  const to = useRewind((s) => s.to);
  if (seq === null) return <span className="node" aria-hidden="true" />;
  const words = firstWords(text);
  return (
    <button
      type="button"
      className="node"
      aria-label={`Rewind to before this message: ${words}`}
      {...labelled([{ text: words, code: false }], !here)}
      onClick={() => to(seq)}
    />
  );
}

/**
 * What a row of the thread is followed by: a block, one that is at work, or the row that marks
 * where a rewound view stands. The row draws the line down to it, over a gap that depends on it.
 */
export type Next = "user" | "agent" | "work" | "fork" | "notes" | "here";

/** Where a rewound view stands: the ring, and under it what had not happened yet. */
export function Here({ next }: { next?: Next | undefined }) {
  return (
    <p className="here" data-next={next}>
      <Ring state="idle" large />
      You are here. What follows has not happened at this point.
    </p>
  );
}
