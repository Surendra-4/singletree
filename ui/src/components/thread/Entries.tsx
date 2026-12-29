// The unfolded work of an agent block: one line per tool call, harness note and silent step,
// each of which opens to what a person needs to read about it. A delegation opens to the task,
// the same list of what its sub-agent did, and the sub-agent's answer.

import { memo, type ReactElement, type ReactNode, useRef, useState } from "react";
import { Toned } from "../../code/Toned";
import { languageOf } from "../../code/tones";
import { diffTones } from "../../diff/lines";
import { formatDuration, notRecordedWhy } from "../../format";
import { Markdown } from "../../markdown/Markdown";
import { useApp } from "../../state/app";
import { happenedBy, useRewind } from "../../state/rewind";
import type {
  CheckEntry,
  Entry,
  NoteEntry,
  StepEntry,
  Thought,
  ToolEntry,
} from "../../state/thread";
import type { ToolItem } from "../../state/transcript";
import { useFocusHandOver } from "../focus";
import { useThread } from "./context";
import { DetailBlock } from "./DetailBlock";
import { callDetail } from "./detail";
import { Here, isClosedCall, Tick, useTickStop } from "./Line";
import { Worded } from "./Worded";
import { callMark, callProblem, noteWords, repairWords, stepProblem, stepTitle } from "./words";

const SIGN = { same: " ", add: "+", del: "−" } as const;

/** A line of the work list that opens to `children`. Without any it is a plain line. */
function Row({
  seq,
  future,
  tick,
  quiet,
  words,
  mark,
  meta,
  children,
}: {
  seq: number;
  /** The view is rewound to a point before this line. */
  future: boolean;
  /** The line's mark on the line beside the conversation, for a call. */
  tick?: ReactNode;
  /** A harness note: smaller and lighter than what the agent did. */
  quiet?: boolean;
  words: ReactNode;
  /** How it stands, after the words. A line too narrow for both cuts the words, never this. */
  mark?: ReactNode;
  meta?: string | null;
  children?: () => ReactNode;
}) {
  const { opened } = useThread();
  const [open, setOpen] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  const className = quiet ? "step note" : "step";
  const line = mark ? (
    <span className="marked">
      <span>{words}</span>
      <span> {mark}</span>
    </span>
  ) : (
    <span>{words}</span>
  );
  if (!children) {
    return (
      <div className={className} data-seq={seq} data-future={future || undefined}>
        {line}
      </div>
    );
  }
  const toggle = () => {
    if (!open) opened(row.current);
    setOpen(!open);
  };
  return (
    <div ref={row} data-seq={seq} data-future={future || undefined}>
      {tick}
      <button type="button" className={className} aria-expanded={open} onClick={toggle}>
        {line}
        {meta && <span className="meta">{meta}</span>}
      </button>
      {open && (
        <div className="opened">
          <div>{children()}</div>
        </div>
      )}
    </div>
  );
}

/** What the step that asked for a call reasoned and said. */
function Thoughts({ thought }: { thought: Thought | null }) {
  return (
    <>
      {thought?.reasoning.trim() && <p className="thought">{thought.reasoning.trim()}</p>}
      {thought?.text.trim() && (
        <div className="said">
          <Markdown source={thought.text} />
        </div>
      )}
    </>
  );
}

function Shortened({ item }: { item: ToolItem }) {
  if (!item.truncated) return null;
  return (
    <p className="note">
      The output was shortened.
      {item.fullOutputPath && (
        <>
          {" "}
          All of it is in <code>{item.fullOutputPath}</code>.
        </>
      )}
    </p>
  );
}

/**
 * The way from a call to the point right after it, or why there is none. A sub-agent's call is
 * no point to go on from, since its delegation was in the middle: only its files are offered.
 */
