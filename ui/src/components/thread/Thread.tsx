// The conversation of the open session: bubbles and agent blocks in one centered column that
// follows new output for a reader who is at the end.

import {
  type ReactNode,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useApp } from "../../state/app";
import { attemptsIn } from "../../state/family";
import { relationOf, useRewind } from "../../state/rewind";
import { type Block, buildThread, type ForkBlock } from "../../state/thread";
import { emptyTranscript, statusOf, type Transcript } from "../../state/transcript";
import { useFamily } from "../../state/useFamily";
import { Icon } from "../Icon";
import { Ring } from "../Ring";
import { AgentTurn } from "./AgentTurn";
import { ThreadProvider } from "./context";
import { useFollow } from "./follow";
import { Here, type Next } from "./Line";
import { MarkLabel } from "./MarkLabel";
import { ShownNotes } from "./ShownNotes";
import { UserBubble } from "./UserBubble";
import { statusRing } from "./words";
import "./thread.css";
// After the thread's own styles: where the line is drawn it moves the left edge of a block.
import "./line.css";

const NOTHING_SENT: never[] = [];

/** How many blocks a session opens with, and how many more each later pass adds. */
const DRAWN_FIRST = 30;
const DRAWN_NEXT = 40;

/**
 * Which blocks are drawn. A long session shows the blocks at its end at once, or the ones around
 * the block `landing` that it opens at, and fills in the others a few at a time, so opening it does
 * not wait for all of it. A block that is drawn stays drawn.
 */
function useDrawn(blocks: number, landing: number): (index: number) => boolean {
  const opened = useRef<number | null>(null);
  if (opened.current === null && blocks > 0) opened.current = blocks;
  const [added, setAdded] = useState(0);
  const count = opened.current ?? 0;
  const from = (landing === -1 ? count : landing) - DRAWN_FIRST - added;
  const to = (landing === -1 ? count : landing) + DRAWN_FIRST + added;
  const filling = from > 0 || to < count;
  useEffect(() => {
    if (!filling) return;
    const timer = setTimeout(() => setAdded(added + DRAWN_NEXT), 16);
    return () => clearTimeout(timer);
  }, [filling, added]);
  return (index) => index >= from && (index < to || index >= count);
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
  goTo: (row: HTMLElement | null) => void,
  jump: () => void,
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
    if (at === null) jump();
    else goTo(pane.querySelector<HTMLElement>(".here"));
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
  }, [scroller, at, goTo, jump]);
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

/** The event before a message. One that is on its way is going to be the next in the log. */
function eventBefore(block: Block, { run, lastSeq }: Transcript): number | null {
  if (block.kind !== "user") return null;
  return block.seq === null && run === null ? lastSeq : block.editSeq;
}

function Conversation({ sessionId }: { sessionId: string }) {
  const transcript = useApp((s) => s.open?.transcript ?? emptyTranscript);
  const outbox = useApp((s) => s.open?.outbox ?? NOTHING_SENT);
  const family = useFamily();
  const attempts = useMemo(() => attemptsIn(family, sessionId), [family, sessionId]);
  const built = useMemo(() => buildThread(transcript, outbox), [transcript, outbox]);
  const blocks = useMemo(() => {
    // Where the first message of a fork has other attempts, the switcher under it leads to them,
    // and the mark that says where the session was forked would say it once more.
    const switched = (seq: number) =>
      attempts.has(seq) && built.some((block) => eventBefore(block, transcript) === seq);
    return built.filter((block) => block.kind !== "fork" || !switched(block.atSeq));
  }, [built, transcript, attempts]);

  const [landing] = useState(() => useApp.getState().open?.landing ?? null);
  const landedOn = landing
    ? blocks.findIndex((block) => eventBefore(block, transcript) === landing.seq)
    : -1;
  const at = useRewind((s) => s.at);
  const { scroller, content, away, onScroll, onWheel, opened, goTo, jump } = useFollow(
    built,
    at === null,
    outbox.length,
    landing && landedOn !== -1
      ? { mark: `.thread > :nth-child(${landedOn + 1})`, bottom: landing.bottom }
      : null,
  );
  const context = useMemo(() => ({ sessionId, opened }), [sessionId, opened]);
  const runOpen = transcript.run !== null;
  const newest = blocks.findLast((block) => block.kind === "agent");
  const drawn = useDrawn(blocks.length, landedOn);

  // The view may be rewound to an earlier point. A block lies before it, after it, or around
  // it: the row that says "you are here" goes in front of the first block after the point,
  // unless the point is inside a block, which then draws the row itself.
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
  usePlace(scroller, at, goTo, jump);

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
    if (!drawn(index)) rows.push(<div key={block.key} className="held" />);
    else if (block.kind === "fork") {
      rows.push(<ForkMark key={block.key} block={block} future={future} />);
    } else if (block.kind === "notes") {
      rows.push(<ShownNotes key={block.key} block={block} future={future} />);
    } else if (block.kind === "agent") {
      const asked = blocks[index - 1];
      rows.push(
        <AgentTurn
          key={block.key}
          block={block}
          asked={asked?.kind === "user" ? asked : null}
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
        <UserBubble
          key={block.key}
          block={block}
          next={next}
          runOpen={queued}
          future={future}
          here={at !== null && block.editSeq === at}
          attempts={attempts.get(eventBefore(block, transcript) ?? -1) ?? null}
        />,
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
          onWheel={onWheel}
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
