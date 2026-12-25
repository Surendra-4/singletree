// How raw values from the log are worded on screen.

import type { JsonValue, SessionEvent } from "./api/types";

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes} min ${String(Math.round(seconds - minutes * 60)).padStart(2, "0")} s`;
}

/** Time that is still passing, in whole seconds so that it ticks evenly. */
export function formatElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds} s`;
  return `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, "0")} s`;
}

export function formatTokens(count: number): string {
  if (count < 1000) return String(count);
  if (count < 100_000) return `${(count / 1000).toFixed(1)}k`;
  if (count < 1_000_000) return `${Math.round(count / 1000)}k`;
  return `${(count / 1_000_000).toFixed(1)}M`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function formatClock(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatRelative(iso: string, now: number): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const minutes = Math.floor((now - then) / 60_000);
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `${days} d`;
  return new Date(then).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** Share of prompt tokens the server did not have to process again, as a whole percentage. */
export function cachedShare(cached: number, prompt: number): string | null {
  return prompt > 0 ? `${Math.round((cached / prompt) * 100)}%` : null;
}

export interface ToolSummary {
  verb: string;
  target: string;
  detail: string;
}

const text = (value: JsonValue | undefined): string =>
  typeof value === "string"
    ? value
    : value === undefined || value === null
      ? ""
      : JSON.stringify(value);

const firstLine = (value: string): string => {
  const line = value.split("\n", 1)[0] ?? "";
  return value.includes("\n") ? `${line} …` : line;
};

/** One line for a tool call: what it does and to what. */
export function summarizeTool(name: string, args: Record<string, JsonValue>): ToolSummary {
  switch (name) {
    case "list_files":
      return {
        verb: "List",
        target: text(args.path) || ".",
        detail: !args.path || args.path === "." ? "the whole workspace" : "",
      };
    case "read_file": {
      const start = typeof args.start_line === "number" ? args.start_line : null;
      const count = typeof args.max_lines === "number" ? args.max_lines : null;
      const detail =
        start !== null && count !== null
          ? `lines ${start}–${start + count - 1}`
          : start !== null && start > 1
            ? `from line ${start}`
            : "";
      return { verb: "Read", target: text(args.path), detail };
    }
    case "search": {
      const where = text(args.glob) || text(args.path);
      return {
        verb: "Search",
        target: `“${text(args.pattern)}”`,
        detail: where ? `in ${where}` : "",
      };
    }
    case "write_file": {
      const lines = typeof args.content === "string" ? args.content.split("\n").length : 0;
      return {
        verb: "Write",
        target: text(args.path),
        detail: lines ? `${lines} line${lines === 1 ? "" : "s"}` : "",
      };
    }
    case "edit_file":
      return {
        verb: "Edit",
        target: text(args.path),
        detail: args.replace_all === true ? "every match" : "",
      };
    case "run":
      return { verb: "Run", target: firstLine(text(args.command)), detail: "" };
    default:
      return { verb: name, target: firstLine(JSON.stringify(args)), detail: "" };
  }
}

/** Why a workspace snapshot is missing, from the event's `reason`. */
export function notRecordedWhy(reason: string): string {
  if (reason === "too_large") return "it is over the snapshot size limit";
  if (reason === "failed") return "recording it failed";
  return reason || "no reason given";
}

export type TickKind =
  | "run"
  | "step"
  | "tool"
  | "user"
  | "harness"
  | "wait"
  | "fail"
  | "snapshot"
  | "unrecorded"
  | "minor";

export interface Tick {
  seq: number;
  ts: string;
  kind: TickKind;
  label: string;
  /** Section number of the run or step the event belongs to, e.g. "2.3". */
  section: string;
  /** Set on the event that opens a run. */
  runNo: number | null;
}

/** One entry per event for the timeline: how tall its tick is and what the handle says on it. */
export function ticksOf(events: readonly SessionEvent[]): Tick[] {
  let runNo = 0;
  let section = "";
  const tools = new Map<string, string>();
  const ticks: Tick[] = [];

  for (const { seq, ts, data } of events) {
    let kind: TickKind = "minor";
    let label: string;
    let opens: number | null = null;
    switch (data.type) {
      case "session.created":
        label = data.parent_id ? "Session forked" : "Session created";
        break;
      case "user.message":
        kind = "user";
        label = `Message: ${firstLine(data.text)}`;
        break;
      case "message.delivered":
        label = "Message delivered to the model";
        break;
      case "run.started":
        runNo += 1;
        section = String(runNo);
        opens = runNo;
        kind = "run";
        label = `Run ${runNo} started`;
        break;
      case "model.requested":
        section = `${runNo}.${data.step}`;
        kind = "step";
        label = "Model call";
        break;
      case "model.completed":
        label = data.calls.length > 0 ? "Model proposed a tool call" : "Model answered";
        break;
      case "model.failed":
        kind = "fail";
        label = `Model call failed: ${data.error.kind}`;
        break;
      case "tool.requested": {
        const summary = summarizeTool(data.call.name, data.call.args);
        const words = `${summary.verb} ${summary.target}`.trim();
        tools.set(data.call.call_id, words);
        kind = data.invalid ? "fail" : "tool";
        label = data.invalid ? `Invalid call: ${words}` : words;
        break;
      }
      case "approval.requested":
        kind = "wait";
        label = `Approval requested: ${data.summary}`;
        break;
      case "approval.resolved":
        label = data.decision === "allow" ? "Approval given" : "Approval denied";
        break;
      case "tool.started":
        label = `Started: ${tools.get(data.call_id) ?? "tool"}`;
        break;
      case "tool.completed":
        kind = data.ok ? "minor" : "fail";
        label = `${data.ok ? "Finished" : "Failed"}: ${tools.get(data.call_id) ?? "tool"}`;
        break;
      case "workspace.snapshotted":
        if (data.snapshot_id === null) {
          kind = "unrecorded";
          label = `Workspace not recorded: ${notRecordedWhy(data.reason)}`;
          break;
        }
        kind = "snapshot";
        label = `Workspace snapshot, ${data.files_changed} file${data.files_changed === 1 ? "" : "s"} changed`;
        break;
      case "context.compacted":
        kind = "harness";
        label = "Context compacted";
        break;
      case "guard.intervened":
        kind = "harness";
        label = `Harness note: ${data.kind.replace("_", " ")}`;
        break;
      case "check.completed":
        kind = data.ok ? "harness" : "fail";
        label = `Check ${data.name} ${data.ok ? "passed" : "failed"}`;
        break;
      case "cancel.requested":
        kind = "harness";
        label = "Stop requested";
        break;
      case "run.completed":
        kind = data.status === "completed" ? "run" : "fail";
        label = `Run ${runNo} ${data.status.replace("_", " ")}`;
        break;
    }
    ticks.push({ seq, ts, kind, label, section, runNo: opens });
    // What happens between runs (a message waiting for the next one) belongs to no section.
    if (data.type === "run.completed") section = "";
  }
  return ticks;
}

/** A section number in words: "1" is a run, "1.7" a step of it. */
export function sectionWords(section: string): string {
  if (section === "") return "";
  return section.includes(".") ? `Step ${section}` : `Run ${section}`;
}

/**
 * The last event of the section that the event at `seq` belongs to. A margin number means the
 * step as it ended (its answer, its tool calls, the run's close if it was the last step), so
 * going to "1.2" or forking from it takes all of 1.2.
 */
export function sectionEnd(ticks: readonly Tick[], seq: number): number {
  const section = ticks[seq - 1]?.section;
  let end = seq;
  while (section !== undefined && ticks[end]?.section === section) end += 1;
  return end;
}
