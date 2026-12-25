// One tool call: a single line (verb, target, duration, outcome) that opens to the arguments,
// the output and, for edits and writes, a diff. A pending approval sits directly under its line.

import { memo, useEffect, useState } from "react";
import type { JsonValue } from "../api/types";
import { formatDuration, summarizeTool } from "../format";
import { useApp } from "../state/app";
import type { StepItem, ToolItem } from "../state/transcript";
import { DiffView } from "./DiffView";
import { Icon, type IconName } from "./Icon";

type Tone = "ok" | "fail" | "wait" | "run" | "idle";

function outcome(item: ToolItem): { tone: Tone; text: string } {
  if (item.invalid) return { tone: "fail", text: "invalid call" };
  switch (item.state) {
    case "awaiting_approval":
      return { tone: "wait", text: "needs approval" };
    case "approved":
      return { tone: "run", text: "approved" };
    case "running":
      return {
        tone: "run",
        text: item.attempt > 1 ? `running, attempt ${item.attempt}` : "running",
      };
    case "ok":
      return {
        tone: "ok",
        text: item.durationMs === null ? "done" : formatDuration(item.durationMs),
      };
    case "failed": {
      const kind = item.error?.kind;
      if (kind === "denied") return { tone: "fail", text: "denied" };
      if (kind === "cancelled") return { tone: "idle", text: "stopped" };
      if (kind === "interrupted") return { tone: "fail", text: "interrupted" };
      return { tone: "fail", text: "failed" };
    }
    default:
      return item.decision === "deny"
        ? { tone: "fail", text: "denied" }
        : { tone: "idle", text: "queued" };
  }
}

const TONE_ICON: Partial<Record<Tone, IconName>> = { ok: "check", fail: "close", wait: "alert" };

