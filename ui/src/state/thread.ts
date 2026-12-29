// The chat thread's view model: which blocks the folded log produces, in order. A user message
// is a bubble. Everything the agent did between two bubbles is one agent block: its tool calls
// summed up in one sentence, its answer, the files it changed and how its run ended. What a
// sub-agent did stands inside the call that started it, as the server's fold keeps it.
//
// `buildThread` runs on every transcript change. It passes over the items once, and a bubble or
// a finished agent block whose items are the same objects as the last time is returned as the
// same object. The reducer keeps the identity of an item it did not touch, so only the block that
// is still growing is built again and a memoised component skips all the others.

import type {
  Check,
  Delivery,
  ErrorInfo,
  RunStatus,
  ShownNote,
  Unavailable,
} from "../api/types";
import { cachedShare, firstWords, summarizeTool } from "../format";
import type { OutboxMessage } from "./app";
import {
  type Item,
  type NoteItem,
  type RunItem,
  type Snapshot,
  type StepItem,
  serverWait,
  slotWait,
  type ToolItem,
  type Transcript,
  type UserItem,
} from "./transcript";

/** A piece of a sentence. `code` marks a file name or a command, to be set in the code font. */
export interface Part {
  text: string;
  code: boolean;
}

export interface UserBlock {
  kind: "user";
  key: string;
  messageId: string;
  text: string;
  delivery: Delivery;
  /** The completion checks sent with it. Empty for a message the log does not hold yet. */
  checks: Check[];
  /**
   * `delivered`: the model has it. `queued`: the server has it, the model not yet.
   * `sending`: posted from this tab and not in the log yet. `failed`: the post did not get through.
   */
  state: "delivered" | "queued" | "sending" | "failed";
  /** Why the post failed. */
  failure: string | null;
  /** Its place in the log: where it was delivered, or where it was sent while it is queued. */
  seq: number | null;
  sentAt: string | null;
  /**
   * Where a fork must end to hold everything before this message and not the message: the event
   * before the one that sent it. Null for a message that is not in the log, and for one sent
   * while a run was open: the agent then worked on between the sending and the delivery, so no
   * prefix of the log holds what the thread shows above the bubble without the message.
   * The server can still refuse the fork when the workspace was not recorded at that point.
   */
  editSeq: number | null;
}

/** Where a forked session leaves its parent's history: everything above was copied from it. */
export interface ForkBlock {
  kind: "fork";
  key: string;
  parentId: string;
  atSeq: number;
}

/** The notes of earlier sessions that the session was shown before its first model call. */
export interface NotesBlock {
  kind: "notes";
  key: string;
  seq: number;
  notes: readonly ShownNote[];
}

/**
 * `proposed`: asked for and not started. `waiting`: needs the user's approval. `invalid` and
 * `denied` calls never ran. `failed`: any other call that did not end well.
 */
export type CallOutcome =
  "proposed" | "waiting" | "running" | "ok" | "failed" | "invalid" | "denied";

export interface Thought {
  reasoning: string;
  text: string;
}

export interface ToolEntry {
  kind: "tool";
  key: string;
  /** Where the call was asked for. */
  seq: number;
  /** The call as the log has it: arguments, repairs, approval, output, error, duration. */
  item: ToolItem;
  outcome: CallOutcome;
  /** The call in words, in the tense of its outcome: "Read `a.py`", "Tried to read `a.py`". */
  label: Part[];
  /** The harness made the call on its own. The summary leaves such calls out. */
  byHarness: boolean;
  /** The step that proposed the call. Null for a call the harness made. */
  stepNo: number | null;
  /** What that step reasoned and said, on the first call it proposed. */
  thought: Thought | null;
  /**
   * Whether the workspace was recorded after the call. Null when the log holds no record of
   * either kind: the call does not change files, never ran, is still open, or the session
   * takes no snapshots.
   */
  recorded: boolean | null;
  /**
   * The point right after the call, to fork from or to view the files at. Null while the call
   * is open and when the workspace could not be recorded there.
   */
  afterSeq: number | null;
  /** Of a `delegate` call that started its sub-agent: the sub-agent's own lines. */
  sub: Entry[] | null;
}

/** A step that proposed no tool call and has something to read besides the block's answer. */
export interface StepEntry {
  kind: "step";
  key: string;
  seq: number;
  stepNo: number;
  reasoning: string;
  /** What the step said, unless that is the block's answer. */
  text: string;
  streaming: boolean;
  /** Why the model call failed. */
  error: ErrorInfo | null;
  /** Why the model's output could not be used. */
  parseError: ErrorInfo | null;
}

