// The conversation of the open session: bubbles and agent blocks in one centered column that
// follows new output for a reader who is at the end.

import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useApp } from "../../state/app";
import { relationOf, useRewind } from "../../state/rewind";
import { buildThread, type ForkBlock } from "../../state/thread";
import { emptyTranscript, statusOf } from "../../state/transcript";
import { Icon } from "../Icon";
import { Ring } from "../Ring";
import { AgentTurn } from "./AgentTurn";
import { ThreadProvider } from "./context";
import { useFollow } from "./follow";
import { Here, type Next } from "./Line";
import { MarkLabel } from "./MarkLabel";
import { UserBubble } from "./UserBubble";
import { statusRing } from "./words";
import "./thread.css";
// After the thread's own styles: where the line is drawn it moves the left edge of a block.
import "./line.css";

const NOTHING_SENT: never[] = [];

/** How many blocks a session opens with, and how many older ones each later pass adds. */
const DRAWN_FIRST = 30;
const DRAWN_NEXT = 40;

/**
 * How many of the oldest blocks are not drawn yet. A long session shows its newest blocks at
 * once and fills in the older ones a few at a time, so opening it does not wait for all of it.
 * A block that is drawn stays drawn.
 */
function useHeldBack(blocks: number): number {
  const first = useRef<number | null>(null);
  if (first.current === null && blocks > 0) first.current = Math.max(0, blocks - DRAWN_FIRST);
  const [added, setAdded] = useState(0);
  const held = Math.max(0, (first.current ?? 0) - added);
  useEffect(() => {
    if (held === 0) return;
    const timer = setTimeout(() => setAdded((before) => before + DRAWN_NEXT), 16);
    return () => clearTimeout(timer);
  }, [held]);
  return held;
}

/**
 * The ring that marks where the view stands: at the end of the line, in the block that is at
 * work, or at the point the view is rewound to. One of them is drawn at a time.
 */
const PLACE = ".now > .ring, .here > .ring, .agent[data-at-work] :is(.status, .pen) > .ring";

/** Where the ring is on the screen. Null when it is not drawn, as at the end on a phone. */
const topOf = (ring: Element | null | undefined) => ring?.getClientRects()[0]?.top ?? null;

/**
 * Keeps the reader with the view as it moves between now and an earlier point: the point is
 * brought into view and the thread stops following the end, or goes back to the end and follows
 * again. The ring travels to its new place from where it was, unless nothing may move.
 */
function usePlace(
  scroller: RefObject<HTMLDivElement | null>,
  at: number | null,
  rewound: () => void,
  returned: () => void,
) {
  const shown = useRef(at);
  const from = useRef<number | null>(null);

  // Where the ring is before it moves: read as the store changes, ahead of the render.
  useEffect(
    () =>
      useRewind.subscribe((state, before) => {
        if (state.at === before.at) return;
        from.current = topOf(scroller.current?.querySelector(PLACE));
      }),
    [scroller],
  );

  useLayoutEffect(() => {
    const pane = scroller.current;
    if (!pane || shown.current === at) return;
    shown.current = at;
    if (at === null) returned();
    else {
      rewound();
      pane.querySelector(".here")?.scrollIntoView({ block: "nearest" });
    }
    const ring = pane.querySelector(PLACE);
    const start = from.current;
    const end = topOf(ring);
    from.current = null;
    if (!ring || start === null || end === null) return;
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const reach = pane.clientHeight;
    const by = Math.max(-reach, Math.min(reach, start - end));
    if (by === 0) return;
    ring.animate([{ transform: `translateY(${by}px)` }, { transform: "none" }], {
      duration: 260,
      easing: getComputedStyle(pane).getPropertyValue("--ease").trim(),
    });
  }, [scroller, at, rewound, returned]);
}

function ForkMark({ block, future }: { block: ForkBlock; future: boolean }) {
  const title = useApp((s) => s.sessions.find((session) => session.id === block.parentId)?.title);
  return (
    <p
      className="fork-mark"
      data-future={future || undefined}
      data-seq-start={block.atSeq}
      data-seq-end={block.atSeq}
    >
      <Icon name="fork" size={14} />
      <span>
        Forked from{" "}
        <a className="link" href={`#/s/${encodeURIComponent(block.parentId)}`}>
          {title || "another session"}
        </a>{" "}
        at this point
      </span>
    </p>
  );
}