/** Seconds since `since`, ticking while mounted. */
function Elapsed({ since }: { since: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const ms = Math.max(0, now - new Date(since).getTime());
  return <span className="num">{formatDuration(Math.floor(ms / 1000) * 1000)}</span>;
}

function argText(value: JsonValue): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

/** Arguments the diff already shows are left out of the argument list. */
const IN_DIFF: Record<string, readonly string[]> = {
  edit_file: ["old_text", "new_text"],
  write_file: ["content"],
};

function ToolDetail({
  item,
  live,
  onLocate,
}: {
  item: ToolItem;
  live: boolean;
  onLocate: (seq: number) => void;
}) {
  const snapshots = useApp((s) => s.open?.transcript.snapshots);
  const hidden = IN_DIFF[item.name] ?? [];
  const args = Object.entries(item.args).filter(([key]) => !hidden.includes(key));
  const snapshot = item.snapshotId ? snapshots?.find((s) => s.id === item.snapshotId) : undefined;
  const text = (key: string) => {
    const value = item.args[key];
    return typeof value === "string" ? value : "";
  };

  return (
    <div className="tool-detail">
      {item.repairs.length > 0 && (
        <section className="detail-block is-harness">
          <h4>Repaired by the harness before running</h4>
          <ul className="repairs">
            {item.repairs.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </section>
      )}
      {item.invalid && (
        <section className="detail-block is-fail">
          <h4>Why the call could not run: {item.invalid.kind.replaceAll("_", " ")}</h4>
          <p>{item.invalid.message}</p>
        </section>
      )}
      {args.length > 0 && (
        <section className="detail-block">
          <h4>Arguments</h4>
          <dl className="args">
            {args.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{argText(value)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      {item.name === "edit_file" && (
        <section className="detail-block">
          <h4>Change</h4>
          <DiffView before={text("old_text")} after={text("new_text")} />
        </section>
      )}
      {item.name === "write_file" && (
        <section className="detail-block">
          <h4>Content written</h4>
          <DiffView before="" after={text("content")} />
        </section>
      )}
      {(item.output !== "" || item.state === "running") && (
        <section className="detail-block">
          <h4>
            Output
            {item.truncated && item.fullOutputPath && (
              <span className="detail-aside">
                {" "}
                (cut short, the full text is in {item.fullOutputPath})
              </span>
            )}
          </h4>
          <pre className="output">{item.output || (live ? "Waiting for output…" : "")}</pre>
        </section>
      )}
      {item.error && !item.invalid && (
        <section className="detail-block is-fail">
          <h4>Error: {item.error.kind.replaceAll("_", " ")}</h4>
          <p>{item.error.message}</p>
        </section>
      )}
      <p className="detail-foot">
        <span>
          {item.origin === "harness" ? "Called by the harness. " : ""}
          {item.decision === "allow"
            ? "Allowed"
            : item.decision === "ask"
              ? "Needed approval"
              : "Denied"}
          {item.rule ? ` by rule “${item.rule}”` : ""}.
          {item.approval?.status === "allowed" &&
            ` You allowed it ${item.approval.scope === "session" ? "for this session" : "once"}.`}
          {item.approval?.status === "denied" && " You denied it."}
          {item.approval?.note ? ` Note: “${item.approval.note}”.` : ""}
        </span>
        {snapshot && (
          <button type="button" className="link-btn" onClick={() => onLocate(snapshot.seq)}>
            Show the workspace after this call
          </button>
        )}
      </p>
    </div>
  );
}

function ApprovalBlock({ item }: { item: ToolItem }) {
  const approve = useApp((s) => s.approve);
  const [sent, setSent] = useState(false);
  const answer = (decision: "allow" | "deny", scope: "once" | "session") => {
    setSent(true);
    void approve(item.callId, decision, scope).finally(() => setSent(false));
  };
  return (
    <fieldset className="approval" disabled={sent}>
      <legend className="sr-only">Approval needed</legend>
      <p className="approval-ask">
        <Icon name="alert" />
        <span>
          <strong>Waiting for your approval.</strong> This call runs only if you allow it:{" "}
          <code>{item.approval?.summary || item.name}</code>
        </span>
      </p>
      <div className="approval-actions">
        <button type="button" className="btn btn-primary" onClick={() => answer("allow", "once")}>
          Allow once
        </button>
        <button type="button" className="btn" onClick={() => answer("allow", "session")}>
          Allow for this session
        </button>
        <button type="button" className="btn btn-danger" onClick={() => answer("deny", "once")}>
          Deny
        </button>
      </div>
    </fieldset>
  );
}

export const ToolRow = memo(function ToolRow({
  item,
  step,
  expanded,
  live,
  onToggle,
  onLocate,
}: {
  item: ToolItem;
  /** The model step that made this call, when that step had nothing else to show. */
  step: StepItem | null;
  expanded: boolean | undefined;
  /** False when the transcript shows a past point of the session. */
  live: boolean;
  onToggle: (key: string, next: boolean) => void;
  onLocate: (seq: number) => void;
}) {
  const summary = summarizeTool(item.name, item.args);
  const { tone, text } = outcome(item);
  const pending = item.approval?.status === "pending";
  // A call that waits for approval shows what it would do without being asked.
  const isOpen = expanded ?? pending;
  const icon = TONE_ICON[tone];
  const harness = item.origin === "harness";

  return (
    <div className={`tool tool-${tone}${harness ? " is-harness" : ""}${isOpen ? " is-open" : ""}`}>
      <button
        type="button"
        className="tool-row"
        aria-expanded={isOpen}
        onClick={() => onToggle(item.key, !isOpen)}
      >
        <span className="tool-chevron">
          <Icon name="chevron" size={12} />
        </span>
        <span className="tool-verb">{summary.verb}</span>
        <span className="tool-target">{summary.target}</span>
        {summary.detail && <span className="tool-aside">{summary.detail}</span>}
        {harness && <span className="tag tag-spot">harness</span>}
        {item.repairs.length > 0 && (
          <span className="tag tag-spot" title={item.repairs.join("\n")}>
            <Icon name="wrench" size={12} />
            repaired
          </span>
        )}
        {step?.error && <span className="tag tag-fail">model {step.error.kind}</span>}
        <span className={`tool-status tone-${tone}`}>
          {tone === "run" && <span className="mark mark-running" aria-hidden="true" />}
          {icon && <Icon name={icon} size={14} />}
          {item.state === "failed" && item.durationMs !== null && item.durationMs > 0 && (
            <span className="tool-took num">{formatDuration(item.durationMs)}</span>
          )}
          {item.state === "running" && live ? (
            <Elapsed since={item.ts} />
          ) : (
            <span className="num">{text}</span>
          )}
        </span>
      </button>
      {pending && live && <ApprovalBlock item={item} />}
      {pending && !live && (
        <p className="approval-past">At this point the call was waiting for approval.</p>
      )}
      {isOpen && <ToolDetail item={item} live={live} onLocate={onLocate} />}
    </div>
  );
});