export interface NoteEntry {
  kind: "note";
  key: string;
  seq: number;
  note: Exclude<NoteItem["note"], { type: "check" | "unavailable" }>;
}

export interface CheckResult {
  key: string;
  name: string;
  /** The check's command, from the message that set it. */
  command: string | null;
  ok: boolean;
  exitCode: number | null;
  output: string;
  durationMs: number;
}

/** The result of a completion check after which the agent went back to work. */
export interface CheckEntry {
  kind: "check";
  key: string;
  seq: number;
  check: CheckResult;
}

export type Entry = ToolEntry | StepEntry | NoteEntry | CheckEntry;

export interface Summary {
  parts: Part[];
  /** The same sentence as one string, for a screen reader. */
  text: string;
}

export interface Answer {
  key: string;
  text: string;
  streaming: boolean;
  /** A limit on the model's output cut it off: this is as much of it as there is. */
  cut: boolean;
  /** The harness took the tools away and asked for this as the final answer. */
  forced: boolean;
}

/**
 * What an open run is doing. `preparing`: nothing is in flight, the harness is between steps.
 * `waiting_for_slot`: the model call waits for a slot of the model server, with `ahead` calls
 * before it when it began to. `waiting_for_server`: the model server failed the last call, and the
 * harness waits to make the next one. `thinking`: a model call is in flight and has written no
 * answer text. `running_tool` also covers a call that is about to start.
 */
export type Status = (
  | { kind: "preparing" | "waiting_for_server" | "thinking" | "writing" | "stopping" }
  | { kind: "waiting_for_slot"; ahead: number }
  | { kind: "running_tool" | "waiting_for_approval"; call: ToolEntry }
  | { kind: "checking"; check: Check }
) & {
  /** It is a sub-agent that does it; `stepNo` is then its own. */
  subAgent?: true;
  /** The run's newest step. Null before its first model call. */
  stepNo: number | null;
  /** When this began: the time of the newest event that moved the run on. */
  since: string | null;
};

export interface ChangedFile {
  path: string;
  /** `written` when a `write_file` call touched it, `edited` when only `edit_file` calls did. */
  change: "written" | "edited";
}

export interface Changes {
  /**
   * The files that successful `write_file` and `edit_file` calls name, first touched first. A
   * `run` call can change files that the log does not name: only a diff shows those.
   */
  files: ChangedFile[];
  /** The snapshot before the block's first change. Null when that point was not recorded. */
  before: string | null;
  /** The snapshot after its last change. Null when that point was not recorded. */
  after: string | null;
  /**
   * Nothing had changed the workspace before this block, so `before` is null because there is
   * no earlier record. A diff asked for without one counts every file in `after` as added.
   */
  noEarlierRecord: boolean;
}

export interface RunResult {
  key: string;
  status: RunStatus;
  verified: boolean | null;
  error: ErrorInfo | null;
  steps: number;
  /** Prompt and completion tokens of the whole run. */
  tokens: number;
  /** The share of the prompt tokens that came from the cache, as "71%". Null when unknown. */
  cachedShare: string | null;
  ttftMs: number | null;
  queueMs: number;
  durationMs: number;
}

export interface AgentBlock {
  kind: "agent";
  key: string;
  /** The servers the session asked for and had no tools from, as this run began: why, by name. */
  unavailable: Record<string, Unavailable>;
  /** The block's first and last event in the log. Null while an open run has logged nothing. */
  seqStart: number | null;
  seqEnd: number | null;
  /** What happened, in log order, without the answer and the last round of checks. */
  entries: Entry[];
  /**
   * The work line. Null when the agent called no tool and did no reasoning: an answer alone
   * is not work, and its run's facts open from the answer's actions.
   */
  summary: Summary | null;
  /**
   * How long the work took: from the delivery of the block's message to the run's end or to
   * the next delivery. Null for a block that has no such end, as while it is active.
   */
  elapsedMs: number | null;
  /** What the block's last step said, if that step proposed no tool call. */
  answer: Answer | null;
  /** Null unless the run is open and this is its newest block. */
  status: Status | null;
  /** Null when the block holds no call that the log says changed the workspace. */
  changes: Changes | null;
  /** The results of the completion checks run after the block's last step. */
  checks: CheckResult[];
  /** How the run ended, on the block it ended in. */
  result: RunResult | null;
  /** Where "fork from here" forks: the end of the run. Null on a block no run ended in. */
  forkSeq: number | null;
}

