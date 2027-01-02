// The one place that turns a session's event log into what the transcript shows.
//
// `applyEvents` and `applyDeltas` are pure: the same log always folds to the same transcript.
// Durable events are applied strictly in seq order: a seq at or below the last one seen is
// ignored (a reconnect repeats events), and applying stops at a seq that skips ahead, which the
// server's stream never does.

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
  ShownNote,
  Timing,
  ToolCompleted,
  Unavailable,
  Usage,
} from "../api/types";

export interface UserItem {
  kind: "user";
  key: string;
  /** Where the message sits in the log: its delivery point once delivered, else where it was sent. */
  seq: number;
  /** Where the message was sent. */
  sentSeq: number;
  /** A run was open when it was sent, so the agent went on working before it was delivered. */
  sentDuringRun: boolean;
  ts: string;
  messageId: string;
  text: string;
  delivery: Delivery;
  checks: Check[];
  delivered: boolean;
  /** When it reached the model; `ts` stays the time it was sent. */
  deliveredTs: string | null;
  /** Set on the message that opens a run, so the margin can number the run. */
  runNo: number | null;
}

export interface StepItem {
  kind: "step";
  key: string;
  /** The `delegate` call whose sub-agent took the step. Null for the agent's own. */
  delegation: string | null;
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
  /**
   * How many calls were ahead when this one began to wait for a slot of the model server. Null
   * when it does not wait: it has its slot, it has ended, or the server never said.
   */
  queuedBehind: number | null;
  finishReason: "stop" | "tool_calls" | "length" | null;
  usage: Usage | null;
  timing: Timing | null;
  cache: CacheOutcome | null;
  slot: number | null;
  parseError: ErrorInfo | null;
  error: ErrorInfo | null;
}

type ToolState = "proposed" | "awaiting_approval" | "approved" | "running" | "ok" | "failed";

interface Approval {
  status: "pending" | "allowed" | "denied";
  summary: string;
  scope: "once" | "session";
  note: string;
}

export interface ToolItem {
  kind: "tool";
  key: string;
  /** The `delegate` call whose sub-agent made the call. Null for the agent's own. */
  delegation: string | null;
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
  output: string;
  error: ErrorInfo | null;
  durationMs: number | null;
  truncated: boolean;
  fullOutputPath: string | null;
  /** The record of the files as the call left them; a delegation has that of its sub-agent. */
  snapshotId: string | null;
  /** Why the workspace was not recorded after this call, when it was not. */
  notRecorded: string | null;
  /** The text of the note a `forget` call names, when the log showed it to the session. */
  noteText: string | null;
  /** The MCP server's tool this is a call of. Null for a tool of Singletree's own. */
  source: SourceTool | null;
  /** The last event the log holds about the call: its result, or the workspace record after it. */
  endSeq: number | null;
}

export interface SourceTool {
  server: string;
  /** The tool's own name, without the server's in front. */
  tool: string;
  /** It changes something, which is outside the workspace: no record of the files follows. */
  mutating: boolean;
}

type Note =
  | {
      /** Servers the session asked for and had no tools from, from here on. */
      type: "unavailable";
      servers: Record<string, Unavailable>;
    }
  | {
      type: "guard";
      guard: "stall" | "repair_limit" | "check_failed" | "empty_output" | "missing_file";
      /** The note took the tools away from the next step and asked for the final answer. */
      finalOnly: boolean;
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
  /** The `delegate` call whose sub-agent the note is about. Null for the agent's own. */
  delegation: string | null;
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

interface OpenRun {
  runNo: number;
  steps: number;
  queueMs: number;
  ttftMs: number | null;
  /** The run's opening message has not been placed yet, so the next delivery gets the number. */
  unnumbered: boolean;
  /** The model server failed the last call, and the harness has not made the next one yet. */
  serverAway: boolean;
}

/** A point where the workspace was recorded, or where recording it was tried and did not work. */
export interface Snapshot {
  seq: number;
  /** Null when the workspace could not be recorded. */
  id: string | null;
  /** Why not: "too_large" or "failed". Empty when it was recorded. */
  reason: string;
}

export type RecordedSnapshot = Snapshot & { id: string };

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
  /**
   * When the session last moved on: the time of the newest event other than a message being
   * queued. Whatever an open run is doing now, it has been doing since then.
   */
  movedAt: string | null;
  /** Tool call ids waiting for the user's decision, oldest first. */
  pendingApprovals: string[];
  snapshots: Snapshot[];
  /** Every message id the log has shown, so optimistic copies can be dropped. */
  messageIds: ReadonlySet<string>;
  /** Position of each step and tool item in `items`, by `step:<call_id>` / `tool:<call_id>`. */
  index: ReadonlyMap<string, number>;
  /** The notes of earlier sessions that the session was shown. Null when it was shown none. */
  shown: { seq: number; notes: readonly ShownNote[] } | null;
  /** The text of every note the log has shown the session, by id. */
  noteTexts: ReadonlyMap<string, string>;
  /** The offered tools that change something, by name, as the newest record has them. */
  changing: ReadonlySet<string>;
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
  movedAt: null,
  pendingApprovals: [],
  snapshots: [],
  messageIds: new Set(),
  index: new Map(),
  shown: null,
  noteTexts: new Map(),
  changing: new Set(),
  stale: new Set(),
};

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
  movedAt: string | null;
  pendingApprovals: string[];
  snapshots: Snapshot[];
  messageIds: Set<string>;
  index: Map<string, number>;
  shown: Transcript["shown"];
  noteTexts: Map<string, string>;
  changing: Set<string>;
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
    index: new Map(state.index),
    noteTexts: new Map(state.noteTexts),
    changing: new Set(state.changing),
    stale: new Set(state.stale),
  };
}

