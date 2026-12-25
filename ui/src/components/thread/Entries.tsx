// The unfolded work of an agent block: one line per tool call, harness note and silent step,
// each of which opens to what a person needs to read about it.

import { memo, type ReactElement, type ReactNode, useRef, useState } from "react";
import { Toned } from "../../code/Toned";
import { languageOf } from "../../code/tones";
import { diffTones } from "../../diff/lines";
import { formatDuration, notRecordedWhy } from "../../format";
import { Markdown } from "../../markdown/Markdown";
import { useApp } from "../../state/app";
import type { CheckEntry, Entry, NoteEntry, StepEntry, ToolEntry } from "../../state/thread";
import { useThread } from "./context";
import { DetailBlock } from "./DetailBlock";
import { callDetail } from "./detail";
import { Worded } from "./Worded";
import { callMark, callProblem, noteWords, repairWords, stepProblem, stepTitle } from "./words";

const SIGN = { same: " ", add: "+", del: "−" } as const;

/** A line of the work list that opens to `children`. Without any it is a plain line. */
function Row({
  seq,
  quiet,
  words,
  meta,
  children,
}: {
  seq: number;
  /** A harness note: smaller and lighter than what the agent did. */
  quiet?: boolean;
  words: ReactNode;
  meta?: string | null;
  children?: () => ReactNode;
}) {
  const { opened } = useThread();
  const [open, setOpen] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  const className = quiet ? "step note" : "step";
  if (!children) {
    return (
      <div className={className} data-seq={seq}>
        <span>{words}</span>
      </div>
    );
  }
  const toggle = () => {
    if (!open) opened(row.current);
    setOpen(!open);
  };
  return (
    <div ref={row} data-seq={seq}>
      <button type="button" className={className} aria-expanded={open} onClick={toggle}>
        <span>{words}</span>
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

function ToolDetail({ entry }: { entry: ToolEntry }) {
  const showFiles = useApp((s) => s.showFiles);
  const forkAt = useApp((s) => s.forkAt);
  const { item, thought, afterSeq } = entry;
  const detail = callDetail(item);
  const problem = callProblem(entry);
  const path = detail.lines !== null && item.state === "ok" ? detail.head : undefined;
  // A call that shows a change is one on a file, and `head` is that file's path.
  const tones = detail.lines && diffTones(detail.lines, languageOf(detail.head));

  return (
    <>
      {thought?.reasoning.trim() && <p className="thought">{thought.reasoning.trim()}</p>}
      {thought?.text.trim() && (
        <div className="said">
          <Markdown source={thought.text} />
        </div>
      )}
      {problem && <p className="problem">{problem}</p>}
      <DetailBlock>
        <div className="detail-body">
          <div>
            <b>{detail.head}</b>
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
      {item.truncated && (
        <p className="note">
          The output was shortened.
          {item.fullOutputPath && (
            <>
              {" "}
              All of it is in <code>{item.fullOutputPath}</code>.
            </>
          )}
        </p>
      )}
      {afterSeq !== null && (
        <div className="detail-links">
          <button type="button" className="link" onClick={() => showFiles(afterSeq, path)}>
            Files at this step
          </button>
          <button type="button" className="link" onClick={() => void forkAt(afterSeq)}>
            Fork from this step
          </button>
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

const ToolRow = memo(function ToolRow({ entry }: { entry: ToolEntry }) {
  const mark = callMark(entry);
  const { durationMs, repairs } = entry.item;
  // A call that never ran took no time, and so did one the run was ended before: no duration.
  const ran = entry.outcome !== "invalid" && entry.outcome !== "denied";
  return (
    <>
      <Row
        seq={entry.seq}
        words={
          <>
            <Worded parts={entry.label} />
            {mark && (
              <>
                {" "}
                <span className={`mark ${mark.tone}`}>{mark.text}</span>
              </>
            )}
          </>
        }
        meta={ran && durationMs ? formatDuration(durationMs) : null}
      >
        {() => <ToolDetail entry={entry} />}
      </Row>
      {repairs.length > 0 && <p className="note">{repairWords(repairs)}</p>}
    </>
  );
});

const StepRow = memo(function StepRow({ entry }: { entry: StepEntry }) {
  const problem = stepProblem(entry);
  const reasoning = entry.reasoning.trim();
  const text = entry.text.trim();
  const preview = (reasoning || text).split("\n", 1)[0];
  return (
    <Row
      seq={entry.seq}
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

function NoteRow({ entry }: { entry: NoteEntry }) {
  const { text, detail } = noteWords(entry.note);
  return (
    <Row seq={entry.seq} quiet words={text}>
      {detail === null ? undefined : () => <DetailBlock wrap>{detail}</DetailBlock>}
    </Row>
  );
}

function CheckRow({ entry }: { entry: CheckEntry }) {
  const { check } = entry;
  return (
    <Row
      seq={entry.seq}
      words={
        <>
          Check <code>{check.command ?? check.name}</code>{" "}
          {check.ok ? "passed" : <span className="mark bad">failed</span>}
        </>
      }
      meta={formatDuration(check.durationMs)}
    >
      {check.output ? () => <DetailBlock>{check.output}</DetailBlock> : undefined}
    </Row>
  );
}

function row(entry: Entry): ReactElement {
  switch (entry.kind) {
    case "tool":
      return <ToolRow key={entry.key} entry={entry} />;
    case "step":
      return <StepRow key={entry.key} entry={entry} />;
    case "note":
      return <NoteRow key={entry.key} entry={entry} />;
    case "check":
      return <CheckRow key={entry.key} entry={entry} />;
  }
}

export const Entries = memo(function Entries({ entries }: { entries: readonly Entry[] }) {
  return <div className="steps">{entries.map(row)}</div>;
});