export type Block = UserBlock | AgentBlock | ForkBlock | NotesBlock;

// ---------------------------------------------------------------------------- wording

interface Wording {
  did: string;
  doing: string;
  todo: string;
  one: string;
  many: string;
}

const WORDING = new Map<string, Wording>([
  [
    "list_files",
    { did: "listed", doing: "listing", todo: "list", one: "a folder", many: "folders" },
  ],
  ["read_file", { did: "read", doing: "reading", todo: "read", one: "a file", many: "files" }],
  [
    "search",
    {
      did: "searched for",
      doing: "searching for",
      todo: "search for",
      one: "a pattern",
      many: "patterns",
    },
  ],
  ["write_file", { did: "wrote", doing: "writing", todo: "write", one: "a file", many: "files" }],
  ["edit_file", { did: "edited", doing: "editing", todo: "edit", one: "a file", many: "files" }],
  ["run", { did: "ran", doing: "running", todo: "run", one: "a command", many: "commands" }],
  [
    "web_search",
    {
      did: "searched the web for",
      doing: "searching the web for",
      todo: "search the web for",
      one: "a query",
      many: "queries",
    },
  ],
  [
    "web_fetch",
    { did: "read", doing: "reading", todo: "read", one: "a web page", many: "web pages" },
  ],
  ["remember", { did: "saved", doing: "saving", todo: "save", one: "a note", many: "notes" }],
  [
    "recall",
    {
      did: "searched the notes for",
      doing: "searching the notes for",
      todo: "search the notes for",
      one: "a query",
      many: "queries",
    },
  ],
  ["forget", { did: "forgot", doing: "forgetting", todo: "forget", one: "a note", many: "notes" }],
  [
    "delegate",
    { did: "delegated", doing: "delegating", todo: "delegate", one: "a task", many: "tasks" },
  ],
]);

/** Tools that change what the server keeps and no file, so no record of the files follows them. */
const OUTSIDE_WORKSPACE = new Set(["remember", "forget"]);

/** The call changes something that is not in the workspace: a note, or an MCP server's own. */
const changesElsewhere = ({ name, source }: ToolItem): boolean =>
  source ? source.mutating : OUTSIDE_WORKSPACE.has(name);

const OTHER_TOOL: Wording = {
  did: "called",
  doing: "calling",
  todo: "call",
  one: "a tool",
  many: "tools",
};

type Tense = "did" | "tried" | "doing" | "wants";

const plain = (text: string): Part => ({ text, code: false });
const code = (text: string): Part => ({ text, code: true });

function verb(name: string, tense: Tense): string {
  const wording = WORDING.get(name) ?? OTHER_TOOL;
  if (tense === "tried") return `tried to ${wording.todo}`;
  if (tense === "wants") return `wants to ${wording.todo}`;
  return wording[tense];
}

/** What a call acts on, as its arguments name it. Null when they name nothing. */
function subjectOf({ name, args, noteText }: ToolItem): Part | null {
  if (!WORDING.has(name)) return code(name);
  const { target } = summarizeTool(name, args);
  if (name === "list_files") return target === "." ? plain("the workspace") : code(target);
  // The pattern and the queries come back in quotation marks, which the code font would only
  // repeat.
  if (name === "search") return args.pattern ? plain(target) : null;
  if (name === "web_search" || name === "recall") return target === "" ? null : plain(target);
  if (name === "remember") return target === "" ? null : plain(`the note ${target}`);
  // Its argument is an id, which says nothing to a person.
  if (name === "forget") {
    return noteText === null ? null : plain(`the note “${firstWords(noteText)}”`);
  }
  if (name === "delegate") return target === "" ? null : plain(`“${target}”`);
  return target === "" ? null : code(target);
}

/**
 * One clause for calls of one tool: the subject if they share one, else how many there are. A
 * tool of an MCP server is named by its own name and the server's.
 */
function clause(
  { name, source }: Pick<ToolItem, "name" | "source">,
  tense: Tense,
  subjects: readonly (Part | null)[],
): Part[] {
  const times = subjects.length > 1 ? ` ${subjects.length} times` : "";
  if (source) {
    const { server, tool } = source;
    return [plain(`${verb("", tense)} `), code(tool), plain(` on ${server}${times}`)];
  }
  const distinct = new Set(subjects.map((subject) => subject?.text)).size;
  const wording = WORDING.get(name) ?? OTHER_TOOL;
  // Delegations are counted, also when their tasks read alike.
  const several = name === "delegate" ? subjects.length : distinct;
  if (several > 1) return [plain(`${verb(name, tense)} ${several} ${wording.many}`)];
  return [plain(`${verb(name, tense)} `), subjects[0] ?? plain(wording.one), plain(times)];
}