function Conversation({ sessionId }: { sessionId: string }) {
  const transcript = useApp((s) => s.open?.transcript ?? emptyTranscript);
  const outbox = useApp((s) => s.open?.outbox ?? NOTHING_SENT);
  const blocks = useMemo(() => buildThread(transcript, outbox), [transcript, outbox]);
  const { scroller, content, away, onScroll, opened, jump } = useFollow(blocks);
  const context = useMemo(() => ({ sessionId, opened }), [sessionId, opened]);
  const runOpen = transcript.run !== null;
  const newest = blocks.findLast((block) => block.kind === "agent");
  const held = useHeldBack(blocks.length);

  // The view may be rewound to an earlier point. A block lies before it, after it, or around
  // it: the row that says "you are here" goes in front of the first block after the point,
  // unless the point is inside a block, which then draws the row itself.
  const at = useRewind((s) => s.at);
  const relations = useMemo(
    () => (at === null ? null : blocks.map((block) => relationOf(block, at))),
    [blocks, at],
  );
  const firstAfter = relations?.indexOf("future") ?? -1;
  const hereAt =
    relations === null || relations.includes("split")
      ? null
      : firstAfter === -1
        ? blocks.length
        : firstAfter;
  const stopFollowing = useCallback(() => opened(null), [opened]);
  usePlace(scroller, at, stopFollowing, jump);

  // At the end of the line sits the ring. While a block is at work the ring is the one in its
  // status line, so this one is drawn for every other state the session can be in.
  const doing = newest?.kind === "agent" ? newest.status : null;
  const status = statusOf(transcript);

  // What the block at `index` is, to the row above it.
  const nextAt = (index: number): Next | undefined => {
    const block = blocks[index];
    return block?.kind === "agent" && block.status !== null && at === null ? "work" : block?.kind;
  };

  const rows: ReactNode[] = [];
  for (const [index, block] of blocks.entries()) {
    if (index === hereAt) rows.push(<Here key="here" next={nextAt(index)} />);
    const next = index + 1 === hereAt ? "here" : nextAt(index + 1);
    const relation = relations?.[index] ?? "past";
    const future = relation === "future";
    if (index < held) rows.push(<div key={block.key} className="held" />);
    else if (block.kind === "fork") {
      rows.push(<ForkMark key={block.key} block={block} future={future} />);
    } else if (block.kind === "agent") {
      rows.push(
        <AgentTurn
          key={block.key}
          block={block}
          next={next}
          last={block === newest}
          atNow={at === null}
          future={future}
          hereSeq={relation === "split" ? at : null}
        />,
      );
    } else {
      const queued = block.state === "queued" && runOpen;
      rows.push(
        <UserBubble key={block.key} block={block} next={next} runOpen={queued} future={future} />,
      );
    }
  }
  if (hereAt === blocks.length) rows.push(<Here key="here" />);

  return (
    <ThreadProvider value={context}>
      <div className="thread-pane">
        <div
          ref={scroller}
          className="scroll"
          role="log"
          aria-live="off"
          aria-label="Conversation"
          // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling region must be reachable from the keyboard
          tabIndex={0}
          onScroll={onScroll}
        >
          <div
            ref={content}
            className="thread"
            data-line={doing && at === null ? statusRing(doing) : undefined}
          >
            {rows}
            {blocks.length === 0 && transcript.lastSeq > 0 && (
              <p className="thread-empty">Nothing has been said in this session yet.</p>
            )}
            {blocks.length > 0 && at === null && doing === null && (
              <div className="now">
                <Ring
                  state={status === "idle" ? "idle" : status === "waiting" ? "waiting" : "live"}
                  large
                />
              </div>
            )}
          </div>
        </div>
        <MarkLabel scroller={scroller} content={content} />
        {/* A view that is rewound has its own way back to the end: the bar in the dock. */}
        {away && at === null && (
          <button
            type="button"
            className="jump"
            aria-label="Jump to latest"
            title="Jump to latest"
            onClick={jump}
          >
            <Icon name="down" />
          </button>
        )}
      </div>
    </ThreadProvider>
  );
}

/**
 * The conversation once its history is here. A session is opened by replaying its log, which
 * comes oldest first and for a long one in many pieces. Drawing each piece as it comes would
 * draw the whole of it on the way to its end: the thread waits for the log as it stood when the
 * session was opened and then starts from the newest blocks.
 */
function Replayed({ sessionId }: { sessionId: string }) {
  const replayed = useApp((s) => s.open !== null && s.open.transcript.lastSeq >= s.open.historyEnd);
  const failed = useApp((s) => s.open?.stream.phase === "failed");
  const [shown, setShown] = useState(replayed);
  if (replayed && !shown) setShown(true);
  if (shown) return <Conversation sessionId={sessionId} />;
  return (
    <div className="thread-pane" aria-busy={!failed}>
      {/* Said only when the wait is long enough to be one. A stream that failed says why in the dock. */}
      {!failed && (
        <p className="thread-empty late" role="status">
          Loading the session
        </p>
      )}
    </div>
  );
}

/** The conversation of the open session. */
export function Thread() {
  const sessionId = useApp((s) => s.open?.id);
  return sessionId === undefined ? null : <Replayed key={sessionId} sessionId={sessionId} />;
}
