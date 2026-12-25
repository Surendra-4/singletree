// The transcript: the folded log as rows, virtualised, with a numbered margin.
//
// Reading position is the reader's: the view follows new output only while it is at the bottom.
// Once the reader scrolls up it stays put and offers a way back.

import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useCallback, useLayoutEffect, useRef, useState } from "react";
import { cachedShare, formatClock, formatDuration, formatTokens } from "../format";
import { Markdown } from "../markdown/Markdown";
import { type OutboxMessage, useApp } from "../state/app";
import type { NoteItem, RunItem, StepItem, UserItem } from "../state/transcript";
import { Icon, type IconName } from "./Icon";
import type { Row } from "./rows";
import { ToolRow } from "./ToolRow";

const DELIVERY_WORDS = {
  after_turn: "Goes to the model after this turn",
  next_step: "Goes to the model at its next step",
  interrupt: "Interrupting the model now",
} as const;

const UserRow = memo(function UserRow({ item }: { item: UserItem }) {
  const [all, setAll] = useState(false);
  const long = item.text.length > 1200 || item.text.split("\n").length > 14;
  return (
    <div className="msg">
      <span className="sr-only">You: </span>
      <p className={`msg-text${long && !all ? " is-clamped" : ""}`}>{item.text}</p>
      {long && (
        <button type="button" className="link-btn" onClick={() => setAll(!all)}>
          {all ? "Show less" : "Show all"}
        </button>
      )}
      <p className="msg-meta">
        <time dateTime={item.ts}>{formatClock(item.ts)}</time>
        {item.delivery === "next_step" && <span>Delivered at the next step</span>}
        {item.delivery === "interrupt" && <span>Interrupted the model</span>}
        {item.checks.length > 0 && (
          <span>
            {item.checks.length === 1 ? "Completion check" : "Completion checks"}:{" "}
            {item.checks.map((c) => c.name).join(", ")}
          </span>
        )}
      </p>
    </div>
  );
});

function PendingRow({
  text,
  tag,
  aside,
  tone,
  children,
}: {
  text: string;
  tag: string;
  aside?: string;
  tone: "idle" | "fail";
  children?: React.ReactNode;
}) {
  return (
    <div className="msg is-pending">
      <p className="msg-text">{text}</p>
      <p className="msg-meta">
        <span className={`tag tag-${tone === "fail" ? "fail" : "plain"}`}>{tag}</span>
        {aside && <span>{aside}</span>}
        {children}
      </p>
    </div>
  );
}

function OutboxRow({ message }: { message: OutboxMessage }) {
  const retry = useApp((s) => s.retrySend);
  const busy = useApp((s) => s.busy);
  const discard = useApp((s) => s.discardSend);
  if (!message.failed) {
    return (
      <PendingRow
        text={message.text}
        tag={busy ? "The server is busy, retrying" : "Sending…"}
        tone="idle"
      />
    );
  }
  return (
    <PendingRow text={message.text} tag="Not sent" tone="fail">
      <span className="msg-fail">{message.failed}</span>
      <button type="button" className="link-btn" onClick={() => retry(message.messageId)}>
        Send again
      </button>
      <button type="button" className="link-btn" onClick={() => discard(message.messageId)}>
        Discard
      </button>
    </PendingRow>
  );
}

function Reasoning({ text, streaming }: { text: string; streaming: boolean }) {
  const [open, setOpen] = useState(false);
  // While it streams the newest words matter; afterwards the opening does.
  const preview = streaming && text.length > 140 ? `…${text.slice(-140)}` : text.slice(0, 240);
  return (
    <div className="reasoning">
      <button
        type="button"
        className="reasoning-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span className="tool-chevron">
          <Icon name="chevron" size={12} />
        </span>
        <span className="reasoning-label">{streaming ? "Reasoning…" : "Reasoning"}</span>
        {!open && <span className="reasoning-preview">{preview.replaceAll("\n", " ")}</span>}
      </button>
      {open && <p className="reasoning-text">{text}</p>}
    </div>
  );
}