/** Join neighbouring plain parts and start with a capital letter. */
function sentence(parts: readonly Part[]): Part[] {
  const joined: Part[] = [];
  for (const part of parts) {
    const last = joined.at(-1);
    if (part.text === "") continue;
    if (last && !last.code && !part.code) last.text += part.text;
    else joined.push({ ...part });
  }
  const first = joined[0];
  if (first && !first.code) first.text = first.text.charAt(0).toUpperCase() + first.text.slice(1);
  return joined;
}

// ---------------------------------------------------------------------------- tool calls

function outcomeOf(item: ToolItem): CallOutcome {
  if (item.state === "ok" || item.state === "running") return item.state;
  if (item.invalid) return "invalid";
  if (item.approval?.status === "denied" || item.error?.kind === "denied") return "denied";
  if (item.state === "failed") return "failed";
  return item.state === "awaiting_approval" ? "waiting" : "proposed";
}

/**
 * How the summary and the label word a call. A call that did not end well is one the agent
 * "tried to" make, with one exception: a command that exited with a non-zero code did run, so
 * it "ran", and its entry says how it ended.
 */
function tenseOf(item: ToolItem): Tense {
  const outcome = outcomeOf(item);
  if (outcome === "ok" || (item.name === "run" && item.error?.kind === "exit_code")) return "did";
  // A sub-agent that gave up did work all the same; a blank task started none.
  const gaveUp = item.name === "delegate" && outcome === "failed";
  if (gaveUp && item.error?.kind !== "invalid_arguments") return "did";
  if (outcome === "running" || item.state === "approved") return "doing";
  if (outcome === "waiting") return "wants";
  if (outcome === "proposed") return item.decision === "allow" ? "doing" : "wants";
  return "tried";
}

/** The file a call wrote or edited, if it did. */
function writtenPath({ name, state, args }: ToolItem): string | null {
  const writes = name === "write_file" || name === "edit_file";
  return writes && state === "ok" && typeof args.path === "string" ? args.path : null;
}

/** The log says the call changed the workspace: it names the file, or records the files after. */
const changesWorkspace = (item: ToolItem): boolean =>
  writtenPath(item) !== null || item.snapshotId !== null || item.notRecorded !== null;

/** A call in words, in the tense of where it stands: "Read `a.py`", "Wants to run `pytest -q`". */
export const callLabel = (item: ToolItem): Part[] =>
  sentence(clause(item, tenseOf(item), [subjectOf(item)]));

function toolEntry(
  item: ToolItem,
  step: StepItem | null,
  thought: Thought | null,
  sub: Entry[] | null,
): ToolEntry {
  return {
    kind: "tool",
    key: item.key,
    seq: item.seq,
    item,
    outcome: outcomeOf(item),
    label: callLabel(item),
    byHarness: item.origin === "harness",
    stepNo: step?.stepNo ?? null,
    thought,
    recorded: item.snapshotId !== null ? true : item.notRecorded !== null ? false : null,
    afterSeq: item.notRecorded === null && !changesElsewhere(item) ? item.endSeq : null,
    sub,
  };
}

// ---------------------------------------------------------------------------- the work line

/** Consecutive calls of one tool that ended the same way: one clause of the summary. */
interface Stretch {
  name: string;
  source: ToolItem["source"];
  tense: Tense;
  subjects: (Part | null)[];
  steps: number[];
}

const MAX_CLAUSES = 3;

/**
 * The work line over `entries`: all of a block's, or the ones up to a point of it. Past the third
 * clause it says how many more steps there were: the steps that proposed the calls it leaves out.
 * An answer that took no call and no reasoning has no line.
 */
