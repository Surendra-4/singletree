// Wire types, mirrored field for field from `src/singletree/events.py` and the store records in
// `src/singletree/protocols.py`. The JSON is the same in the store, on the stream and in exports.

export type Protocol = "auto" | "native" | "json";
export type Delivery = "after_turn" | "next_step" | "interrupt";
export type RunStatus = "completed" | "failed" | "cancelled" | "stalled" | "budget_exhausted";
export type CacheOutcome = "hit" | "miss" | "n/a";
export type PermissionMode = "auto" | "ask" | "readonly";
export type SessionStatus = "idle" | "queued" | "running" | "waiting";
export type JsonValue =
  string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface Budgets {
  max_steps: number;
  max_tokens: number;
  max_seconds: number;
  tool_timeout_s: number;
  max_tool_output_chars: number;
  max_check_rounds: number;
  /** Model steps one sub-agent may take; they count against `max_steps`. */
  max_subagent_steps: number;
}

export interface Features {
  protocol: Protocol;
  grounding: "off" | "validate" | "constrain";
  repair: boolean;
  stall_guard: boolean;
  /** The second stall takes the tools away and asks for the answer. */
  final_on_stall: boolean;
  /** Also a stall: six calls in a row that each repeat an earlier call with its result. */
  repeat_guard: boolean;
  /** A stall note names the tools the model has not used in the run. */
  stall_hint: boolean;
  env_brief: boolean;
  /** `list_files` shows a small tree whole, whatever the depth asked for. */
  full_listing: boolean;
  compaction: "off" | "elide" | "elide_then_summarize";
  verify_completion: boolean;
  /** Before that, look for the files the request names, and say once when one is missing. */
  named_files: boolean;
  /** An `edit_file` text found more than once is told where each match is. */
  match_context: boolean;
  snapshots: boolean;
  /** Offer the web tools the server has on. */
  web: boolean;
  /** Notes kept across sessions, where the server keeps them. */
  memory: boolean;
  /** Offer `delegate`: a part of the task goes to a sub-agent with a fresh context. */
  subagents: boolean;
  /** The MCP servers asked for, by name. Left out when there are none. */
  mcp?: string[];
}

export interface SessionConfig {
  model: string;
  system_prompt: string;
  permission_mode: PermissionMode;
  tools: string[] | null;
  features: Features;
  budgets: Budgets;
  temperature: number;
  seed: number | null;
}

/** What `POST /v1/sessions` accepts as `config`: any subset, nested objects included. */
export type PartialSessionConfig = Partial<Omit<SessionConfig, "features" | "budgets">> & {
  features?: Partial<Features>;
  budgets?: Partial<Budgets>;
};

export interface Check {
  name: string;
  command: string;
  timeout_s?: number;
}

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
}

export interface Timing {
  queue_ms: number;
  ttft_ms: number | null;
  total_ms: number;
}

export interface ErrorInfo {
  kind: string;
  message: string;
  retryable: boolean;
}

export interface ToolCall {
  call_id: string;
  name: string;
  args: Record<string, JsonValue>;
}

export interface ProposedCall {
  call: ToolCall;
  repairs: string[];
  invalid: ErrorInfo | null;
}

export interface Ref {
  kind: string;
  value: string;
}

export interface SessionCreated {
  type: "session.created";
  config: SessionConfig;
  parent_id: string | null;
  forked_at_seq: number | null;
}

export interface UserMessage {
  type: "user.message";
  message_id: string;
  text: string;
  delivery: Delivery;
  checks: Check[];
}

export interface MessageDelivered {
  type: "message.delivered";
  message_id: string;
}

export interface RunStarted {
  type: "run.started";
  run_id: string;
}

/** A tool as a model is shown it, and what the harness has to know to run it. */
export interface ToolSpec {
  name: string;
  description: string;
  parameters: Record<string, JsonValue>;
  mutating: boolean;
  idempotent: boolean;
  ref_params: Record<string, string>;
}

/** Why a session that asked for a source of tools has none from it. */
export type Unavailable = "unreachable" | "pin_mismatch" | "not_configured";

/**
 * What a session is offered beyond the built-in tools from here on, recorded before a run's
 * first model call when it differs from the record before.
 */
export interface ToolsOffered {
  type: "tools.offered";
  tools: ToolSpec[];
  unavailable: Record<string, Unavailable>;
}

/** A note of an earlier session, as a new session was shown it. */
export interface ShownNote {
  id: string;
  text: string;
}