const StepRow = memo(function StepRow({ item }: { item: StepItem }) {
  // The harness ends a model call this way when the user steers or stops: not a failure.
  const ended = {
    interrupted: "Interrupted by your message.",
    cancelled: "Stopped before it finished.",
  }[item.error?.kind ?? ""];
  return (
    <div className={`step${item.streaming ? " is-streaming" : ""}`}>
      <span className="sr-only">Agent: </span>
      {item.reasoning.trim() !== "" && (
        <Reasoning text={item.reasoning} streaming={item.streaming && item.text === ""} />
      )}
      {item.text !== "" && <Markdown source={item.text} />}
      {item.streaming && item.text === "" && item.reasoning === "" && (
        <p className="step-wait">
          <span className="mark mark-running" aria-hidden="true" />
          Waiting for the model
        </p>
      )}
      {item.error && (
        <p className={`flag ${ended ? "flag-spot" : "flag-fail"}`}>
          <Icon name={ended ? "harness" : "alert"} size={14} />
          {ended
            ? ended
            : `Model call failed (${item.error.kind.replaceAll("_", " ")}): ${item.error.message}${item.error.retryable ? " The harness tries again." : ""}`}
        </p>
      )}
      {item.parseError && (
        <p className="flag flag-fail">
          <Icon name="alert" size={14} />
          The model's output could not be read as an action: {item.parseError.message}
        </p>
      )}
      {item.finishReason === "length" && (
        <p className="flag flag-spot">
          <Icon name="harness" size={14} />
          Cut off at the output limit.
        </p>
      )}
    </div>
  );
});

const GUARD_WORDS = {
  stall: "Stall guard: the model was repeating itself and was asked for a different approach",
  repair_limit: "Repair limit: several invalid calls in a row",
  check_failed: "Completion checks failed: the model was sent back to work",
  empty_output: "Empty output: the model was asked again",
} as const;

function noteView(item: NoteItem): {
  icon: IconName;
  tone: "spot" | "ok" | "fail";
  text: string;
  aside: string;
  detail: string;
} {
  const note = item.note;
  switch (note.type) {
    case "guard":
      return {
        icon: "harness",
        tone: "spot",
        text: GUARD_WORDS[note.guard],
        aside: "",
        detail: note.text,
      };
    case "compaction":
      return {
        icon: "harness",
        tone: "spot",
        text:
          note.strategy === "elide"
            ? `Context compacted: ${note.elided} older tool output${note.elided === 1 ? "" : "s"} replaced by a one-line stub`
            : "Context compacted: older steps summarised",
        aside: `${formatTokens(note.tokensBefore)} → ${formatTokens(note.tokensAfter)} tokens`,
        detail: note.summary ?? "",
      };
    case "check":
      return {
        icon: note.ok ? "check" : "close",
        tone: note.ok ? "ok" : "fail",
        text: `Check “${note.name}” ${note.ok ? "passed" : "failed"}`,
        aside: `${note.ok || note.exitCode === null ? "" : `exit ${note.exitCode}, `}${formatDuration(note.durationMs)}`,
        detail: note.output,
      };
    case "cancel":
      return { icon: "harness", tone: "spot", text: "Stop requested", aside: "", detail: "" };
  }
}

const NoteRow = memo(function NoteRow({
  item,
  expanded,
  onToggle,
}: {
  item: NoteItem;
  expanded: boolean;
  onToggle: (key: string, next: boolean) => void;
}) {
  const view = noteView(item);
  const line = (
    <>
      <Icon name={view.icon} size={14} />
      <span className="note-text">{view.text}</span>
      {view.aside && <span className="note-aside num">{view.aside}</span>}
    </>
  );
  if (!view.detail)
    return (
      <div className={`note note-${view.tone}`}>
        <div className="note-row">{line}</div>
      </div>
    );
  return (
    <div className={`note note-${view.tone}${expanded ? " is-open" : ""}`}>
      <button
        type="button"
        className="note-row"
        aria-expanded={expanded}
        onClick={() => onToggle(item.key, !expanded)}
      >
        {line}
        <span className="tool-chevron">
          <Icon name="chevron" size={12} />
        </span>
      </button>
      {expanded && <pre className="output note-detail">{view.detail}</pre>}
    </div>
  );
});