export function summarize(entries: readonly Entry[]): Summary | null {
  const stretches: Stretch[] = [];
  let reasoned = false;
  for (const entry of entries) {
    const thought = entry.kind === "tool" ? entry.thought : entry.kind === "step" ? entry : null;
    reasoned ||= thought !== null && thought.reasoning.trim() !== "";
    if (entry.kind !== "tool" || entry.byHarness) continue;
    const { item, stepNo } = entry;
    const tense = tenseOf(item);
    if (tense !== "did" && tense !== "tried") continue;
    let stretch = stretches.at(-1);
    if (stretch?.name !== item.name || stretch.tense !== tense) {
      const { name, source } = item;
      stretch = { name, source, tense, subjects: [], steps: [] };
      stretches.push(stretch);
    }
    // The line counts delegations: a task is too long to stand in it, and its row has it.
    stretch.subjects.push(item.name === "delegate" ? null : subjectOf(item));
    if (stepNo !== null) stretch.steps.push(stepNo);
  }
  if (stretches.length === 0 && !reasoned) return null;
  const parts: Part[] = stretches.length > 0 ? [] : [plain("Thought")];
  for (const stretch of stretches.slice(0, MAX_CLAUSES)) {
    if (parts.length > 0) parts.push(plain(", "));
    parts.push(...clause(stretch, stretch.tense, stretch.subjects));
  }
  const more = new Set(stretches.slice(MAX_CLAUSES).flatMap((stretch) => stretch.steps)).size;
  if (more > 0) parts.push(plain(` and ${more} more ${more === 1 ? "step" : "steps"}`));
  const tidy = sentence(parts);
  return { parts: tidy, text: tidy.map((part) => part.text).join("") };
}

// ---------------------------------------------------------------------------- agent blocks

/** The agent's items between two bubbles, and what the log before them settles about them. */
interface Segment {
  key: string;
  items: readonly Item[];
  startTs: string | null;
  endTs: string | null;
  /** The newest record of the workspace before the segment's first change. */
  before: Snapshot | null;
}

/**
 * The step whose text is the block's answer: its last step, when that step proposed no tool
 * call and wrote something the harness could use. The text of a call that was cut off stays.
 */
function answeringStep(items: readonly Item[]): StepItem | null {
  for (let at = items.length - 1; at >= 0; at -= 1) {
    const item = items[at];
    if (item?.kind === "tool" && item.origin === "model") return null;
    if (item?.kind === "step") {
      return item.parseError === null && item.text.trim() !== "" ? item : null;
    }
  }
  return null;
}

/**
 * Whether the harness asked for this step's answer as the final one: a stall note took the tools
 * away and the model has not replied since. A call that failed is made again as it was.
 */
function wasForced(items: readonly Item[], step: StepItem): boolean {
  for (let at = items.indexOf(step) - 1; at >= 0; at -= 1) {
    const item = items[at];
    if (item?.kind === "step" && item.finishReason !== null) return false;
    if (item?.kind === "note" && item.note.type === "guard" && item.note.finalOnly) return true;
  }
  return false;
}

function stepEntry(item: StepItem, answers: boolean): StepEntry | null {
  const text = answers ? "" : item.text;
  const empty = item.reasoning.trim() === "" && text.trim() === "";
  if (empty && item.error === null && item.parseError === null) return null;
  return {
    kind: "step",
    key: item.key,
    seq: item.seq,
    stepNo: item.stepNo,
    reasoning: item.reasoning,
    text,
    streaming: item.streaming,
    error: item.error,
    parseError: item.parseError,
  };
}

function thoughtOf(step: StepItem): Thought | null {
  if (step.reasoning.trim() === "" && step.text.trim() === "") return null;
  return { reasoning: step.reasoning, text: step.text };
}

const isCheck = (item: Item | undefined): boolean =>
  item?.kind === "note" && item.note.type === "check";

/**
 * The completion check that is running. After an answer it can use, the engine runs the run's
 * checks in order and logs one result for each, so the check after the last result is due.
 */
function checkDue(items: readonly Item[], checks: ReadonlyMap<string, Check>): Check | null {
  let at = items.length - 1;
  while (isCheck(items[at])) at -= 1;
  const step = items[at];
  if (step?.kind !== "step" || step.streaming || step.error || step.parseError) return null;
  if (step.text.trim() === "") return null;
  return [...checks.values()][items.length - 1 - at] ?? null;
}