function push(draft: Draft, item: Item, indexKey?: string): void {
  if (indexKey) draft.index.set(indexKey, draft.items.length);
  draft.items.push(item);
}

/** The log is gapless, so an event about something it never introduced means a broken log. */
function orphan(draft: Draft, what: string): void {
  console.warn(`singletree: event ${draft.lastSeq} refers to ${what}, which the log never opened`);
}

function patchStep(draft: Draft, callId: string, patch: (item: StepItem) => StepItem): void {
  const at = draft.index.get(`step:${callId}`);
  const item = at === undefined ? undefined : draft.items[at];
  if (at !== undefined && item?.kind === "step") draft.items[at] = patch(item);
  else orphan(draft, `model call ${callId}`);
}

function patchTool(draft: Draft, callId: string, patch: (item: ToolItem) => ToolItem): void {
  const at = draft.index.get(`tool:${callId}`);
  const item = at === undefined ? undefined : draft.items[at];
  if (at !== undefined && item?.kind === "tool") draft.items[at] = patch(item);
  else orphan(draft, `tool call ${callId}`);
}

/**
 * The MCP server's tool a name stands for: the model calls it `<server>_<tool>`, where the
 * server is one the session asked for. A server's name can have `_` in it too, so the longest
 * that fits is taken.
 */
function sourceOf(draft: Draft, name: string): SourceTool | null {
  const [server] = (draft.config?.features.mcp ?? [])
    .filter((asked) => name.startsWith(`${asked}_`))
    .sort((a, b) => b.length - a.length);
  if (server === undefined) return null;
  return { server, tool: name.slice(server.length + 1), mutating: draft.changing.has(name) };
}

/** Keeps the texts of the notes that a memory tool's result names: `remember` and `recall`. */
function learnNotes(noteTexts: Map<string, string>, tool: ToolItem, result: ToolCompleted): void {
  for (const { kind, value } of result.refs) {
    if (kind !== "note") continue;
    const listed = `- ${value}: `;
    const text =
      tool.name === "remember"
        ? tool.args.text
        : result.output
            .split("\n")
            .find((line) => line.startsWith(listed))
            ?.slice(listed.length);
    if (typeof text === "string") noteTexts.set(value, text);
  }
}

/**
 * Failures that do not mean that the model server is away: a message stopped the call, or the call
 * waits for a slot (see `slotWait`).
 */
const NOT_AWAY = new Set(["interrupted", "queue_full"]);

