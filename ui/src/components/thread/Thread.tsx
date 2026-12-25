// The conversation of the open session: bubbles and agent blocks in one centered column that
// follows new output for a reader who is at the end.

import { useEffect, useMemo, useRef, useState } from "react";
import { useApp } from "../../state/app";
import { buildThread, type ForkBlock } from "../../state/thread";
import { emptyTranscript } from "../../state/transcript";
import { Icon } from "../Icon";
import { AgentTurn } from "./AgentTurn";
import { ThreadProvider } from "./context";
import { useFollow } from "./follow";
import { UserBubble } from "./UserBubble";
import "./thread.css";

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

function ForkMark({ block }: { block: ForkBlock }) {
  const title = useApp((s) => s.sessions.find((session) => session.id === block.parentId)?.title);
  return (
    <p className="fork-mark" data-seq-start={block.atSeq} data-seq-end={block.atSeq}>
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
          <div ref={content} className="thread">
            {blocks.map((block, at) => {
              if (at < held) return <div key={block.key} className="held" />;
              if (block.kind === "fork") return <ForkMark key={block.key} block={block} />;
              if (block.kind === "agent") {
                return <AgentTurn key={block.key} block={block} last={block === newest} />;
              }
              const queued = block.state === "queued" && runOpen;
              return <UserBubble key={block.key} block={block} runOpen={queued} />;
            })}
            {blocks.length === 0 && transcript.lastSeq > 0 && (
              <p className="thread-empty">Nothing has been said in this session yet.</p>
            )}
          </div>
        </div>
        {away && (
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
