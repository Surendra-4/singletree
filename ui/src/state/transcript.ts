// The one place that turns a session's event log into what the transcript shows.
//
// `applyEvents` and `applyDeltas` are pure: the same log always folds to the same transcript,
// which is what lets the scrubber show the session "as of event N" by folding a prefix.
// Durable events are applied strictly in seq order: a seq at or below the last one seen is
// ignored (replays and reconnects repeat events), and one that arrives early is held until
// the gap before it is filled.

import type {
  CacheOutcome,
  Check,
  Delivery,
  Delta,
  ErrorInfo,
  JsonValue,
  RunStatus,
  SessionConfig,
  SessionEvent,
  SessionStatus,
  Timing,
  Usage,
} from "../api/types";

export interface UserItem {
  kind: "user";
  key: string;
  /** Where the message sits in the log: its delivery point once delivered, else where it was sent. */
  seq: number;
  sentSeq: number;
  ts: string;
  messageId: string;
  text: string;
  delivery: Delivery;
  checks: Check[];
  delivered: boolean;
  /** Set on the message that opens a run, so the margin can number the run. */
  runNo: number | null;
}

export interface StepItem {
  kind: "step";
  key: string;
  seq: number;
  ts: string;
  callId: string;
  runNo: number;
  stepNo: number;
  model: string;
  protocol: "native" | "json";
  enforced: boolean;
  groundedParams: number;
  text: string;
  reasoning: string;
  /** The model call is still in flight; `text` and `reasoning` hold the deltas so far. */
  streaming: boolean;
  finishReason: "stop" | "tool_calls" | "length" | null;
  usage: Usage | null;
  timing: Timing | null;
  cache: CacheOutcome | null;
  slot: number | null;
  parseError: ErrorInfo | null;
  error: ErrorInfo | null;
}

export type ToolState = "proposed" | "awaiting_approval" | "approved" | "running" | "ok" | "failed";

export interface Approval {
  status: "pending" | "allowed" | "denied";
  summary: string;
  scope: "once" | "session";
  note: string;
}

export interface ToolItem {
  kind: "tool";
  key: string;
  seq: number;
  ts: string;
  callId: string;
  name: string;
  args: Record<string, JsonValue>;
  origin: "model" | "harness";
  repairs: string[];
  invalid: ErrorInfo | null;
  decision: "allow" | "ask" | "deny";
  rule: string;
  approval: Approval | null;
  state: ToolState;
  attempt: number;
  /** Final output once completed; the live tool output while it runs. */
  output: string;
  error: ErrorInfo | null;
  durationMs: number | null;
  truncated: boolean;
  fullOutputPath: string | null;
  snapshotId: string | null;
  filesChanged: number;
}

export type Note =
  | {
      type: "guard";
      guard: "stall" | "repair_limit" | "check_failed" | "empty_output";
      text: string;
    }
  | {
      type: "compaction";
      strategy: "elide" | "summarize";
      tokensBefore: number;
      tokensAfter: number;
      elided: number;
      summary: string | null;
    }
  | {
      type: "check";
      name: string;
      ok: boolean;
      exitCode: number | null;
      output: string;
      durationMs: number;
    }
  | { type: "cancel"; reason: string };

export interface NoteItem {
  kind: "note";
  key: string;
  seq: number;
  ts: string;
  note: Note;
}

export interface RunItem {
  kind: "run";
  key: string;
  seq: number;
  ts: string;
  runNo: number;
  status: RunStatus;
  verified: boolean | null;
  steps: number;
  usage: Usage;
  durationMs: number;
  error: ErrorInfo | null;
  /** Summed over the run's model calls. */
  queueMs: number;
  /** Time to first token of the run's first model call. */
  ttftMs: number | null;
}

export type Item = UserItem | StepItem | ToolItem | NoteItem | RunItem;

export interface OpenRun {
  runId: string;
  runNo: number;
  startedTs: string;
  steps: number;
  usage: Usage;
  queueMs: number;
  ttftMs: number | null;
  /** The run's opening message has not been placed yet, so the next delivery gets the number. */
  unnumbered: boolean;
}

export interface Snapshot {
  seq: number;
  id: string;
  callId: string | null;
  filesChanged: number;
}

export interface Transcript {
  lastSeq: number;
  config: SessionConfig | null;
  parentId: string | null;
  forkedAtSeq: number | null;
  items: Item[];
  /** Sent but not yet delivered to the model, oldest first. */
  queued: UserItem[];
  run: OpenRun | null;
  runCount: number;
  cancelRequested: boolean;
  /** Tool call ids waiting for the user's decision, oldest first. */
  pendingApprovals: string[];
  snapshots: Snapshot[];
  /** Every message id the log has shown, so optimistic copies can be dropped. */
  messageIds: ReadonlySet<string>;
  /** Events that arrived ahead of a gap, by seq. */
  held: ReadonlyMap<number, SessionEvent>;
  /** Position of each step and tool item in `items`, by `step:<call_id>` / `tool:<call_id>`. */
  index: ReadonlyMap<string, number>;
  /** Live buffers whose next delta replaces them instead of extending them (after a reconnect). */
  stale: ReadonlySet<string>;
}