function statusOf(
  live: Transcript,
  items: readonly Item[],
  entries: readonly Entry[],
  checks: ReadonlyMap<string, Check>,
  subs: Subs,
  stepNo: number | null,
): Status {
  const base = { stepNo, since: live.movedAt };
  if (live.cancelRequested) return { kind: "stopping", ...base };

  let next: ToolEntry | null = null;
  for (const entry of entries) {
    if (entry.kind !== "tool") continue;
    if (entry.outcome === "waiting") return { kind: "waiting_for_approval", call: entry, ...base };
    if (entry.outcome === "proposed" || entry.outcome === "running") next ??= entry;
  }
  if (next?.item.name === "delegate" && next.outcome === "running") {
    // The run is doing what its sub-agent is doing.
    const own = subs.get(next.item.callId) ?? [];
    const step = own.findLast((item) => item.kind === "step")?.stepNo ?? null;
    const inner = statusOf(live, own, next.sub ?? [], NO_CHECKS, NO_SUBS, step);
    return { ...inner, subAgent: true };
  }
  if (next) return { kind: "running_tool", call: next, ...base };

  const ahead = slotWait(live);
  if (ahead !== null) return { kind: "waiting_for_slot", ahead, ...base };
  if (serverWait(live)) return { kind: "waiting_for_server", ...base };
  const last = items.at(-1);
  if (last?.kind === "step" && last.streaming) {
    return { kind: last.text.trim() === "" ? "thinking" : "writing", ...base };
  }
  const check = live.config?.features.verify_completion ? checkDue(items, checks) : null;
  return check ? { kind: "checking", check, ...base } : { kind: "preparing", ...base };
}

function elapsed(from: string | null, to: string | null): number | null {
  if (from === null || to === null) return null;
  const ms = Date.parse(to) - Date.parse(from);
  return Number.isNaN(ms) ? null : Math.max(0, ms);
}

function resultOf(run: RunItem): RunResult {
  return {
    key: run.key,
    status: run.status,
    verified: run.verified,
    error: run.error,
    steps: run.steps,
    tokens: run.usage.prompt_tokens + run.usage.completion_tokens,
    cachedShare: cachedShare(run.usage.cached_tokens, run.usage.prompt_tokens),
    ttftMs: run.ttftMs,
    queueMs: run.queueMs,
    durationMs: run.durationMs,
  };
}

const NO_CHECKS: ReadonlyMap<string, Check> = new Map();

/** The items of each sub-agent, by the id of the `delegate` call that started it. */
type Subs = ReadonlyMap<string, readonly Item[]>;

const NO_SUBS: Subs = new Map();

/** The agent's own items of a segment, and those of each sub-agent. */
function byAgent(items: readonly Item[]): { own: Item[]; subs: Subs } {
  const own: Item[] = [];
  const subs = new Map<string, Item[]>();
  for (const item of items) {
    const delegation = item.kind === "user" || item.kind === "run" ? null : item.delegation;
    if (delegation === null) own.push(item);
    else {
      const theirs = subs.get(delegation);
      if (theirs) theirs.push(item);
      else subs.set(delegation, [item]);
    }
  }
  return { own, subs };
}

/** The lines of one conversation: the agent's own items, or those of one sub-agent. */
function linesOf(
  items: readonly Item[],
  answerStep: StepItem | null,
  checks: ReadonlyMap<string, Check>,
  subs: Subs,
): { entries: Entry[]; afterLastStep: number; run: RunItem | null } {
  const entries: Entry[] = [];
  let step: StepItem | null = null;
  /** The newest step, until its first tool call or whatever else follows it is seen. */
  let unplaced: StepItem | null = null;
  let afterLastStep = 0;
  let run: RunItem | null = null;

  const placeStep = () => {
    const entry = unplaced && stepEntry(unplaced, unplaced === answerStep);
    if (entry) entries.push(entry);
    unplaced = null;
  };

  for (const item of items) {
    if (item.kind === "step") {
      placeStep();
      step = item;
      unplaced = item;
      afterLastStep = entries.length;
    } else if (item.kind === "tool") {
      const proposer = item.origin === "model" ? step : null;
      const firstOfStep = proposer !== null && proposer === unplaced;
      if (!firstOfStep) placeStep();
      unplaced = null;
      const thought = firstOfStep ? thoughtOf(proposer) : null;
      entries.push(toolEntry(item, proposer, thought, subLines(item, subs.get(item.callId))));
    } else if (item.kind === "note" && item.note.type !== "unavailable") {
      placeStep();
      const { key, seq, note } = item;
      if (note.type === "check") {
        const check: CheckResult = {
          key,
          name: note.name,
          command: checks.get(note.name)?.command ?? null,
          ok: note.ok,
          exitCode: note.exitCode,
          output: note.output,
          durationMs: note.durationMs,
        };
        entries.push({ kind: "check", key, seq, check });
      } else {
        entries.push({ kind: "note", key, seq, note });
      }
    } else if (item.kind === "run") {
      placeStep();
      run = item;
    }
  }
  placeStep();
  return { entries, afterLastStep, run };
}