function runView(item: RunItem): {
  icon: IconName;
  tone: "ok" | "fail" | "plain";
  text: string;
} {
  switch (item.status) {
    case "completed":
      if (item.verified === true)
        return { icon: "check", tone: "ok", text: "Completed, checks passed" };
      if (item.verified === false)
        return { icon: "alert", tone: "fail", text: "Completed, checks still failing" };
      return { icon: "check", tone: "plain", text: "Completed, no checks set" };
    case "failed":
      return { icon: "close", tone: "fail", text: "Failed" };
    case "cancelled":
      return { icon: "stop", tone: "plain", text: "Stopped" };
    case "stalled":
      return { icon: "alert", tone: "fail", text: "Stalled" };
    case "budget_exhausted":
      return { icon: "alert", tone: "fail", text: "Budget used up" };
  }
}

const RunFooter = memo(function RunFooter({ item }: { item: RunItem }) {
  const view = runView(item);
  const cached = cachedShare(item.usage.cached_tokens, item.usage.prompt_tokens);
  const facts: [string, string][] = [
    ["Steps", String(item.steps)],
    ["Tokens", formatTokens(item.usage.prompt_tokens + item.usage.completion_tokens)],
    ["Prompt from cache", cached ?? "n/a"],
    ["Queue wait", formatDuration(item.queueMs)],
    ["First token", item.ttftMs === null ? "n/a" : formatDuration(item.ttftMs)],
    ["Duration", formatDuration(item.durationMs)],
  ];
  return (
    <div className="runfoot">
      <p className="runfoot-status">
        <span className={`tone-${view.tone}`}>
          <Icon name={view.icon} size={14} />
        </span>
        Run {item.runNo}: {view.text}
      </p>
      <dl className="runfoot-facts">
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="num">{value}</dd>
          </div>
        ))}
      </dl>
      {item.error && (
        <p className="runfoot-error">
          {item.error.message || item.error.kind.replaceAll("_", " ")}
        </p>
      )}
    </div>
  );
});

function stepTitle(step: StepItem): string {
  const parts = [`${step.model}, ${step.protocol}${step.enforced ? ", schema enforced" : ""}`];
  if (step.groundedParams > 0)
    parts.push(`${step.groundedParams} grounded argument${step.groundedParams === 1 ? "" : "s"}`);
  if (step.usage) {
    parts.push(
      `${step.usage.prompt_tokens} prompt tokens (${step.usage.cached_tokens} cached), ${step.usage.completion_tokens} completion`,
    );
  }
  if (step.cache && step.cache !== "n/a") parts.push(`cache ${step.cache}`);
  if (step.slot !== null) parts.push(`slot ${step.slot}`);
  return parts.join("\n");
}

function Gutter({
  row,
  current,
  onLocate,
}: {
  row: Row;
  /** This row carries the section the timeline is parked on. */
  current: boolean;
  onLocate: (seq: number, wholeSection?: boolean) => void;
}) {
  const here = current ? " is-current" : "";
  if (row.type === "user" && row.section) {
    return (
      <button
        type="button"
        className={`section section-run${here}`}
        tabIndex={-1}
        aria-current={current ? "location" : undefined}
        title="Show this run on the timeline"
        onClick={() => onLocate(row.item.seq, true)}
      >
        <span className="sr-only">Run </span>
        {row.section}
      </button>
    );
  }
  if ((row.type === "step" || row.type === "tool") && row.section) {
    const step = row.type === "step" ? row.item : row.step;
    return (
      <button
        type="button"
        className={`section${here}`}
        tabIndex={-1}
        aria-current={current ? "location" : undefined}
        title={`${step ? `${stepTitle(step)}\n` : ""}Show this step on the timeline`}
        onClick={() => onLocate(row.item.seq, true)}
      >
        <span className="sr-only">Step </span>
        {row.section}
      </button>
    );
  }
  return null;
}