function AfterCall({
  entry,
  here,
  nested,
  path,
}: {
  entry: ToolEntry;
  here: boolean;
  nested: boolean;
  path?: string | undefined;
}) {
  const showFiles = useApp((s) => s.showFiles);
  const forkAt = useApp((s) => s.forkAt);
  const rewindTo = useRewind((s) => s.to);
  const filesLink = useRef<HTMLButtonElement>(null);
  const rewindLink = useFocusHandOver(filesLink);
  const { item, afterSeq } = entry;
  return (
    <>
      {afterSeq !== null && (
        <div className="detail-links">
          <button
            ref={filesLink}
            type="button"
            className="link"
            onClick={() => showFiles(afterSeq, path)}
          >
            Files at this step
          </button>
          {!nested && (
            <button type="button" className="link" onClick={() => void forkAt(afterSeq)}>
              Fork from this step
            </button>
          )}
          {!nested && entry.recorded && !here && (
            <button
              ref={rewindLink}
              type="button"
              className="link"
              onClick={() => rewindTo(afterSeq)}
            >
              Rewind to here
            </button>
          )}
        </div>
      )}
      {item.notRecorded !== null && (
        <p className="note">
          The files were not recorded after this step: {notRecordedWhy(item.notRecorded)}. So they
          cannot be shown as they were here, and a fork cannot start here.
        </p>
      )}
    </>
  );
}

/** A delegation: what the sub-agent was asked, what it did, and what it answered. */
function DelegationDetail({ entry, here }: { entry: ToolEntry; here: boolean }) {
  const { item, thought, sub } = entry;
  const task = typeof item.args.task === "string" ? item.args.task.trim() : "";
  const problem = callProblem(entry);
  return (
    <>
      <Thoughts thought={thought} />
      {task && <p className="task">{task}</p>}
      {sub && sub.length > 0 && <WorkList entries={sub} until={null} marked={false} nested />}
      {problem && <p className="problem">{problem}</p>}
      {item.state === "ok" && (
        <div className="said">
          <Markdown source={item.output} />
        </div>
      )}
      <Shortened item={item} />
      <AfterCall entry={entry} here={here} nested={false} />
    </>
  );
}

function ToolDetail({ entry, here, nested }: { entry: ToolEntry; here: boolean; nested: boolean }) {
  const { item, thought } = entry;
  const detail = callDetail(item);
  const problem = callProblem(entry);
  const path = detail.lines !== null && item.state === "ok" ? detail.head : undefined;
  // A call that shows a change is one on a file, and `head` is that file's path.
  const tones = detail.lines && diffTones(detail.lines, languageOf(detail.head));

  return (
    <>
      <Thoughts thought={thought} />
      {problem && <p className="problem">{problem}</p>}
      <DetailBlock wrap={detail.wrap}>
        <div className="detail-body">
          <div>
            <b>
              {detail.href ? (
                <a href={detail.href} target="_blank" rel="noopener noreferrer" className="link">
                  {detail.head}
                </a>
              ) : (
                detail.head
              )}
            </b>
            {detail.aside && <span className="aside"> {detail.aside}</span>}
          </div>
          {detail.lines?.map((line, at) => (
            <div key={`${line.kind}:${line.before}:${line.after}`} className={`ln ${line.kind}`}>
              <span className="sign">{SIGN[line.kind]}</span>
              <span>
                <Toned spans={tones?.[at] ?? []} />
              </span>
            </div>
          ))}
          {detail.cut > 0 && (
            <div className="aside">
              and {detail.cut} more line{detail.cut === 1 ? "" : "s"}
            </div>
          )}
          {detail.output && <div>{detail.output}</div>}
        </div>
      </DetailBlock>
      <Shortened item={item} />
      <AfterCall entry={entry} here={here} nested={nested} path={path} />
    </>
  );
}