function ingest(draft: Draft, event: SessionEvent): void {
  const { seq, ts, data } = event;
  const key = `e${seq}`;
  draft.lastSeq = seq;
  if (data.type !== "user.message") draft.movedAt = ts;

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
        sentDuringRun: draft.run !== null,
        ts,
        messageId: data.message_id,
        text: data.text,
        delivery: data.delivery,
        checks: data.checks,
        delivered: false,
        deliveredTs: null,
        runNo: null,
      });
      break;

    case "message.delivered": {
      const at = draft.queued.findIndex((m) => m.messageId === data.message_id);
      const message = draft.queued[at];
      if (!message) {
        orphan(draft, `message ${data.message_id}`);
        break;
      }
      draft.queued.splice(at, 1);
      const opensRun = draft.run?.unnumbered === true;
      if (draft.run && opensRun) draft.run = { ...draft.run, unnumbered: false };
      push(draft, {
        ...message,
        seq,
        delivered: true,
        deliveredTs: ts,
        runNo: opensRun && draft.run ? draft.run.runNo : null,
      });
      break;
    }

    case "run.started":
      draft.runCount += 1;
      draft.cancelRequested = false;
      draft.run = {
        runNo: draft.runCount,
        steps: 0,
        queueMs: 0,
        ttftMs: null,
        unnumbered: true,
        serverAway: false,
      };
      break;

    case "model.requested":
      if (draft.run) {
        // A sub-agent numbers its own steps.
        const steps = data.delegation ? draft.run.steps : Math.max(draft.run.steps, data.step);
        draft.run = { ...draft.run, steps, serverAway: false };
      }
      push(
        draft,
        {
          kind: "step",
          key,
          delegation: data.delegation ?? null,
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
          queuedBehind: null,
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
          queueMs: draft.run.queueMs + data.timing.queue_ms,
          ttftMs: draft.run.ttftMs ?? data.timing.ttft_ms,
        };
      }
      patchStep(draft, data.call_id, (step) => ({
        ...step,
        text: data.text,
        reasoning: data.reasoning,
        streaming: false,
        queuedBehind: null,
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
      if (draft.run) {
        const serverAway = data.error.retryable && !NOT_AWAY.has(data.error.kind);
        draft.run = { ...draft.run, serverAway };
      }
      // A server that does not even say what it can do fails a call that was never requested.
      if (!draft.index.has(`step:${data.call_id}`)) break;
      patchStep(draft, data.call_id, (step) => ({
        ...step,
        streaming: false,
        queuedBehind: null,
        error: data.error,
      }));
      break;

    case "tool.requested":
      push(
        draft,
        {
          kind: "tool",
          key,
          delegation: data.delegation ?? null,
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
          notRecorded: null,
          noteText:
            data.call.name === "forget" && typeof data.call.args.id === "string"
              ? (draft.noteTexts.get(data.call.args.id) ?? null)
              : null,
          source: sourceOf(draft, data.call.name),
          endSeq: null,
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
      }));
      break;

    case "tool.completed":
      // A call that is closed without an answer (cancelled, denied) is no longer pending.
      draft.pendingApprovals = draft.pendingApprovals.filter((id) => id !== data.call_id);
      patchTool(draft, data.call_id, (tool) => {
        learnNotes(draft.noteTexts, tool, data);
        return {
          ...tool,
          state: data.ok ? "ok" : "failed",
          output: data.output,
          error: data.error,
          durationMs: data.duration_ms,
          truncated: data.truncated,
          fullOutputPath: data.full_output_path,
          endSeq: seq,
        };
      });
      break;

    case "workspace.snapshotted": {
      draft.snapshots.push({ seq, id: data.snapshot_id, reason: data.reason });
      const record = {
        snapshotId: data.snapshot_id,
        notRecorded: data.snapshot_id === null ? data.reason : null,
      };
      if (data.call_id) {
        patchTool(draft, data.call_id, (tool) => ({ ...tool, ...record, endSeq: seq }));
      }
      // The delegation a sub-agent's call belongs to leaves the files as that call did.
      if (data.delegation) {
        patchTool(draft, data.delegation, (tool) => ({ ...tool, ...record }));
      }
      break;
    }

    case "memory.shown":
      draft.shown = { seq, notes: data.notes };
      for (const note of data.notes) draft.noteTexts.set(note.id, note.text);
      break;

    case "tools.offered":
      // It holds Singletree's own tools too, those the session asked for.
      draft.changing = new Set(data.tools.filter((spec) => spec.mutating).map((spec) => spec.name));
      if (Object.keys(data.unavailable).length > 0) {
        const note = { type: "unavailable", servers: data.unavailable } as const;
        push(draft, { kind: "note", key, delegation: null, seq, ts, note });
      }
      break;

    case "context.compacted":
      push(draft, {
        kind: "note",
        key,
        delegation: data.delegation ?? null,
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
        delegation: data.delegation ?? null,
        seq,
        ts,
        note: {
          type: "guard",
          guard: data.kind,
          finalOnly: data.detail.final_only === true,
          text: data.note,
        },
      });
      break;

    case "check.completed":
      push(draft, {
        kind: "note",
        key,
        delegation: null,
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
        const note = { type: "cancel", reason: data.reason } as const;
        push(draft, { kind: "note", key, delegation: null, seq, ts, note });
      }
      break;

    case "run.completed": {
      const run = draft.run;
      push(draft, {
        kind: "run",
        key,
        seq,
        ts,
        runNo: run?.runNo ?? draft.runCount,
        status: data.status,
        verified: data.verified,
        steps: data.steps,
        usage: data.usage,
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

/** Fold durable events into the transcript. Repeats and overlaps are skipped. */
export function applyEvents(state: Transcript, events: readonly SessionEvent[]): Transcript {
  let draft: Draft | null = null;
  for (const event of events) {
    const lastSeq = draft?.lastSeq ?? state.lastSeq;
    if (event.seq <= lastSeq) continue;
    if (event.seq > lastSeq + 1) break;
    draft ??= draftOf(state);
    ingest(draft, event);
  }
  return draft ?? state;
}

/** Fold live output into the step it belongs to. Deltas for calls the log has closed are dropped. */
export function applyDeltas(state: Transcript, deltas: readonly Delta[]): Transcript {
  let draft: Draft | null = null;
  for (const delta of deltas) {
    if (delta.text === "") continue;
    const at = (draft?.index ?? state.index).get(`step:${delta.call_id}`);
    const item = at === undefined ? undefined : (draft?.items ?? state.items)[at];
    if (at === undefined || item?.kind !== "step" || !item.streaming) continue;
    if (delta.kind === "status") {
      const queuedBehind = delta.text === "queued" ? (delta.ahead ?? 0) : null;
      if (queuedBehind === item.queuedBehind) continue;
      draft ??= draftOf(state);
      draft.items[at] = { ...item, queuedBehind };
      continue;
    }
    const staleKey = `${delta.call_id}:${delta.kind}`;
    const replace = (draft?.stale ?? state.stale).has(staleKey);
    const grow = (before: string) => (replace ? delta.text : before + delta.text);
    draft ??= draftOf(state);
    // A call that writes has its slot, also when the word that it got one was lost.
    const writing = { ...item, queuedBehind: null };
    draft.items[at] =
      delta.kind === "text"
        ? { ...writing, text: grow(item.text) }
        : { ...writing, reasoning: grow(item.reasoning) };
    if (replace) draft.stale.delete(staleKey);
  }
  return draft ?? state;
}

/**
 * Call when the stream (re)connects. The server then sends the in-flight output merged per call,
 * so what is on screen is kept until that arrives and is replaced by it, not appended to. That a
 * call waits for a slot is not kept: the server says it again if it is still so, and says nothing
 * if the call has got its slot in the meantime.
 */
export function markLiveStale(state: Transcript): Transcript {
  const stale = new Set<string>();
  let items: Item[] | null = null;
  for (const [at, item] of state.items.entries()) {
    if (item.kind === "step" && item.streaming) {
      if (item.text) stale.add(`${item.callId}:text`);
      if (item.reasoning) stale.add(`${item.callId}:reasoning`);
      if (item.queuedBehind !== null) {
        items ??= state.items.slice();
        items[at] = { ...item, queuedBehind: null };
      }
    }
  }
  if (items === null && stale.size === 0 && state.stale.size === 0) return state;
  return { ...state, items: items ?? state.items, stale };
}

/** The session's status as the log implies it, for the open session (the list uses the record). */
export function statusOf(state: Transcript): SessionStatus {
  if (state.pendingApprovals.length > 0) return "waiting";
  if (state.run) return "running";
  if (state.queued.length > 0) return "queued";
  return "idle";
}

/**
 * How many calls were ahead when the open run's model call began to wait for a slot of the model
 * server. Null when it does not wait for one. A call that the full queue turned away waits too,
 * until the harness makes it again: nothing says how many are ahead of it, so that is 0.
 */
export function slotWait({ run, items }: Transcript): number | null {
  const last = items.at(-1);
  if (run === null || last?.kind !== "step") return null;
  if (last.streaming) return last.queuedBehind;
  return last.error?.kind === "queue_full" ? 0 : null;
}

/**
 * Whether the open run waits for a model server that failed its last call. The log says it, so the
 * `retrying` status of the stream, which is about a call that is not in the log yet, adds nothing.
 */
export const serverWait = ({ run, cancelRequested }: Transcript): boolean =>
  run?.serverAway === true && !cancelRequested;

/**
 * `statusOf`, as the interface shows it. A run that waits for a slot of the model server, or for the
 * server itself, is `running` to the server. Here it is queued: nothing works on it meanwhile.
 */
export const shownStatusOf = (state: Transcript): SessionStatus =>
  slotWait(state) === null && !serverWait(state) ? statusOf(state) : "queued";

/**
 * What the log says about the workspace at `seq`: the newest snapshot event at or before it.
 * It may be one that failed to record; an older snapshot is not the workspace at that point.
 */
export function snapshotAt(snapshots: readonly Snapshot[], seq: number): Snapshot | null {
  let found: Snapshot | null = null;
  for (const snapshot of snapshots) {
    if (snapshot.seq > seq) break;
    found = snapshot;
  }
  return found;
}

export const isRecorded = (snapshot: Snapshot | null): snapshot is RecordedSnapshot =>
  snapshot !== null && snapshot.id !== null;