export function Transcript({
  rows,
  live,
  resetKey,
  currentSection,
  onLocate,
}: {
  /** The section the timeline is parked on, marked in the margin; null when following the head. */
  currentSection: string | null;
  rows: Row[];
  /** False when a past point of the session is shown. */
  live: boolean;
  /** Changes when a different session or a different point in time is shown. */
  resetKey: string;
  onLocate: (seq: number, wholeSection?: boolean) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const lastTop = useRef(0);
  const [away, setAway] = useState(false);
  const [expanded, setExpanded] = useState<ReadonlyMap<string, boolean>>(new Map());

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => 48,
    overscan: 8,
    getItemKey: (index) => rows[index]?.key ?? index,
  });
  // Only the rows near the viewport are rendered; padding stands in for the rest.
  const items = virtualizer.getVirtualItems();
  const before = items[0]?.start ?? 0;
  const after = virtualizer.getTotalSize() - (items.at(-1)?.end ?? 0);

  const [shownKey, setShownKey] = useState(resetKey);
  if (shownKey !== resetKey) {
    setShownKey(resetKey);
    pinned.current = true;
    setAway(false);
  }

  // Follow the end while pinned. Rows are in normal flow, so a growing row moves what is below
  // it in the same frame; this runs after every render to keep up with it.
  useLayoutEffect(() => {
    const element = scroller.current;
    if (element && pinned.current) {
      element.scrollTop = element.scrollHeight;
      lastTop.current = element.scrollTop;
    }
  });

  const onScroll = () => {
    const element = scroller.current;
    if (!element) return;
    const atEnd = element.scrollHeight - element.scrollTop - element.clientHeight < 24;
    // Only a move up by the reader unpins. Growth below does not change scrollTop.
    if (atEnd) pinned.current = true;
    else if (element.scrollTop < lastTop.current - 1) pinned.current = false;
    lastTop.current = element.scrollTop;
    setAway(!pinned.current);
  };

  const jump = () => {
    pinned.current = true;
    setAway(false);
    virtualizer.scrollToIndex(rows.length - 1, { align: "end" });
  };

  const toggle = useCallback((key: string, next: boolean) => {
    setExpanded((before) => new Map(before).set(key, next));
  }, []);

  return (
    <div className="transcript-wrap">
      <div
        ref={scroller}
        className="transcript"
        role="log"
        aria-live="off"
        aria-label="Transcript"
        // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling region must be reachable from the keyboard
        tabIndex={0}
        onScroll={onScroll}
      >
        <div className="transcript-rows" style={{ paddingTop: before, paddingBottom: after }}>
          {items.map((virtual) => {
            const row = rows[virtual.index];
            if (!row) return null;
            const opens = row.type === "user" && row.section !== null && virtual.index > 0;
            return (
              <div
                key={virtual.key}
                data-index={virtual.index}
                ref={virtualizer.measureElement}
                className={`row row-${row.type}${opens ? " row-opens" : ""}`}
              >
                <div className="gutter">
                  <Gutter
                    row={row}
                    current={
                      currentSection !== null && "section" in row && row.section === currentSection
                    }
                    onLocate={onLocate}
                  />
                </div>
                <div className="body">
                  {row.type === "user" && <UserRow item={row.item} />}
                  {row.type === "step" && <StepRow item={row.item} />}
                  {row.type === "tool" && (
                    <ToolRow
                      item={row.item}
                      expanded={expanded.get(row.key)}
                      live={live}
                      onToggle={toggle}
                      onLocate={onLocate}
                    />
                  )}
                  {row.type === "note" && (
                    <NoteRow
                      item={row.item}
                      expanded={expanded.get(row.key) ?? false}
                      onToggle={toggle}
                    />
                  )}
                  {row.type === "run" && <RunFooter item={row.item} />}
                  {row.type === "fork" && (
                    <p className="forkmark">
                      <Icon name="fork" size={14} />
                      Forked here from another session, at its event {row.atSeq}. Everything above
                      is its history.
                    </p>
                  )}
                  {row.type === "queued" && (
                    <PendingRow
                      text={row.item.text}
                      tag="Queued"
                      aside={DELIVERY_WORDS[row.item.delivery]}
                      tone="idle"
                    />
                  )}
                  {row.type === "outbox" && <OutboxRow message={row.message} />}
                </div>
              </div>
            );
          })}
        </div>
      </div>
      {away && (
        <button type="button" className="jump" onClick={jump}>
          <Icon name="down" size={14} />
          {live ? "Jump to latest" : "Jump to the end"}
        </button>
      )}
    </div>
  );
}
