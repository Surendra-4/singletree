// What follows an answer: that it was cut off or asked for by the harness, the files the block
// changed, its completion checks, and how the run ended when it did not simply complete.

import { useEffect, useState } from "react";
import { useApp, workspace } from "../../state/app";
import type { AgentBlock, Changes, CheckResult } from "../../state/thread";
import { useResource } from "../../state/useResource";
import { Icon } from "../Icon";
import { Ring } from "../Ring";
import { useThread } from "./context";
import { DetailBlock } from "./DetailBlock";
import { shownChanges } from "./detail";
import { answerWords, endWords, filesChangedWords } from "./words";

/**
 * True once the element it is given has come near the viewport. Line counts are loaded only
 * from then on, so a long session does not ask for the diff of every answer at once.
 */
function useSeen() {
  const [element, setElement] = useState<Element | null>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (!element || seen) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setSeen(true);
      },
      { rootMargin: "400px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element, seen]);
  return [setElement, seen] as const;
}

function ChangesRow({ changes, at, seen }: { changes: Changes; at: number | null; seen: boolean }) {
  const { sessionId } = useThread();
  const showFiles = useApp((s) => s.showFiles);
  const { before, after, noEarlierRecord } = changes;
  // Without a record before the block's first change the session began with no files at all.
  const diffable = after !== null && (before !== null || noEarlierRecord);
  const stats = useResource(seen && diffable ? workspace.stats(sessionId, before, after) : null);
  const shown = shownChanges(changes, stats?.state === "ready" ? stats.data : null);

  if (shown === null) return null;
  return (
    <button type="button" className="changes" onClick={() => showFiles(at, shown.named[0]?.path)}>
      <b>{filesChangedWords(shown.count)}</b>
      {shown.named.map((file) => (
        <span key={file.path} className="f">
          {file.path}
          {file.added !== null && file.added > 0 && <span className="plus"> +{file.added}</span>}
          {file.removed !== null && file.removed > 0 && (
            <span className="minus"> −{file.removed}</span>
          )}
        </span>
      ))}
      <Icon name="chevron" size={14} />
    </button>
  );
}

function Check({
  check,
  verified,
}: {
  check: CheckResult;
  /**
   * Every check of the run passed: the answer is verified, and by this check among them. A
   * check can also pass in a run that another check fails, or that ends before its last check.
   * That is said in other words and without the green of a verified answer.
   */
  verified: boolean;
}) {
  const { opened } = useThread();
  const [open, setOpen] = useState(false);
  const what = <code>{check.command ?? check.name}</code>;
  if (check.ok) {
    return (
      <span className={verified ? "check verified" : "check"}>
        <Icon name="check" />
        {verified ? "Verified by" : "Check passed"} {what}
      </span>
    );
  }
  return (
    <>
      <button
        type="button"
        className="check failed"
        aria-expanded={open}
        onClick={(event) => {
          // The output opens in the row the button stands in.
          if (!open) opened(event.currentTarget.parentElement);
          setOpen(!open);
        }}
      >
        <Icon name="close" />
        Check failed {what}
      </button>
      {open && <DetailBlock>{check.output || "The check printed nothing."}</DetailBlock>}
    </>
  );
}

export function After({ block }: { block: AgentBlock }) {
  const [row, seen] = useSeen();
  const end = block.result && endWords(block.result);
  const short = block.answer && answerWords(block.answer);
  return (
    <>
      {short && <p className="answer-note">{short}</p>}
      {(block.changes !== null || block.checks.length > 0) && (
        <div ref={row} className="after">
          {block.changes && <ChangesRow changes={block.changes} at={block.seqEnd} seen={seen} />}
          {block.checks.map((check) => (
            <Check key={check.key} check={check} verified={block.result?.verified === true} />
          ))}
        </div>
      )}
      {end && (
        <p className="end">
          <Ring state={end.ring} large />
          {end.text}
        </p>
      )}
    </>
  );
}
