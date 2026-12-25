// One agent block: the line that sums up its work and unfolds into it, the answer, what
// followed the answer, and the answer's actions.

import { type AnimationEvent, memo, useId, useMemo, useRef, useState } from "react";
import { formatDuration, formatElapsed } from "../../format";
import { Markdown } from "../../markdown/Markdown";
import { useApp } from "../../state/app";
import type { AgentBlock, Status } from "../../state/thread";
import { Icon } from "../Icon";
import { Ring } from "../Ring";
import { After } from "./After";
import { CopyButton } from "./CopyButton";
import { useNow } from "./clock";
import { useThread } from "./context";
import { Entries } from "./Entries";
import { Here, isClosedCall, Ticks } from "./Line";
import { Worded } from "./Worded";
import { factsLine, statusParts, statusRing } from "./words";

/** What the run is doing now, its step, and how long it has been at it. */
function StatusWords({ status }: { status: Status }) {
  const now = useNow();
  const since = status.since === null ? Number.NaN : Date.parse(status.since);
  const meta = [
    status.stepNo === null ? null : `step ${status.stepNo}`,
    Number.isNaN(since) ? null : formatElapsed(now - since),
  ].filter((part) => part !== null);
  return (
    <>
      <Ring state={statusRing(status)} large />
      <span>
        <Worded parts={statusParts(status)} />
      </span>
      <span className="t">{meta.join(" · ")}</span>
    </>
  );
}

function ForkButton({ seq }: { seq: number }) {
  const forkAt = useApp((s) => s.forkAt);
  const [forking, setForking] = useState(false);
  const fork = async () => {
    setForking(true);
    // On success the fork is the open session and this thread is gone.
    if ((await forkAt(seq)) !== null) setForking(false);
  };
  return (
    <button
      type="button"
      className="icon-btn"
      aria-label="Fork from here"
      title="Fork from here. The new session starts with the files as they were at this point."
      disabled={forking}
      onClick={() => void fork()}
    >
      <Icon name="fork" />
    </button>
  );
}

/** What settles in last when a work list opens: the run's facts, or the list's last line. */
const LAST_TO_SETTLE = ".facts, .steps:last-child > :last-child";

/** How many of its newest calls a block at work shows on the line, above the ring. */
const LIVE_TICKS = 4;

export const AgentTurn = memo(function AgentTurn({
  block,
  last,
  future,
  hereSeq,
}: {
  block: AgentBlock;
  /** The newest answer keeps its actions in view. */
  last: boolean;
  /** The view is rewound to a point before this block: none of it had happened there. */
  future: boolean;
  /** The view is rewound to this event, which lies inside the block. Null when it is not. */
  hereSeq: number | null;
}) {
  const { opened } = useThread();
  const [open, setOpen] = useState(false);
  // The list is first drawn when it is first opened, and stays for the fold to close over.
  const [drawn, setDrawn] = useState(false);
  // From the moment the reader opens the list until its last line has settled in.
  const [settling, setSettling] = useState(false);
  const work = useRef<HTMLDivElement>(null);
  const foldId = useId();
  const { status, summary, entries, answer, result } = block;

  // The block's ticks on the line. A block at work shows its newest above the ring, which is
  // the one in its status line. In a view that is rewound into the block, the ticks up to that
  // point stand before the row that marks it and the others after.
  const atWork = status !== null && !future && hereSeq === null;
  const ticks = useMemo(() => {
    const calls = entries.filter(isClosedCall);
    if (atWork) return { of: calls.length, before: calls.slice(-LIVE_TICKS), after: [] };
    const done =
      hereSeq === null ? calls.length : calls.filter((call) => call.seq <= hereSeq).length;
    return { of: calls.length, before: calls.slice(0, done), after: calls.slice(done) };
  }, [entries, atWork, hereSeq]);

  // A call the harness made on its own is routine: alone it is not worth a line.
  const ownWork = entries.some((entry) => entry.kind !== "tool" || !entry.byHarness);
  // An answer that is all the agent has done stands where the status stood. A line above it
  // would go away again when the run ends, and move what the reader has in front of them.
  const answering = status !== null && answer !== null && summary === null && !ownWork;
  const hasLine = summary !== null || ownWork || (status !== null && !answering);
  const unfolds = entries.length > 0 || result !== null;
  // An answer that took no work has no line above it: what its run took opens from its actions.
  const fromActions = !hasLine && unfolds;
  const toggle = () => {
    if (!open) opened(work.current);
    setDrawn(true);
    setSettling(!open);
    setOpen(!open);
  };
  const settled = (event: AnimationEvent) => {
    // The lines come in order, so the last of them is the last to arrive.
    if (event.target instanceof Element && event.target.matches(LAST_TO_SETTLE)) setSettling(false);
  };

  const line = status ? (
    <StatusWords status={status} />
  ) : (
    <>
      <Icon name="chevron" size={14} />
      <span>
        {summary ? <Worded parts={summary.parts} /> : "Details"}
        {block.elapsedMs !== null && (
          <span className="t"> · {formatDuration(block.elapsedMs)}</span>
        )}
      </span>
    </>
  );
  const lineClass = status ? "status" : "work-line";
  const fold = (
    <div className="fold" id={foldId} inert={!open}>
      <div>
        {drawn && entries.length > 0 && <Entries entries={entries} until={hereSeq} />}
        {drawn && result && (
          // The facts are of the whole run, so a view rewound into the block has them ahead of it.
          <p className="facts" data-future={hereSeq !== null || undefined}>
            {factsLine(result)}
          </p>
        )}
      </div>
    </div>
  );

  return (
    <div
      className="agent"
      data-at-work={atWork || undefined}
      data-future={future || undefined}
      data-seq-start={block.seqStart ?? undefined}
      data-seq-end={block.seqEnd ?? undefined}
    >
      <Ticks calls={ticks.before} of={ticks.of} here={hereSeq} />
      {hasLine && (
        <div
          ref={work}
          className="work"
          data-open={open}
          data-settling={settling}
          onAnimationEnd={settled}
        >
          {unfolds ? (
            <button
              type="button"
              className={lineClass}
              aria-expanded={open}
              aria-controls={foldId}
              onClick={toggle}
            >
              {line}
            </button>
          ) : (
            <div className={lineClass}>{line}</div>
          )}
          {fold}
        </div>
      )}
      {hereSeq !== null && <Here />}
      {hereSeq !== null && <Ticks calls={ticks.after} of={ticks.of} here={null} />}
      {answer && (
        <div className="answer" data-streaming={answer.streaming || undefined}>
          <Markdown source={answer.text} />
        </div>
      )}
      <After block={block} />
      {/* A completion check that runs after such an answer says so where its result will stand. */}
      {answering && status?.kind === "checking" && (
        <div className="status">
          <StatusWords status={status} />
        </div>
      )}
      {status === null && (answer || block.forkSeq !== null) && (
        <div className={last ? "acts show" : "acts"}>
          {answer && <CopyButton text={answer.text} label="Copy answer" />}
          {block.forkSeq !== null && <ForkButton seq={block.forkSeq} />}
          {fromActions && (
            <button
              type="button"
              className="icon-btn"
              aria-label="Run details"
              title="Run details"
              aria-expanded={open}
              aria-controls={foldId}
              onClick={toggle}
            >
              <Icon name="info" />
            </button>
          )}
        </div>
      )}
      {fromActions && (
        <div
          ref={work}
          className="work details"
          data-open={open}
          data-settling={settling}
          onAnimationEnd={settled}
        >
          {fold}
        </div>
      )}
    </div>
  );
});
