// One agent block: the line that sums up its work and unfolds into it, the answer, what
// followed the answer, and the answer's actions.

import { type AnimationEvent, memo, useId, useMemo, useRef, useState } from "react";
import { formatDuration, formatElapsed } from "../../format";
import { Markdown } from "../../markdown/Markdown";
import { useApp } from "../../state/app";
import { happenedBy } from "../../state/rewind";
import { type AgentBlock, type Status, summarize, type UserBlock } from "../../state/thread";
import { Icon, type IconName } from "../Icon";
import { Ring } from "../Ring";
import { After } from "./After";
import { CopyButton } from "./CopyButton";
import { useNow } from "./clock";
import { useThread } from "./context";
import { Entries } from "./Entries";
import { Here, isClosedCall, type Next, Ticks } from "./Line";
import { Worded } from "./Worded";
import { factsLine, statusParts, statusRing, unavailableWords } from "./words";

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

/** An action that goes on in a fork. `fork` resolves to why there is none, or to null. */
function ForkingButton({
  icon,
  label,
  explain,
  fork,
}: {
  icon: IconName;
  label: string;
  explain: string;
  fork: () => Promise<string | null>;
}) {
  const [forking, setForking] = useState(false);
  const press = async () => {
    setForking(true);
    // On success the fork is the open session and this thread is gone.
    if ((await fork()) !== null) setForking(false);
  };
  return (
    <button
      type="button"
      className="icon-btn"
      aria-label={label}
      title={`${label}. ${explain}`}
      disabled={forking}
      onClick={() => void press()}
    >
      <Icon name={icon} />
    </button>
  );
}

/** What settles in last when a work list opens: the run's facts, or the list's last line. */
const LAST_TO_SETTLE = ".facts, .steps:last-child > :last-child";

/** How many of its newest calls a block at work shows on the line, above the ring. */
const LIVE_TICKS = 4;

