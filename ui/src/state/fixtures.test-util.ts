// Builders for the event log used by the reducer and stream tests. Every event carries all of
// its fields, as the server sends them.

import type {
  EventData,
  Ref,
  SessionConfig,
  SessionEvent,
  ShownNote,
  ToolCall,
  Unavailable,
  Usage,
} from "../api/types";
import { applyEvents, emptyTranscript, type Transcript } from "./transcript";

const config: SessionConfig = {
  model: "default",
  system_prompt: "",
  permission_mode: "auto",
  tools: null,
  features: {
    protocol: "auto",
    grounding: "constrain",
    repair: true,
    stall_guard: true,
    final_on_stall: true,
    repeat_guard: true,
    stall_hint: true,
    env_brief: true,
    full_listing: true,
    compaction: "elide_then_summarize",
    verify_completion: true,
    named_files: true,
    match_context: true,
    snapshots: true,
    web: false,
    memory: false,
    subagents: false,
  },
  budgets: {
    max_steps: 40,
    max_tokens: 400_000,
    max_seconds: 1800,
    tool_timeout_s: 120,
    max_tool_output_chars: 12_000,
    max_check_rounds: 2,
    max_subagent_steps: 15,
  },
  temperature: 0.2,
  seed: null,
};

const usage = (prompt: number, completion: number, cached: number): Usage => ({
  prompt_tokens: prompt,
  completion_tokens: completion,
  cached_tokens: cached,
});

/** Number a list of event bodies from seq 1. */
export function log(...bodies: EventData[]): SessionEvent[] {
  return bodies.map((data, at) => ({
    session_id: "ses_1",
    seq: at + 1,
    ts: new Date(Date.UTC(2026, 0, 1, 12, 0, at)).toISOString(),
    data,
  }));
}

export const ev = {
  created: (parent: string | null = null, at: number | null = null): EventData => ({
    type: "session.created",
    config,
    parent_id: parent,
    forked_at_seq: at,
  }),
  /** A session that asked for these MCP servers. */
  asking: (...mcp: string[]): EventData => ({
    type: "session.created",
    config: { ...config, features: { ...config.features, mcp } },
    parent_id: null,
    forked_at_seq: null,
  }),
  /** `tools` by name; one whose name ends in `!` changes something. */
  offered: (tools: string[], unavailable: Record<string, Unavailable> = {}): EventData => ({
    type: "tools.offered",
    tools: tools.map((name) => ({
      name: name.replace("!", ""),
      description: "",
      parameters: { type: "object" },
      mutating: name.endsWith("!"),
      idempotent: true,
      ref_params: {},
    })),
    unavailable,
  }),
  user: (
    id: string,
    text: string,
    delivery: "after_turn" | "next_step" | "interrupt" = "after_turn",
  ): EventData => ({
    type: "user.message",
    message_id: id,
    text,
    delivery,
    checks: [],
  }),
  delivered: (id: string): EventData => ({ type: "message.delivered", message_id: id }),
  runStarted: (run: string): EventData => ({ type: "run.started", run_id: run }),
  modelRequested: (call: string, run: string, step: number): EventData => ({
    type: "model.requested",
    call_id: call,
    run_id: run,
    step,
    endpoint: "default",
    model: "qwen2.5-coder-7b",
    protocol: "json",
    enforced: true,
    system_digest: "a",
    tools_digest: "b",
    messages_digest: "c",
    est_prompt_tokens: 900,
    grounded_params: 1,
  }),
  modelCompleted: (
    call: string,
    text: string,
    queueMs = 0,
    ttftMs: number | null = 300,
  ): EventData => ({
    type: "model.completed",
    call_id: call,
    text,
    reasoning: "",
    calls: [],
    finish_reason: "stop",
    usage: usage(1000, 50, 600),
    timing: { queue_ms: queueMs, ttft_ms: ttftMs, total_ms: 900 },
    slot: 0,
    cache: "hit",
    raw: null,
    parse_error: null,
  }),
  modelFailed: (call: string, kind: string): EventData => ({
    type: "model.failed",
    call_id: call,
    error: { kind, message: kind, retryable: true },
  }),
  toolRequested: (call: ToolCall, decision: "allow" | "ask" | "deny" = "allow"): EventData => ({
    type: "tool.requested",
    call,
    origin: "model",
    model_call_id: null,
    repairs: [],
    invalid: null,
    decision,
    rule: "",
  }),
  approvalRequested: (call: string): EventData => ({
    type: "approval.requested",
    call_id: call,
    summary: "edit_file src/a.py",
  }),
  approvalResolved: (
    call: string,
    decision: "allow" | "deny",
    scope: "once" | "session" = "once",
  ): EventData => ({
    type: "approval.resolved",
    call_id: call,
    decision,
    scope,
    note: "",
  }),
  toolStarted: (call: string, attempt = 1): EventData => ({
    type: "tool.started",
    call_id: call,
    attempt,
  }),
  memoryShown: (...notes: ShownNote[]): EventData => ({ type: "memory.shown", notes }),
  toolCompleted: (call: string, ok: boolean, output = "", refs: Ref[] = []): EventData => ({
    type: "tool.completed",
    call_id: call,
    ok,
    output,
    error: ok ? null : { kind: "denied", message: "denied", retryable: false },
    refs,
    duration_ms: 12,
    truncated: false,
    full_output_path: null,
  }),
  snapshot: (id: string | null, call: string | null, reason = ""): EventData => ({
    type: "workspace.snapshotted",
    snapshot_id: id,
    call_id: call,
    files_changed: id === null ? 0 : 1,
    reason,
  }),
  cancel: (): EventData => ({ type: "cancel.requested", reason: "user" }),
  runCompleted: (
    run: string,
    status: "completed" | "cancelled" | "failed" = "completed",
  ): EventData => ({
    type: "run.completed",
    run_id: run,
    status,
    final_text: "",
    verified: null,
    steps: 1,
    usage: usage(1000, 50, 600),
    duration_ms: 1500,
    error: null,
  }),
};

export const call = (
  id: string,
  name = "read_file",
  args: ToolCall["args"] = { path: "a.py" },
): ToolCall => ({
  call_id: id,
  name,
  args,
});

/** The transcript of a whole log. */
export const foldEvents = (events: readonly SessionEvent[]): Transcript =>
  applyEvents(emptyTranscript, events);