const ToolRow = memo(function ToolRow({
  entry,
  future,
  here,
  stop,
  onFocused,
  nested,
}: {
  entry: ToolEntry;
  future: boolean;
  /** A sub-agent's call, which has no mark on the line beside the conversation. */
  nested: boolean;
  /** The view is rewound to the end of this call. */
  here: boolean;
  /** The Tab key stops at this call's tick, and at no other of the list. */
  stop: boolean;
  onFocused: (key: string) => void;
}) {
  const mark = callMark(entry);
  const { durationMs, repairs } = entry.item;
  // A call that never ran took no time, and so did one the run was ended before: no duration.
  const ran = entry.outcome !== "invalid" && entry.outcome !== "denied";
  return (
    <>
      <Row
        seq={entry.seq}
        future={future}
        tick={
          !nested &&
          isClosedCall(entry) && (
            <Tick entry={entry} here={here} stop={stop} onFocused={onFocused} />
          )
        }
        words={<Worded parts={entry.label} />}
        mark={mark && <span className={`mark ${mark.tone}`}>{mark.text}</span>}
        meta={ran && durationMs ? formatDuration(durationMs) : null}
      >
        {() =>
          entry.item.name === "delegate" && !nested ? (
            <DelegationDetail entry={entry} here={here} />
          ) : (
            <ToolDetail entry={entry} here={here} nested={nested} />
          )
        }
      </Row>
      {repairs.length > 0 && (
        <p className="note" data-future={future || undefined}>
          {repairWords(repairs)}
        </p>
      )}
    </>
  );
});

const StepRow = memo(function StepRow({ entry, future }: { entry: StepEntry; future: boolean }) {
  const problem = stepProblem(entry);
  const reasoning = entry.reasoning.trim();
  const text = entry.text.trim();
  const preview = (reasoning || text).split("\n", 1)[0];
  return (
    <Row
      seq={entry.seq}
      future={future}
      words={
        <>
          {stepTitle(entry)}
          {problem === null && (
            <>
              {" "}
              <span className="preview">{preview}</span>
            </>
          )}
        </>
      }
    >
      {() => (
        <>
          {problem && <p className="problem">{problem}</p>}
          {reasoning && <p className="thought">{reasoning}</p>}
          {text && (
            <div className="said">
              <Markdown source={entry.text} />
            </div>
          )}
        </>
      )}
    </Row>
  );
});

function NoteRow({ entry, future }: { entry: NoteEntry; future: boolean }) {
  const { text, detail } = noteWords(entry.note);
  return (
    <Row seq={entry.seq} future={future} quiet words={text}>
      {detail === null ? undefined : () => <DetailBlock wrap>{detail}</DetailBlock>}
    </Row>
  );
}

function CheckRow({ entry, future }: { entry: CheckEntry; future: boolean }) {
  const { check } = entry;
  return (
    <Row
      seq={entry.seq}
      future={future}
      words={
        <>
          Check <code>{check.command ?? check.name}</code>
        </>
      }
      mark={check.ok ? "passed" : <span className="mark bad">failed</span>}
      meta={formatDuration(check.durationMs)}
    >
      {check.output ? () => <DetailBlock>{check.output}</DetailBlock> : undefined}
    </Row>
  );
}

function row(
  entry: Entry,
  until: number | null,
  { stop, onFocused }: ReturnType<typeof useTickStop>,
  nested: boolean,
): ReactElement {
  const future = until !== null && !happenedBy(entry, until);
  switch (entry.kind) {
    case "tool":
      return (
        <ToolRow
          key={entry.key}
          entry={entry}
          future={future}
          here={until !== null && entry.afterSeq === until}
          stop={entry.key === stop}
          onFocused={onFocused}
          nested={nested}
        />
      );
    case "step":
      return <StepRow key={entry.key} entry={entry} future={future} />;
    case "note":
      return <NoteRow key={entry.key} entry={entry} future={future} />;
    case "check":
      return <CheckRow key={entry.key} entry={entry} future={future} />;
  }
}

function WorkList({
  entries,
  until,
  marked,
  nested = false,
}: {
  entries: readonly Entry[];
  /** The event the view is rewound to, when it lies in this block: what follows it is dimmed. */
  until: number | null;
  /** The row that says where the view stands is drawn here, before what follows that event. */
  marked: boolean;
  /** The list of a sub-agent, inside its delegation. */
  nested?: boolean;
}) {
  const ticks = useTickStop(entries, until);
  const rows = entries.map((entry) => row(entry, until, ticks, nested));
  if (marked && until !== null) {
    const after = entries.findIndex((entry) => !happenedBy(entry, until));
    rows.splice(after === -1 ? rows.length : after, 0, <Here key="here" />);
  }
  return <div className="steps">{rows}</div>;
}

export const Entries = memo(WorkList);