export const emptyTranscript: Transcript = {
  lastSeq: 0,
  config: null,
  parentId: null,
  forkedAtSeq: null,
  items: [],
  queued: [],
  run: null,
  runCount: 0,
  cancelRequested: false,
  pendingApprovals: [],
  snapshots: [],
  messageIds: new Set(),
  held: new Map(),
  index: new Map(),
  stale: new Set(),
};

const ZERO_USAGE: Usage = { prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0 };

interface Draft {
  lastSeq: number;
  config: SessionConfig | null;
  parentId: string | null;
  forkedAtSeq: number | null;
  items: Item[];
  queued: UserItem[];
  run: OpenRun | null;
  runCount: number;
  cancelRequested: boolean;
  pendingApprovals: string[];
  snapshots: Snapshot[];
  messageIds: Set<string>;
  held: Map<number, SessionEvent>;
  index: Map<string, number>;
  stale: Set<string>;
}

function draftOf(state: Transcript): Draft {
  return {
    ...state,
    items: state.items.slice(),
    queued: state.queued.slice(),
    pendingApprovals: state.pendingApprovals.slice(),
    snapshots: state.snapshots.slice(),
    messageIds: new Set(state.messageIds),
    held: new Map(state.held),
    index: new Map(state.index),
    stale: new Set(state.stale),
  };
}

function push(draft: Draft, item: Item, indexKey?: string): void {
  if (indexKey) draft.index.set(indexKey, draft.items.length);
  draft.items.push(item);
}

function patchStep(draft: Draft, callId: string, patch: (item: StepItem) => StepItem): void {
  const at = draft.index.get(`step:${callId}`);
  const item = at === undefined ? undefined : draft.items[at];
  if (at !== undefined && item?.kind === "step") draft.items[at] = patch(item);
}

function patchTool(draft: Draft, callId: string, patch: (item: ToolItem) => ToolItem): void {
  const at = draft.index.get(`tool:${callId}`);
  const item = at === undefined ? undefined : draft.items[at];
  if (at !== undefined && item?.kind === "tool") draft.items[at] = patch(item);
}

function addUsage(a: Usage, b: Usage): Usage {
  return {
    prompt_tokens: a.prompt_tokens + b.prompt_tokens,
    completion_tokens: a.completion_tokens + b.completion_tokens,
    cached_tokens: a.cached_tokens + b.cached_tokens,
  };
}