/**
 * The lines inside a `delegate` call. Once it has its result, the answer stands there and not
 * among the lines as well.
 */
function subLines(call: ToolItem, items: readonly Item[] | undefined): Entry[] | null {
  if (!items) return null;
  const answer = call.state === "ok" ? answeringStep(items) : null;
  return linesOf(items, answer, NO_CHECKS, NO_SUBS).entries;
}

/**
 * Build one agent block. `checks` are the completion checks of the run so far, by name; `live`
 * is the transcript when this is the open run's newest block.
 */
function agentBlock(
  segment: Segment,
  checks: ReadonlyMap<string, Check>,
  live: Transcript | null,
): AgentBlock {
  const { items } = segment;
  const { own, subs } = byAgent(items);
  const answerStep = answeringStep(own);
  const { entries, afterLastStep, run } = linesOf(own, answerStep, checks, subs);

  // What changed is the block's, whoever of them changed it.
  const files = new Map<string, ChangedFile["change"]>();
  let lastChange: ToolItem | null = null;
  let seqEnd: number | null = null;
  for (const item of items) {
    seqEnd = Math.max(seqEnd ?? 0, item.seq, item.kind === "tool" ? (item.endSeq ?? 0) : 0);
    if (item.kind !== "tool") continue;
    const path = writtenPath(item);
    if (path !== null && (item.name === "write_file" || !files.has(path))) {
      files.set(path, item.name === "write_file" ? "written" : "edited");
    }
    if (changesWorkspace(item)) lastChange = item;
  }

  const worked = entries.slice(0, afterLastStep);
  const lastChecks: CheckResult[] = [];
  for (const entry of entries.slice(afterLastStep)) {
    if (entry.kind === "check") lastChecks.push(entry.check);
    else worked.push(entry);
  }

  // It is not work: it stands above the block, and not among its lines.
  const unavailable = own.flatMap((item) =>
    item.kind === "note" && item.note.type === "unavailable" ? [item.note.servers] : [],
  );

  const steps = live?.run?.steps ?? 0;
  return {
    kind: "agent",
    key: segment.key,
    unavailable: Object.assign({}, ...unavailable),
    seqStart: items[0]?.seq ?? null,
    seqEnd,
    entries: worked,
    summary: summarize(worked),
    elapsedMs: elapsed(segment.startTs, segment.endTs),
    answer: answerStep && {
      key: answerStep.key,
      text: answerStep.text,
      streaming: answerStep.streaming,
      cut: answerStep.finishReason === "length",
      forced: wasForced(own, answerStep),
    },
    status: live && statusOf(live, own, worked, checks, subs, steps > 0 ? steps : null),
    changes: lastChange && {
      files: Array.from(files, ([path, change]) => ({ path, change })),
      before: segment.before?.id ?? null,
      after: lastChange.snapshotId,
      noEarlierRecord: segment.before === null,
    },
    checks: lastChecks,
    result: run && resultOf(run),
    forkSeq: run?.seq ?? null,
  };
}

// ---------------------------------------------------------------------------- reuse

// A finished agent block is settled by its items and by the log before them, so it is kept under
// its first item and handed out again for as long as the segment is made of the same objects.
const finished = new WeakMap<Item, { segment: Segment; block: AgentBlock }>();

function sameSegment(kept: Segment, next: Segment): boolean {
  return (
    kept.key === next.key &&
    kept.startTs === next.startTs &&
    kept.endTs === next.endTs &&
    kept.before === next.before &&
    kept.items.length === next.items.length &&
    kept.items.every((item, at) => item === next.items[at])
  );
}

function finishedBlock(segment: Segment, checks: ReadonlyMap<string, Check>): AgentBlock {
  const first = segment.items[0];
  const kept = first && finished.get(first);
  if (kept && sameSegment(kept.segment, segment)) return kept.block;
  const block = agentBlock(segment, checks, null);
  if (first) finished.set(first, { segment, block });
  return block;
}

const shownBlocks = new WeakMap<NonNullable<Transcript["shown"]>, NotesBlock>();

function notesBlock(shown: NonNullable<Transcript["shown"]>): NotesBlock {
  let block = shownBlocks.get(shown);
  if (!block) {
    block = { kind: "notes", key: "notes", ...shown };
    shownBlocks.set(shown, block);
  }
  return block;
}

const bubbles = new WeakMap<UserItem | OutboxMessage, UserBlock>();