/** The notes a session was shown before its first model call. At most once, never empty. */
export interface MemoryShown {
  type: "memory.shown";
  notes: ShownNote[];
}

/** An event that a sub-agent's work leaves in the log as the agent's own work does. */
interface Delegable {
  /** The id of the `delegate` call whose sub-agent it belongs to. Left out on the agent's own. */
  delegation?: string;
}

export interface ModelRequested extends Delegable {
  type: "model.requested";
  call_id: string;
  run_id: string;
  step: number;
  endpoint: string;
  model: string;
  protocol: "native" | "json";
  enforced: boolean;
  system_digest: string;
  tools_digest: string;
  messages_digest: string;
  est_prompt_tokens: number;
  grounded_params: number;
}

export interface ModelCompleted extends Delegable {
  type: "model.completed";
  call_id: string;
  text: string;
  reasoning: string;
  calls: ProposedCall[];
  finish_reason: "stop" | "tool_calls" | "length";
  usage: Usage;
  timing: Timing;
  slot: number | null;
  cache: CacheOutcome;
  raw: string | null;
  parse_error: ErrorInfo | null;
}

export interface ModelFailed extends Delegable {
  type: "model.failed";
  call_id: string;
  error: ErrorInfo;
}

export interface ToolRequested extends Delegable {
  type: "tool.requested";
  call: ToolCall;
  origin: "model" | "harness";
  model_call_id: string | null;
  repairs: string[];
  invalid: ErrorInfo | null;
  decision: "allow" | "ask" | "deny";
  rule: string;
}

export interface ApprovalRequested extends Delegable {
  type: "approval.requested";
  call_id: string;
  summary: string;
}

export interface ApprovalResolved {
  type: "approval.resolved";
  call_id: string;
  decision: "allow" | "deny";
  scope: "once" | "session";
  note: string;
}

export interface ToolStarted extends Delegable {
  type: "tool.started";
  call_id: string;
  attempt: number;
}

export interface ToolCompleted extends Delegable {
  type: "tool.completed";
  call_id: string;
  ok: boolean;
  output: string;
  error: ErrorInfo | null;
  refs: Ref[];
  duration_ms: number;
  truncated: boolean;
  full_output_path: string | null;
}

export interface WorkspaceSnapshotted extends Delegable {
  type: "workspace.snapshotted";
  /** Null when the workspace could not be recorded at this point. */
  snapshot_id: string | null;
  call_id: string | null;
  files_changed: number;
  /** Why it was not recorded: "too_large" or "failed". Empty when it was. */
  reason: string;
  /** Files the call made or changed that no tool result had named. Absent in older logs. */
  refs?: Ref[];
}

export interface ContextCompacted extends Delegable {
  type: "context.compacted";
  strategy: "elide" | "summarize";
  elided_call_ids: string[];
  summary: string | null;
  summarized_upto_seq: number | null;
  tokens_before: number;
  tokens_after: number;
}

export interface GuardIntervened extends Delegable {
  type: "guard.intervened";
  kind: "stall" | "repair_limit" | "check_failed" | "empty_output" | "missing_file";
  note: string;
  /** A stall note with `final_only: true` took the tools away from the next step. */
  detail: Record<string, JsonValue>;
}

/** The files the request names, looked for once in a run before its final answer is accepted. */
export interface FilesProbed {
  type: "files.probed";
  names: string[];
  missing: string[];
  /** A missing name and up to two files of the same name elsewhere in the workspace. */
  found: Record<string, string[]>;
}

export interface CheckCompleted {
  type: "check.completed";
  name: string;
  ok: boolean;
  exit_code: number | null;
  output: string;
  duration_ms: number;
}

export interface CancelRequested {
  type: "cancel.requested";
  reason: string;
}

export interface RunCompleted {
  type: "run.completed";
  run_id: string;
  status: RunStatus;
  final_text: string;
  verified: boolean | null;
  steps: number;
  usage: Usage;
  duration_ms: number;
  error: ErrorInfo | null;
}

export type EventData =
  | SessionCreated
  | UserMessage
  | MessageDelivered
  | RunStarted
  | ModelRequested
  | ModelCompleted
  | ModelFailed
  | ToolRequested
  | ApprovalRequested
  | ApprovalResolved
  | ToolStarted
  | ToolCompleted
  | WorkspaceSnapshotted
  | ContextCompacted
  | GuardIntervened
  | FilesProbed
  | CheckCompleted
  | CancelRequested
  | RunCompleted
  | MemoryShown
  | ToolsOffered;