function ingest(draft: Draft, event: SessionEvent): void {
  const { seq, ts, data } = event;
  const key = `e${seq}`;
  draft.lastSeq = seq;

  switch (data.type) {
    case "session.created":
      draft.config = data.config;
      draft.parentId = data.parent_id;
      draft.forkedAtSeq = data.forked_at_seq;
      break;

    case "user.message":
      draft.messageIds.add(data.message_id);
      draft.queued.push({
        kind: "user",
        key: `m:${data.message_id}`,
        seq,
        sentSeq: seq,
        ts,
        messageId: data.message_id,
        text: data.text,
        delivery: data.delivery,
        checks: data.checks,
        delivered: false,
        runNo: null,
      });
      break;

    case "message.delivered": {
      const at = draft.queued.findIndex((m) => m.messageId === data.message_id);
      const message = draft.queued[at];
      if (!message) break;
      draft.queued.splice(at, 1);
      const opensRun = draft.run?.unnumbered === true;
      if (draft.run && opensRun) draft.run = { ...draft.run, unnumbered: false };
      push(draft, {
        ...message,
        seq,
        delivered: true,
        runNo: opensRun && draft.run ? draft.run.runNo : null,
      });
      break;
    }

    case "run.started":
      draft.runCount += 1;
      draft.cancelRequested = false;
      draft.run = {
        runId: data.run_id,
        runNo: draft.runCount,
        startedTs: ts,
        steps: 0,
        usage: ZERO_USAGE,
        queueMs: 0,
        ttftMs: null,
        unnumbered: true,
      };
      break;

    case "model.requested":
      if (draft.run) draft.run = { ...draft.run, steps: Math.max(draft.run.steps, data.step) };
      push(
        draft,
        {
          kind: "step",
          key,
          seq,
          ts,
          callId: data.call_id,
          runNo: draft.run?.runNo ?? draft.runCount,
          stepNo: data.step,
          model: data.model,
          protocol: data.protocol,
          enforced: data.enforced,
          groundedParams: data.grounded_params,
          text: "",
          reasoning: "",
          streaming: true,
          finishReason: null,
          usage: null,
          timing: null,
          cache: null,
          slot: null,
          parseError: null,
          error: null,
        },
        `step:${data.call_id}`,
      );
      break;

    case "model.completed":
      draft.stale.delete(`${data.call_id}:text`);
      draft.stale.delete(`${data.call_id}:reasoning`);
      if (draft.run) {
        draft.run = {
          ...draft.run,
          usage: addUsage(draft.run.usage, data.usage),
          queueMs: draft.run.queueMs + data.timing.queue_ms,
          ttftMs: draft.run.ttftMs ?? data.timing.ttft_ms,
        };
      }
      patchStep(draft, data.call_id, (step) => ({
        ...step,
        text: data.text,
        reasoning: data.reasoning,
        streaming: false,
        finishReason: data.finish_reason,
        usage: data.usage,
        timing: data.timing,
        cache: data.cache,
        slot: data.slot,
        parseError: data.parse_error,
      }));
      break;

    case "model.failed":
      draft.stale.delete(`${data.call_id}:text`);
      draft.stale.delete(`${data.call_id}:reasoning`);
      patchStep(draft, data.call_id, (step) => ({ ...step, streaming: false, error: data.error }));
      break;

    case "tool.requested":
      push(
        draft,
        {
          kind: "tool",
          key,
          seq,
          ts,
          callId: data.call.call_id,
          name: data.call.name,
          args: data.call.args,
          origin: data.origin,
          repairs: data.repairs,
          invalid: data.invalid,
          decision: data.decision,
          rule: data.rule,
          approval: null,
          state: "proposed",
          attempt: 1,
          output: "",
          error: null,
          durationMs: null,
          truncated: false,
          fullOutputPath: null,
          snapshotId: null,
          filesChanged: 0,
        },
        `tool:${data.call.call_id}`,
      );
      break;

    case "approval.requested":
      if (!draft.pendingApprovals.includes(data.call_id)) draft.pendingApprovals.push(data.call_id);
      patchTool(draft, data.call_id, (tool) => ({
        ...tool,
        state: "awaiting_approval",
        approval: { status: "pending", summary: data.summary, scope: "once", note: "" },
      }));
      break;

    case "approval.resolved":
      draft.pendingApprovals = draft.pendingApprovals.filter((id) => id !== data.call_id);
      patchTool(draft, data.call_id, (tool) => ({
        ...tool,
        state: data.decision === "allow" ? "approved" : tool.state,
        approval: {
          status: data.decision === "allow" ? "allowed" : "denied",
          summary: tool.approval?.summary ?? "",
          scope: data.scope,
          note: data.note,
        },
      }));
      break;

    case "tool.started":
      patchTool(draft, data.call_id, (tool) => ({
        ...tool,
        state: "running",
        attempt: data.attempt,
        output: "",
      }));
      break;

    case "tool.completed":
      draft.stale.delete(`${data.call_id}:tool_output`);
      // A call that is closed without an answer (cancelled, denied) is no longer pending.
      draft.pendingApprovals = draft.pendingApprovals.filter((id) => id !== data.call_id);
      patchTool(draft, data.call_id, (tool) => ({
        ...tool,
        state: data.ok ? "ok" : "failed",
        output: data.output,
        error: data.error,
        durationMs: data.duration_ms,
        truncated: data.truncated,
        fullOutputPath: data.full_output_path,
      }));
      break;

    case "workspace.snapshotted":
      draft.snapshots.push({
        seq,
        id: data.snapshot_id,
        callId: data.call_id,
        filesChanged: data.files_changed,
      });
      if (data.call_id) {
        patchTool(draft, data.call_id, (tool) => ({
          ...tool,
          snapshotId: data.snapshot_id,
          filesChanged: data.files_changed,
        }));
      }
      break;

    case "context.compacted":
      push(draft, {
        kind: "note",
        key,
        seq,
        ts,
        note: {
          type: "compaction",
          strategy: data.strategy,
          tokensBefore: data.tokens_before,
          tokensAfter: data.tokens_after,
          elided: data.elided_call_ids.length,
          summary: data.summary,
        },
      });
      break;

    case "guard.intervened":
      push(draft, {
        kind: "note",
        key,
        seq,
        ts,
        note: { type: "guard", guard: data.kind, text: data.note },
      });
      break;

    case "check.completed":
      push(draft, {
        kind: "note",
        key,
        seq,
        ts,
        note: {
          type: "check",
          name: data.name,
          ok: data.ok,
          exitCode: data.exit_code,
          output: data.output,
          durationMs: data.duration_ms,
        },
      });
      break;

    case "cancel.requested":
      if (draft.run) {
        draft.cancelRequested = true;
        push(draft, { kind: "note", key, seq, ts, note: { type: "cancel", reason: data.reason } });
      }
      break;

    case "run.completed": {
      const run = draft.run;
      const reported = data.usage.prompt_tokens + data.usage.completion_tokens > 0;
      // A model call the run ended under (cancelled, budget) never gets its own closing event.
      for (let at = draft.items.length - 1; at >= 0; at -= 1) {
        const item = draft.items[at];
        if (!item || item.kind === "run") break;
        if (item.kind === "step" && item.streaming) draft.items[at] = { ...item, streaming: false };
      }
      push(draft, {
        kind: "run",
        key,
        seq,
        ts,
        runNo: run?.runNo ?? draft.runCount,
        status: data.status,
        verified: data.verified,
        steps: data.steps || (run?.steps ?? 0),
        usage: reported ? data.usage : (run?.usage ?? ZERO_USAGE),
        durationMs: data.duration_ms,
        error: data.error,
        queueMs: run?.queueMs ?? 0,
        ttftMs: run?.ttftMs ?? null,
      });
      draft.run = null;
      draft.cancelRequested = false;
      draft.pendingApprovals = [];
      draft.stale.clear();
      break;
    }
  }
}