export const AgentTurn = memo(function AgentTurn({
  block,
  asked,
  next,
  last,
  atNow,
  future,
  hereSeq,
}: {
  block: AgentBlock;
  /** The message right before the block, which it works on. */
  asked: UserBlock | null;
  next: Next | undefined;
  /** The newest answer keeps its actions in view. */
  last: boolean;
  /** The view is not rewound: a block at work has the ring of the line. */
  atNow: boolean;
  /** The view is rewound to a point before this block: none of it had happened there. */
  future: boolean;
  /** The view is rewound to this event, which lies inside the block. Null when it is not. */
  hereSeq: number | null;
}) {
  const { opened } = useThread();
  const forkAt = useApp((s) => s.forkAt);
  const forkAndSend = useApp((s) => s.forkAndSend);
  const [open, setOpen] = useState(false);
  // The list is first drawn when it is first opened, and stays for the fold to close over.
  const [drawn, setDrawn] = useState(false);
  // From the moment the reader opens the list until its last line has settled in.
  const [settling, setSettling] = useState(false);
  const work = useRef<HTMLDivElement>(null);
  const foldId = useId();
  const { status, summary, entries, answer, result, forkSeq } = block;
  const askedAfter = asked?.editSeq ?? null;

  // A call the harness made on its own is routine: alone it is not worth a line.
  const ownWork = entries.some((entry) => entry.kind !== "tool" || !entry.byHarness);
  // An answer that is all the agent has done stands where the status stood. A line above it
  // would go away again when the run ends, and move what the reader has in front of them.
  const answering = status !== null && answer !== null && summary === null && !ownWork;
  const checking = answering && status?.kind === "checking";
  const hasLine = summary !== null || ownWork || (status !== null && !answering);
  const unfolds = entries.length > 0 || result !== null;
  // An answer that took no work has no line above it: what its run took opens from its actions.
  const fromActions = !hasLine && unfolds;

  // A block at work has the ring of the line beside it: in its status line, or, for an answer
  // that stands where that was, level with the last line of what is being written.
  const atWork = status === null || !atNow ? undefined : answering ? "answer" : "status";
  // The point a view is rewound to stands among the steps when they are in view, and under the
  // line that sums them up when they are not. The line then sums up what had happened by the
  // point, and what the run is doing now comes after it with the rest that had not.
  const hereInList = hereSeq !== null && open && entries.length > 0;
  const told = useMemo(
    () =>
      hereSeq === null ? summary : summarize(entries.filter((entry) => happenedBy(entry, hereSeq))),
    [summary, entries, hereSeq],
  );
  const doing = hereSeq === null ? status : null;
  // The block's ticks on the line: the newest above the ring of a status line, the ones up to
  // the row that marks a rewound view before it and the others after.
  const ticks = useMemo(() => {
    const calls = entries.filter(isClosedCall);
    const all = { of: calls.length, before: calls, after: [] };
    if (atWork === "status") return { ...all, before: calls.slice(-LIVE_TICKS) };
    if (hereSeq === null) return all;
    const done = calls.filter((call) => happenedBy(call, hereSeq)).length;
    return { ...all, before: calls.slice(0, done), after: calls.slice(done) };
  }, [entries, atWork, hereSeq]);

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

  const line = doing ? (
    <StatusWords status={doing} />
  ) : (
    <>
      <Icon name="chevron" size={14} />
      <span>
        {told ? <Worded parts={told.parts} /> : "Details"}
        {block.elapsedMs !== null && hereSeq === null && (
          <span className="t"> · {formatDuration(block.elapsedMs)}</span>
        )}
      </span>
    </>
  );
  const lineClass = doing ? "status" : "work-line";
  const fold = (
    <div className="fold" id={foldId} inert={!open}>
      <div>
        {drawn && entries.length > 0 && (
          <Entries entries={entries} until={hereSeq} marked={hereInList} />
        )}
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
      data-at-work={atWork}
      data-next={next}
      data-split={hereSeq !== null || undefined}
      data-unfolded={open || undefined}
      data-future={future || undefined}
      data-seq-start={block.seqStart ?? undefined}
      data-seq-end={block.seqEnd ?? undefined}
    >
      <Ticks calls={ticks.before} of={ticks.of} here={hereSeq} />
      {unavailableWords(block.unavailable).map((words) => (
        <p key={words} className="note unavailable">
          {words}
        </p>
      ))}
      {hasLine && (
        <div
          ref={work}
          className="work"
          data-here={hereInList || undefined}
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
      {hereSeq !== null && !hereInList && <Here />}
      {hereSeq !== null && <Ticks calls={ticks.after} of={ticks.of} here={null} future />}
      {hereSeq !== null && status && !answering && (
        <div className="status">
          <StatusWords status={status} />
        </div>
      )}
      {answer && (
        <div className="answer" data-streaming={answer.streaming || undefined}>
          <Markdown source={answer.text} />
        </div>
      )}
      <After block={block} />
      {/* A completion check that runs after such an answer says so where its result will stand. */}
      {checking && (
        <div className="status">
          <StatusWords status={status} />
        </div>
      )}
      {atWork === "answer" && !checking && status && (
        <div className="pen">
          <Ring state={statusRing(status)} large />
        </div>
      )}
      {status === null && (answer || forkSeq !== null) && (
        <div className={last ? "acts show" : "acts"}>
          {answer && <CopyButton text={answer.text} label="Copy answer" />}
          {asked && askedAfter !== null && (
            <ForkingButton
              icon="retry"
              label="Try again"
              explain="Sends the same message in a new session, with the files as they were before it. This attempt stays as it is."
              fork={() => forkAndSend(askedAfter, asked.text, asked.checks)}
            />
          )}
          {forkSeq !== null && (
            <ForkingButton
              icon="fork"
              label="Fork from here"
              explain="The new session starts with the files as they were at this point."
              fork={() => forkAt(forkSeq)}
            />
          )}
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