function loggedBubble(item: UserItem): UserBlock {
  let block = bubbles.get(item);
  if (!block) {
    block = {
      kind: "user",
      key: item.key,
      messageId: item.messageId,
      text: item.text,
      delivery: item.delivery,
      checks: item.checks,
      state: item.delivered ? "delivered" : "queued",
      failure: null,
      seq: item.seq,
      sentAt: item.ts,
      editSeq: item.sentDuringRun ? null : item.sentSeq - 1,
    };
    bubbles.set(item, block);
  }
  return block;
}

function unsentBubble(message: OutboxMessage): UserBlock {
  let block = bubbles.get(message);
  if (!block) {
    block = {
      kind: "user",
      key: `m:${message.messageId}`,
      messageId: message.messageId,
      text: message.text,
      delivery: message.delivery,
      checks: [],
      state: message.failed === null ? "sending" : "failed",
      failure: message.failed,
      seq: null,
      sentAt: null,
      editSeq: null,
    };
    bubbles.set(message, block);
  }
  return block;
}

// ---------------------------------------------------------------------------- the thread

/**
 * The thread of a session: the notes it was shown, the log's bubbles and agent blocks in order,
 * then the messages the server has queued, then the ones this tab has posted that the log does
 * not show yet.
 */
export function buildThread(transcript: Transcript, outbox: readonly OutboxMessage[]): Block[] {
  const { items, snapshots, run, parentId, forkedAtSeq, shown } = transcript;
  const blocks: Block[] = shown ? [notesBlock(shown)] : [];
  const fork: ForkBlock | null =
    parentId !== null && forkedAtSeq !== null
      ? { kind: "fork", key: "fork", parentId, atSeq: forkedAtSeq }
      : null;
  let forkPlaced = false;

  // The agent's items since the last bubble start at `from`. A block is keyed by the block
  // before it, so its key is known before its first item and never changes after.
  let from = 0;
  let anchor = "start";
  let startTs: string | null = null;
  let checks = new Map<string, Check>();
  /** Undefined until a call of the open segment changes the workspace. */
  let before: Snapshot | null | undefined;
  let nextSnapshot = 0;
  let newest: Snapshot | null = null;

  const recordBefore = (seq: number): Snapshot | null => {
    let next = snapshots[nextSnapshot];
    while (next && next.seq < seq) {
      newest = next;
      nextSnapshot += 1;
      next = snapshots[nextSnapshot];
    }
    return newest;
  };

  const close = (to: number, endTs: string | null, live: boolean) => {
    const first = items[from];
    if (first && from < to) {
      const segment: Segment = {
        key: `a:${anchor}`,
        items: items.slice(from, to),
        startTs: startTs ?? first.ts,
        endTs,
        before: before ?? null,
      };
      blocks.push(live ? agentBlock(segment, checks, transcript) : finishedBlock(segment, checks));
    }
    from = to;
    startTs = null;
    before = undefined;
  };

  for (const [at, item] of items.entries()) {
    if (fork && !forkPlaced && item.seq > fork.atSeq) {
      close(at, null, false);
      blocks.push(fork);
      forkPlaced = true;
      anchor = fork.key;
    }
    if (item.kind === "user") {
      close(at, item.deliveredTs, false);
      blocks.push(loggedBubble(item));
      from = at + 1;
      anchor = item.key;
      startTs = item.deliveredTs;
      // A run's checks are those of every message delivered in it; a later one of a name wins.
      if (item.runNo !== null) checks = new Map();
      for (const check of item.checks) checks.set(check.name, check);
    } else if (item.kind === "tool") {
      if (before === undefined && changesWorkspace(item)) before = recordBefore(item.seq);
    } else if (item.kind === "run") {
      close(at + 1, item.ts, false);
      anchor = item.key;
    }
  }
  close(items.length, null, run !== null);
  if (fork && !forkPlaced) {
    blocks.push(fork);
    anchor = fork.key;
  }
  // A run that has logged nothing since its newest bubble still has a status to show.
  if (run !== null && items.at(-1)?.kind === "user") {
    const segment = { key: `a:${anchor}`, items: [], startTs: null, endTs: null, before: null };
    blocks.push(agentBlock(segment, checks, transcript));
  }

  for (const item of transcript.queued) blocks.push(loggedBubble(item));
  for (const message of outbox) {
    if (!transcript.messageIds.has(message.messageId)) blocks.push(unsentBubble(message));
  }
  return blocks;
}