/** Fold durable events into the transcript. Safe to call with repeats, overlaps and gaps. */
export function applyEvents(state: Transcript, events: readonly SessionEvent[]): Transcript {
  let draft: Draft | null = null;
  for (const event of events) {
    const lastSeq = draft?.lastSeq ?? state.lastSeq;
    if (event.seq <= lastSeq) continue;
    draft ??= draftOf(state);
    if (event.seq > lastSeq + 1) {
      draft.held.set(event.seq, event);
      continue;
    }
    ingest(draft, event);
    for (
      let next = draft.held.get(draft.lastSeq + 1);
      next;
      next = draft.held.get(draft.lastSeq + 1)
    ) {
      draft.held.delete(next.seq);
      ingest(draft, next);
    }
  }
  return draft ?? state;
}

/** Fold live output into the items it belongs to. Deltas for calls the log has closed are dropped. */
export function applyDeltas(state: Transcript, deltas: readonly Delta[]): Transcript {
  let draft: Draft | null = null;
  for (const delta of deltas) {
    if (delta.kind === "status" || delta.text === "") continue;
    const kind = delta.kind;
    const indexKey = kind === "tool_output" ? `tool:${delta.call_id}` : `step:${delta.call_id}`;
    const at = (draft?.index ?? state.index).get(indexKey);
    if (at === undefined) continue;
    const item = (draft?.items ?? state.items)[at];
    if (!item) continue;
    const staleKey = `${delta.call_id}:${kind}`;
    const replace = (draft?.stale ?? state.stale).has(staleKey);
    const grow = (before: string) => (replace ? delta.text : before + delta.text);

    if (item.kind === "step" && item.streaming && kind !== "tool_output") {
      draft ??= draftOf(state);
      draft.items[at] =
        kind === "text"
          ? { ...item, text: grow(item.text) }
          : { ...item, reasoning: grow(item.reasoning) };
    } else if (item.kind === "tool" && item.state === "running" && kind === "tool_output") {
      draft ??= draftOf(state);
      draft.items[at] = { ...item, output: grow(item.output) };
    } else {
      continue;
    }
    if (replace) draft.stale.delete(staleKey);
  }
  return draft ?? state;
}

/**
 * Call when the stream (re)connects. The server then sends the in-flight output merged per call,
 * so what is on screen is kept until that arrives and is replaced by it, not appended to.
 */
export function markLiveStale(state: Transcript): Transcript {
  const stale = new Set<string>();
  for (const item of state.items) {
    if (item.kind === "step" && item.streaming) {
      if (item.text) stale.add(`${item.callId}:text`);
      if (item.reasoning) stale.add(`${item.callId}:reasoning`);
    } else if (item.kind === "tool" && item.state === "running" && item.output) {
      stale.add(`${item.callId}:tool_output`);
    }
  }
  if (stale.size === 0 && state.stale.size === 0) return state;
  return { ...state, stale };
}

export function foldEvents(events: readonly SessionEvent[]): Transcript {
  return applyEvents(emptyTranscript, events);
}

/** The session's status as the log implies it, for the open session (the list uses the record). */
export function statusOf(state: Transcript): SessionStatus {
  if (state.pendingApprovals.length > 0) return "waiting";
  if (state.run) return "running";
  if (state.queued.length > 0) return "queued";
  return "idle";
}

/** The newest snapshot taken at or before `seq`, if any. */
export function snapshotAt(snapshots: readonly Snapshot[], seq: number): Snapshot | null {
  let found: Snapshot | null = null;
  for (const snapshot of snapshots) {
    if (snapshot.seq > seq) break;
    found = snapshot;
  }
  return found;
}