export interface SessionEvent {
  session_id: string;
  seq: number;
  ts: string;
  data: EventData;
}

/**
 * A piece of in-flight output. Never stored: a reader that missed it still gets the final event.
 * A `status` says where a model call stands: `queued` when it has to wait for a slot of the model
 * server, `retrying` when it waits because the server failed the call before it, `started` when it
 * goes through, `done` when it has ended.
 */
export interface Delta {
  type: "delta";
  kind: "text" | "reasoning" | "status";
  call_id: string;
  text: string;
  /** With `queued`: how many calls were waiting already. It is not sent again as they go. */
  ahead?: number;
}

export interface SessionRecord {
  id: string;
  tenant_id: string;
  title: string;
  status: SessionStatus;
  config: SessionConfig;
  head_seq: number;
  created_at: string;
  updated_at: string;
  parent_id: string | null;
  forked_at_seq: number | null;
}

/** How a run ended, as its `run.completed` says. */
export interface RunEnding {
  status: RunStatus;
  verified: boolean | null;
}

/** One session of a family, from `GET /v1/sessions/{session_id}/family`. */
export interface FamilyMember {
  id: string;
  /** Null for the first session, also when it is a fork whose parent was deleted. */
  parent_id: string | null;
  forked_at_seq: number | null;
  title: string;
  created_at: string;
  updated_at: string;
  status: SessionStatus;
  head_seq: number;
  /** The first message sent in the session itself, after its fork point. Cut to 200 characters. */
  first_message: string | null;
  /** That message's place in the session's log. */
  first_message_seq: number | null;
  /** How the run that answered it ended. */
  first_run: RunEnding | null;
  /** Of a fork: how the run ended that its parent went on with from the fork point. */
  left_run: RunEnding | null;
}

/** A session, every session forked from it, and the ones forked from those. */
export interface SessionFamily {
  root_id: string;
  /** There are more sessions than the server lists. */
  truncated: boolean;
  sessions: FamilyMember[];
}

export interface DirEntry {
  path: string;
  is_dir: boolean;
  size: number;
}

export interface FileChange {
  path: string;
  change: "added" | "modified" | "deleted";
}

// `GET /v1/meta`, as `src/singletree/server/schemas.py` defines it.
export interface ModelInfo {
  /** What a session's `config.model` refers to. */
  name: string;
  /** The model id sent to the model server. */
  model: string;
  backend: string;
  /** Null when neither the configuration nor the model server says. */
  context_window: number | null;
  slots: number | null;
}

/** The deployment's limits, as `src/singletree/config.py` defines them. */
export interface Limits {
  max_sessions_per_tenant: number;
  max_streams_per_tenant: number;
  max_active_sessions_per_tenant: number;
  max_queue_per_endpoint: number;
  requests_per_minute: number;
  max_message_chars: number;
  max_session_events: number;
  /** The most a session's budgets and a check's timeout may ask for. */
  max_steps: number;
  max_run_seconds: number;
  max_tool_timeout_s: number;
  max_tool_output_chars: number;
  max_check_timeout_s: number;
  max_subagent_steps: number;
  /** The most completion checks one message may bring. Older servers have no such limit. */
  max_checks_per_message?: number;
  /** The most characters a note may have (`[memory]`). Older servers do not say. */
  max_note_chars?: number;
}

export interface Meta {
  version: string;
  models: ModelInfo[];
  auth: "api_key" | "none" | "oidc";
  default_config: SessionConfig;
  limits: Limits;
  /** Which web tools a session may ask for. */
  web: { fetch: boolean; search: boolean };
  /** Whether a session may ask for notes kept across sessions. */
  memory: boolean;
  /** The MCP servers the operator configured. */
  mcp: McpServer[];
}

export interface McpServer {
  name: string;
  /**
   * The tools a session would be offered now, by the names the model calls them, which are
   * `<server>_<tool>`. None while the server is away or its tools are not the approved ones.
   */
  tools: string[];
}

/** A note that a tenant's sessions keep across sessions, from `/v1/memories`. */
export interface Note {
  id: string;
  tenant_id: string;
  text: string;
  created_at: string;
  written_by: "model" | "user";
  /** The session it was saved in. Null for one the user added. */
  session_id: string | null;
}

export interface ApiErrorBody {
  error: { kind: string; message: string };
}
