import { describe, expect, it } from "vitest";
import type {
  Check,
  Delta,
  EventData,
  ModelCompleted,
  RunCompleted,
  SessionEvent,
  ToolCall,
  ToolRequested,
} from "../api/types";
import type { OutboxMessage } from "./app";
import { call, ev, foldEvents, log } from "./fixtures.test-util";
import { pointsOf } from "./rewind";
import {
  type AgentBlock,
  type Block,
  buildThread,
  type Entry,
  type Part,
  summarize,
  type ToolEntry,
} from "./thread";
import { applyDeltas, applyEvents } from "./transcript";

// ---------------------------------------------------------------------------- events

/** The time `log` gives the event at `seq`: one second per event. */
const at = (seq: number) => new Date(Date.UTC(2026, 0, 1, 12, 0, seq - 1)).toISOString();

const read = (id: string, path: string) => call(id, "read_file", { path });
const edit = (id: string, path: string) =>
  call(id, "edit_file", { path, old_text: "a", new_text: "b" });
const write = (id: string, path: string) => call(id, "write_file", { path, content: "x\n" });
const run = (id: string, command: string) => call(id, "run", { command });

const TESTS: Check = { name: "tests", command: "pytest -q" };
const LINT: Check = { name: "lint", command: "ruff check ." };

/** A session and the message that opens its first run, delivered at seq 4. */
const opening = (checks: Check[] = []): EventData[] => [
  ev.created(),
  { type: "user.message", message_id: "m1", text: "go", delivery: "after_turn", checks },
  ev.runStarted("r1"),
  ev.delivered("m1"),
];

const proposed = (toolCall: ToolCall, over: Partial<ToolRequested> = {}): EventData => ({
  type: "tool.requested",
  call: toolCall,
  origin: "model",
  model_call_id: null,
  repairs: [],
  invalid: null,
  decision: "allow",
  rule: "",
  ...over,
});

const toolFailed = (id: string, kind: string, output = ""): EventData => ({
  type: "tool.completed",
  call_id: id,
  ok: false,
  output,
  error: { kind, message: `It failed: ${kind}.`, retryable: false },
  refs: [],
  duration_ms: 12,
  truncated: false,
  full_output_path: null,
});

const modelCompleted = (id: string, over: Partial<ModelCompleted>): EventData => ({
  type: "model.completed",
  call_id: id,
  text: "",
  reasoning: "",
  calls: [],
  finish_reason: "stop",
  usage: { prompt_tokens: 1000, completion_tokens: 50, cached_tokens: 600 },
  timing: { queue_ms: 0, ttft_ms: 300, total_ms: 900 },
  slot: 0,
  cache: "hit",
  raw: null,
  parse_error: null,
  ...over,
});

/** A model call that proposes one tool call, and that call run to its end: five events. */
const toolStep = (step: number, toolCall: ToolCall, ok = true): EventData[] => [
  ev.modelRequested(`c_${toolCall.call_id}`, "r1", step),
  ev.modelCompleted(`c_${toolCall.call_id}`, ""),
  ev.toolRequested(toolCall),
  ev.toolStarted(toolCall.call_id),
  ok ? ev.toolCompleted(toolCall.call_id, true) : toolFailed(toolCall.call_id, "not_found"),
];

/** A model call that answers: two events. */
const answer = (step: number, text: string, id = `a${step}`): EventData[] => [
  ev.modelRequested(id, "r1", step),
  ev.modelCompleted(id, text),
];

const checked = (name: string, ok: boolean): EventData => ({
  type: "check.completed",
  name,
  ok,
  exit_code: ok ? 0 : 1,
  output: ok ? "5 passed" : "1 failed",
  duration_ms: 1700,
});

const guard = (
  kind: "stall" | "check_failed" | "empty_output",
  note: string,
  detail: Record<string, boolean | number> = {},
): EventData => ({ type: "guard.intervened", kind, note, detail });

const ended = (over: Partial<RunCompleted> = {}): EventData => ({
  type: "run.completed",
  run_id: "r1",
  status: "completed",
  final_text: "",
  verified: null,
  steps: 1,
  usage: { prompt_tokens: 1000, completion_tokens: 50, cached_tokens: 600 },
  duration_ms: 1500,
  error: null,
  ...over,
});

const delta = (kind: Delta["kind"], callId: string, text: string): Delta => ({
  type: "delta",
  kind,
  call_id: callId,
  text,
});

// ---------------------------------------------------------------------------- reading a thread

const thread = (events: readonly SessionEvent[], outbox: readonly OutboxMessage[] = []) =>
  buildThread(foldEvents(events), outbox);

const shape = (blocks: readonly Block[]) =>
  blocks.map((block) => (block.kind === "user" ? `user:${block.state}` : block.kind));

const agents = (blocks: readonly Block[]) =>
  blocks.filter((block): block is AgentBlock => block.kind === "agent");

const lastAgent = (blocks: readonly Block[]): AgentBlock => {
  const block = agents(blocks).at(-1);
  if (!block) throw new Error("the thread has no agent block");
  return block;
};

const bubble = (blocks: readonly Block[], messageId: string) => {
  const block = blocks.find((b) => b.kind === "user" && b.messageId === messageId);
  if (block?.kind !== "user") throw new Error(`no bubble for ${messageId}`);
  return block;
};

/** A sentence with its code parts in backticks. */
const marked = (parts: readonly Part[]) =>
  parts.map((part) => (part.code ? `\`${part.text}\`` : part.text)).join("");

const listed = (entries: readonly Entry[]) =>
  entries.map((entry) =>
    entry.kind === "tool"
      ? marked(entry.label)
      : entry.kind === "note"
        ? `note:${entry.note.type}`
        : entry.kind,
  );

const toolEntry = (block: AgentBlock, callId: string): ToolEntry => {
  const entry = block.entries.find((e) => e.kind === "tool" && e.item.callId === callId);
  if (entry?.kind !== "tool") throw new Error(`no entry for ${callId}`);
  return entry;
};

/** The work line of a finished run that made these calls, one per step. */
const workLine = (...calls: ToolCall[]) => {
  const steps = calls.flatMap((toolCall, index) => toolStep(index + 1, toolCall));
  const done = [...answer(calls.length + 1, "Done."), ended()];
  const { summary } = lastAgent(thread(log(...opening(), ...steps, ...done)));
  return summary && marked(summary.parts);
};

// ---------------------------------------------------------------------------- tests

describe("a question and its answer", () => {
  it("is a bubble and an agent block that holds only the answer when no tool was called", () => {
    const blocks = thread(log(...opening(), ...answer(1, "Hello."), ended()));
    expect(shape(blocks)).toEqual(["user:delivered", "agent"]);
    expect(bubble(blocks, "m1")).toMatchObject({ text: "go", seq: 4, sentAt: at(2) });
    expect(lastAgent(blocks)).toMatchObject({
      entries: [],
      // An answer alone is not work: it has no line.
      summary: null,
      answer: { key: "e5", text: "Hello.", streaming: false },
      status: null,
      changes: null,
      checks: [],
      result: { status: "completed", verified: null },
    });
  });

  it("times the block from the delivery of its message to the end of the run", () => {
    const blocks = thread(log(...opening(), ...answer(1, "Hello."), ended()));
    expect(lastAgent(blocks).elapsedMs).toBe(3000);
  });

  it("keeps what a model call had written when it was cut off, as the answer", () => {
    const requested = [...opening(), ev.modelRequested("c1", "r1", 1)];
    const writing = applyDeltas(foldEvents(log(...requested)), [delta("text", "c1", "The first")]);
    const closing = [
      ev.cancel(),
      ev.modelFailed("c1", "cancelled"),
      ended({ status: "cancelled" }),
    ];
    const block = lastAgent(buildThread(applyEvents(writing, log(...requested, ...closing)), []));
    expect(block.answer).toEqual({
      key: "e5",
      text: "The first",
      streaming: false,
      cut: false,
      forced: false,
    });
    expect(block.entries).toMatchObject([
      { kind: "step", text: "", error: { kind: "cancelled" } },
      { kind: "note", note: { type: "cancel" } },
    ]);
    expect(block.summary).toBeNull();
  });

  it("marks an answer that the output limit cut off", () => {
    const cut = modelCompleted("a1", { text: "The parser reads", finish_reason: "length" });
    const events = [...opening([TESTS]), ev.modelRequested("a1", "r1", 1), cut];
    const checking = lastAgent(thread(log(...events)));
    expect(checking.answer).toEqual({
      key: "e5",
      text: "The parser reads",
      streaming: false,
      cut: true,
      forced: false,
    });
    expect(checking.status?.kind).toBe("checking");
    const done = lastAgent(thread(log(...events, checked("tests", true), ended())));
    expect(done.answer).toMatchObject({ text: "The parser reads", cut: true });
  });

  it("does not mark the answer for a step before it that the output limit cut off", () => {
    const length = { finish_reason: "length" } as const;
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          // One that proposed a call, one that could not be read, and one that was sent back.
          ev.modelRequested("c1", "r1", 1),
          modelCompleted("c1", { ...length, text: "I will look." }),
          ...toolStep(1, read("t1", "a.py")).slice(2),
          ev.modelRequested("c2", "r1", 2),
          modelCompleted("c2", {
            ...length,
            parse_error: { kind: "parse_error", message: "cut off", retryable: false },
          }),
          ev.modelRequested("c3", "r1", 3),
          modelCompleted("c3", { ...length, text: "All is well, exc" }),
          checked("tests", false),
          guard("check_failed", "The check failed."),
          ...answer(4, "Fixed."),
          ended(),
        ),
      ),
    );
    expect(block.answer).toMatchObject({ text: "Fixed.", cut: false });
  });

  it("has no answer to mark when the output limit left nothing of it", () => {
    const cut = modelCompleted("a1", { reasoning: "Hm, ", finish_reason: "length" });
    const block = lastAgent(
      thread(log(...opening(), ev.modelRequested("a1", "r1", 1), cut, ended())),
    );
    expect(block.answer).toBeNull();
  });

  it("says “Thought” when the agent reasoned and called no tool", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          modelCompleted("c1", { reasoning: "The listing shows it all.", text: "Two files." }),
          ended(),
        ),
      ),
    );
    expect(block.summary).toEqual({ parts: [{ text: "Thought", code: false }], text: "Thought" });
    expect(block.entries).toMatchObject([
      { kind: "step", stepNo: 1, reasoning: "The listing shows it all.", text: "" },
    ]);
    expect(block.answer?.text).toBe("Two files.");
  });
});

describe("an answer the harness asked for as the final one", () => {
  /** A run that has read a file and then had its tools taken away. */
  const stalled = (): EventData[] => [
    ...opening(),
    ...toolStep(1, read("t1", "a.py")),
    guard("stall", "Give your final answer now.", { trigger: 2, final_only: true }),
  ];
  const answered = (...events: EventData[]) => lastAgent(thread(log(...events))).answer;

  it("is marked, and says apart from that whether it was cut off", () => {
    expect(answered(...stalled(), ...answer(2, "Done."), ended())).toMatchObject({
      forced: true,
      cut: false,
    });
    const cut = modelCompleted("a2", { text: "Done and", finish_reason: "length" });
    expect(answered(...stalled(), ev.modelRequested("a2", "r1", 2), cut, ended())).toMatchObject({
      forced: true,
      cut: true,
    });
  });

  it("is marked when the call for it failed first and was made again", () => {
    const lost = [ev.modelRequested("c2", "r1", 2), ev.modelFailed("c2", "connection")];
    expect(answered(...stalled(), ...lost, ...answer(3, "Done."), ended())).toMatchObject({
      forced: true,
    });
  });

  it("is not the one the agent gives after a failed check sent it back to work", () => {
    const events = [
      ...stalled(),
      ...answer(2, "Done."),
      checked("tests", false),
      guard("check_failed", "The check failed."),
      ...answer(3, "Fixed."),
      ended(),
    ];
    expect(answered(...events)).toMatchObject({ text: "Fixed.", forced: false });
  });

  it("is not the one to a message that was sent into the run after the note", () => {
    const events = [
      ...stalled(),
      ev.user("m2", "never mind", "next_step"),
      ev.delivered("m2"),
      ...answer(2, "As you wish."),
      ended(),
    ];
    expect(answered(...events)).toMatchObject({ forced: false });
  });

  it("is not the one of a later run, though the run with the note never answered", () => {
    const events = [
      ...stalled(),
      ev.modelRequested("c2", "r1", 2),
      ev.modelFailed("c2", "cancelled"),
      ended({ status: "cancelled" }),
      ev.user("m2", "again"),
      ev.runStarted("r2"),
      ev.delivered("m2"),
      ...answer(1, "Sure.", "b1"),
      ended({ run_id: "r2" }),
    ];
    expect(answered(...events)).toMatchObject({ text: "Sure.", forced: false });
  });
});

describe("the work line", () => {
  it("sums up a run's calls in one sentence, with file names and commands as code parts", () => {
    const { summary } = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "parser.py")),
          ...toolStep(2, read("t2", "tests/test_parser.py")),
          ...toolStep(3, edit("t3", "parser.py")),
          ...toolStep(4, edit("t4", "tests/test_parser.py")),
          ...toolStep(5, run("t5", "pytest -q")),
          ...answer(6, "Fixed."),
          ended(),
        ),
      ),
    );
    expect(summary?.parts).toEqual([
      { text: "Read 2 files, edited 2 files, ran ", code: false },
      { text: "pytest -q", code: true },
    ]);
  });

  it("gives the same sentence as one plain string for a screen reader", () => {
    const { summary } = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "parser.py")),
          ...toolStep(2, run("t2", "pytest -q")),
          ...answer(3, "Fixed."),
          ended(),
        ),
      ),
    );
    expect(summary?.text).toBe("Read parser.py, ran pytest -q");
  });

  it("names the file of a single call", () => {
    expect(workLine(read("t1", "parser.py"))).toBe("Read `parser.py`");
  });

  it("counts the files when consecutive calls of one tool touch several", () => {
    expect(workLine(read("t1", "a.py"), read("t2", "b.py"), read("t3", "a.py"))).toBe(
      "Read 2 files",
    );
  });

  it("names the file and says how often when consecutive calls touch the same one", () => {
    expect(workLine(edit("t1", "a.py"), edit("t2", "a.py"))).toBe("Edited `a.py` 2 times");
  });

  it("does not merge calls of one tool that another call separates", () => {
    expect(workLine(read("t1", "a.py"), edit("t2", "a.py"), read("t3", "b.py"))).toBe(
      "Read `a.py`, edited `a.py`, read `b.py`",
    );
  });

  it("shows the command of a single run call and counts several", () => {
    expect(workLine(run("t1", "pytest -q"))).toBe("Ran `pytest -q`");
    expect(workLine(run("t1", "make"), run("t2", "pytest -q"), run("t3", "make clean"))).toBe(
      "Ran 3 commands",
    );
  });

  it("shows the first line of a command that has several", () => {
    expect(workLine(run("t1", "cd src\npytest -q"))).toBe("Ran `cd src …`");
  });

  it("shows the pattern of a search", () => {
    expect(workLine(call("t1", "search", { pattern: "parse_date", glob: "*.py" }))).toBe(
      "Searched for “parse_date”",
    );
  });

  it("keeps writing and editing apart: “edited N files” only counts edits", () => {
    expect(workLine(write("t1", "a.py"), edit("t2", "b.py"), edit("t3", "c.py"))).toBe(
      "Wrote `a.py`, edited 2 files",
    );
    expect(workLine(write("t1", "a.py"), write("t2", "b.py"))).toBe("Wrote 2 files");
  });

  it("calls a listing of the whole workspace by that name and names any other folder", () => {
    expect(workLine(call("t1", "list_files", { path: "." }))).toBe("Listed the workspace");
    expect(workLine(call("t1", "list_files", { path: "src" }))).toBe("Listed `src`");
  });

  it("names a tool it has no words for", () => {
    expect(workLine(call("t1", "fetch_url", { url: "x" }), call("t2", "fetch_url", {}))).toBe(
      "Called `fetch_url` 2 times",
    );
  });

  it("stops after three clauses and counts the steps it leaves out", () => {
    const first = [read("t1", "a.py"), edit("t2", "a.py"), run("t3", "pytest -q")];
    expect(workLine(...first, read("t4", "b.py"))).toBe(
      "Read `a.py`, edited `a.py`, ran `pytest -q` and 1 more step",
    );
    expect(workLine(...first, read("t4", "b.py"), edit("t5", "b.py"))).toBe(
      "Read `a.py`, edited `a.py`, ran `pytest -q` and 2 more steps",
    );
  });

  it("sums up the work up to a point of the block from the entries up to there", () => {
    const calls = [read("t1", "a.py"), edit("t2", "a.py"), run("t3", "pytest -q")];
    const steps = calls.flatMap((toolCall, index) => toolStep(index + 1, toolCall));
    const { entries } = lastAgent(
      thread(log(...opening(), ...steps, ...answer(4, "Done."), ended())),
    );
    expect(summarize(entries.slice(0, 2))?.text).toBe("Read a.py, edited a.py");
    expect(summarize([])).toBeNull();
  });

  it("counts a left-out step once when it proposed several calls", () => {
    const { summary } = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          ...toolStep(2, edit("t2", "a.py")),
          ...toolStep(3, run("t3", "pytest -q")),
          ev.modelRequested("c4", "r1", 4),
          ev.modelCompleted("c4", ""),
          ev.toolRequested(read("t4", "b.py")),
          ev.toolRequested(edit("t5", "b.py")),
          ev.toolStarted("t4"),
          ev.toolCompleted("t4", true),
          ev.toolStarted("t5"),
          ev.toolCompleted("t5", true),
          ...answer(5, "Done."),
          ended(),
        ),
      ),
    );
    expect(summary?.text).toBe("Read a.py, edited a.py, ran pytest -q and 1 more step");
  });

  it("leaves out a call the harness made on its own, which stays in the entries", () => {
    const listing = call("t0", "list_files", { path: ".", depth: 2 });
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          proposed(listing, { origin: "harness", rule: "harness" }),
          ev.toolStarted("t0"),
          ev.toolCompleted("t0", true),
          ...toolStep(1, read("t1", "a.py")),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.summary?.text).toBe("Read a.py");
    expect(listed(block.entries)).toEqual(["Listed the workspace", "Read `a.py`"]);
    expect(toolEntry(block, "t0")).toMatchObject({ byHarness: true, stepNo: null });
    expect(toolEntry(block, "t1")).toMatchObject({ byHarness: false, stepNo: 1 });
  });

  it("has no line for a block whose only call was the harness's", () => {
    const listing = call("t0", "list_files", { path: "." });
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          proposed(listing, { origin: "harness" }),
          ev.toolStarted("t0"),
          ev.toolCompleted("t0", true),
          ...answer(1, "Two files."),
          ended(),
        ),
      ),
    );
    expect(block.summary).toBeNull();
    expect(listed(block.entries)).toEqual(["Listed the workspace"]);
  });

  it("says “tried to” for a call that did not end well, and does not count it as done", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          ...toolStep(2, read("t2", "missing.py"), false),
          ...toolStep(3, read("t3", "gone.py"), false),
          ...answer(4, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.summary?.text).toBe("Read a.py, tried to read 2 files");
    expect(toolEntry(block, "t2")).toMatchObject({ outcome: "failed" });
    expect(marked(toolEntry(block, "t2").label)).toBe("Tried to read `missing.py`");
  });

  it("says a command ran when it exited with a non-zero code, and marks its entry failed", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          ev.toolRequested(run("t1", "pytest -q")),
          ev.toolStarted("t1"),
          toolFailed("t1", "exit_code", "2 failed, 3 passed"),
          ...answer(2, "Two tests fail."),
          ended(),
        ),
      ),
    );
    expect(block.summary?.text).toBe("Ran pytest -q");
    expect(toolEntry(block, "t1")).toMatchObject({
      outcome: "failed",
      item: { output: "2 failed, 3 passed", error: { kind: "exit_code" }, durationMs: 12 },
    });
  });

  it("says “tried to run” for a command that was killed when its time ran out", () => {
    const events = log(
      ...opening(),
      ev.modelRequested("c1", "r1", 1),
      ev.modelCompleted("c1", ""),
      ev.toolRequested(run("t1", "sleep 600")),
      ev.toolStarted("t1"),
      toolFailed("t1", "timeout"),
      ...answer(2, "It hangs."),
      ended(),
    );
    expect(lastAgent(thread(events)).summary?.text).toBe("Tried to run sleep 600");
  });
});

describe("tool calls", () => {
  it("attaches what a step reasoned and said to the first call it proposed", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          modelCompleted("c1", { reasoning: "Tests first.", text: "Reading both." }),
          ev.toolRequested(read("t1", "a.py")),
          ev.toolRequested(read("t2", "b.py")),
          ev.toolStarted("t1"),
          ev.toolCompleted("t1", true),
          ev.toolStarted("t2"),
          ev.toolCompleted("t2", true),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(listed(block.entries)).toEqual(["Read `a.py`", "Read `b.py`"]);
    expect(toolEntry(block, "t1").thought).toEqual({
      reasoning: "Tests first.",
      text: "Reading both.",
    });
    expect(toolEntry(block, "t2")).toMatchObject({ thought: null, stepNo: 1 });
  });

  it("carries the repairs the harness made to a call", () => {
    const repairs = ["tool name: Read_File -> read_file", "arguments: removed a trailing comma"];
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          proposed(read("t1", "a.py"), { repairs }),
          ev.toolStarted("t1"),
          ev.toolCompleted("t1", true, "1: x = 1"),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(toolEntry(block, "t1")).toMatchObject({
      outcome: "ok",
      item: { repairs, output: "1: x = 1" },
    });
  });

  it("marks a call that could not be made valid, which never ran", () => {
    const invalid = { kind: "unknown_reference", message: "No such file.", retryable: false };
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          proposed(read("t1", "src/date_utils.py"), { invalid, decision: "deny", rule: "invalid" }),
          toolFailed("t1", "unknown_reference"),
          ...answer(2, "No such module."),
          ended(),
        ),
      ),
    );
    expect(toolEntry(block, "t1")).toMatchObject({ outcome: "invalid", item: { invalid } });
    expect(block.summary?.text).toBe("Tried to read src/date_utils.py");
  });

  it("marks a call the permission mode refused", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          ev.toolRequested(write("t1", "REVIEW.md"), "deny"),
          ev.toolCompleted("t1", false),
          ...answer(2, "This session is read-only."),
          ended(),
        ),
      ),
    );
    expect(toolEntry(block, "t1")).toMatchObject({ outcome: "denied", recorded: null });
    expect(block.summary?.text).toBe("Tried to write REVIEW.md");
    expect(block.changes).toBeNull();
  });

  it("marks a call the user denied, with the approval as it was resolved", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          ev.toolRequested(edit("t1", "a.py"), "ask"),
          ev.approvalRequested("t1"),
          ev.approvalResolved("t1", "deny"),
          ev.toolCompleted("t1", false),
          ...answer(2, "I left the file alone."),
          ended(),
        ),
      ),
    );
    expect(toolEntry(block, "t1")).toMatchObject({
      outcome: "denied",
      item: { approval: { status: "denied", scope: "once" } },
    });
    expect(marked(toolEntry(block, "t1").label)).toBe("Tried to edit `a.py`");
  });

  it("shows a step's text as an entry when the agent went on working after it", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...answer(1, "Let me look."),
          ...toolStep(2, read("t1", "a.py")),
          ...answer(3, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.entries[0]).toMatchObject({ kind: "step", key: "e5", text: "Let me look." });
    expect(block.answer).toMatchObject({ key: "e12", text: "Done." });
  });

  it("shows a failed model call as an entry with its error", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelFailed("c1", "connection"),
          ...answer(1, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.entries).toMatchObject([
      { kind: "step", key: "e5", error: { kind: "connection" }, parseError: null },
    ]);
    expect(block.answer?.text).toBe("Done.");
  });

  it("shows output the harness could not parse as an entry, not as the answer", () => {
    const parseError = { kind: "invalid_json", message: "Unexpected end.", retryable: true };
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          modelCompleted("c1", { text: '{"thought": "I', parse_error: parseError }),
          guard("empty_output", "Your last output could not be used."),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.entries).toMatchObject([
      { kind: "step", text: '{"thought": "I', parseError },
      { kind: "note", note: { type: "guard", guard: "empty_output" } },
    ]);
    expect(block.answer?.text).toBe("Done.");
  });

  it("gives the point after a call: its result, or the workspace record that followed", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          ...toolStep(2, write("t2", "b.py")),
          ev.snapshot("snap_1", "t2"),
          ev.modelRequested("c3", "r1", 3),
          ev.modelCompleted("c3", ""),
          ev.toolRequested(read("t3", "b.py")),
          ev.toolStarted("t3"),
        ),
      ),
    );
    expect(toolEntry(block, "t1")).toMatchObject({ recorded: null, afterSeq: 9 });
    expect(toolEntry(block, "t2")).toMatchObject({ recorded: true, afterSeq: 15 });
    expect(toolEntry(block, "t3")).toMatchObject({ recorded: null, afterSeq: null });
  });
});

describe("harness notes", () => {
  it("lists a context compaction where it happened", () => {
    const compacted: EventData = {
      type: "context.compacted",
      strategy: "elide",
      elided_call_ids: ["t1"],
      summary: null,
      summarized_upto_seq: null,
      tokens_before: 11_840,
      tokens_after: 6_120,
    };
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          compacted,
          ...toolStep(2, read("t2", "b.py")),
          ...answer(3, "Done."),
          ended(),
        ),
      ),
    );
    expect(listed(block.entries)).toEqual(["Read `a.py`", "note:compaction", "Read `b.py`"]);
    expect(block.entries[1]).toMatchObject({
      key: "e10",
      note: { strategy: "elide", tokensBefore: 11_840, tokensAfter: 6_120, elided: 1 },
    });
    expect(block.summary?.text).toBe("Read 2 files");
  });

  it("lists a guard's intervention with what it told the model", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          guard("stall", "You have read a.py three times."),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.entries[1]).toMatchObject({
      kind: "note",
      note: {
        type: "guard",
        guard: "stall",
        finalOnly: false,
        text: "You have read a.py three times.",
      },
    });
  });

  it("marks the stall note that took the tools away", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ...toolStep(1, read("t1", "a.py")),
          guard("stall", "Give your final answer now.", { trigger: 2, final_only: true }),
          ...answer(2, "Done."),
          ended(),
        ),
      ),
    );
    expect(block.entries[1]).toMatchObject({ note: { guard: "stall", finalOnly: true } });
  });
});

describe("the status of an open run", () => {
  it("is null on a block whose run has ended", () => {
    const blocks = thread(log(...opening(), ...answer(1, "Hello."), ended()));
    expect(lastAgent(blocks).status).toBeNull();
  });

  it("is “preparing” in an empty block between the delivery and the first model call", () => {
    const blocks = thread(log(...opening()));
    expect(shape(blocks)).toEqual(["user:delivered", "agent"]);
    expect(lastAgent(blocks)).toMatchObject({
      key: "a:m:m1",
      seqStart: null,
      seqEnd: null,
      entries: [],
      summary: null,
      elapsedMs: null,
      forkSeq: null,
      status: { kind: "preparing", stepNo: null, since: at(4) },
    });
  });

  it("is “thinking” while a model call has written no answer text, then “writing”", () => {
    const requested = foldEvents(log(...opening(), ev.modelRequested("c1", "r1", 1)));
    const waiting = lastAgent(buildThread(requested, []));
    expect(waiting.status).toEqual({ kind: "thinking", stepNo: 1, since: at(5) });
    expect(waiting).toMatchObject({ entries: [], answer: null });

    const reasoning = applyDeltas(requested, [delta("reasoning", "c1", "Let me see.")]);
    const thinking = lastAgent(buildThread(reasoning, []));
    expect(thinking.status?.kind).toBe("thinking");
    expect(thinking.entries).toMatchObject([
      { kind: "step", reasoning: "Let me see.", streaming: true },
    ]);

    const text = applyDeltas(reasoning, [delta("text", "c1", "The ans")]);
    const writing = lastAgent(buildThread(text, []));
    expect(writing.status).toEqual({ kind: "writing", stepNo: 1, since: at(5) });
    expect(writing.answer).toEqual({
      key: "e5",
      text: "The ans",
      streaming: true,
      cut: false,
      forced: false,
    });
  });

  it("is “waiting for a slot” while the model call is queued, then “thinking” and “writing”", () => {
    const requested = foldEvents(log(...opening(), ev.modelRequested("c1", "r1", 1)));
    const queued = applyDeltas(requested, [{ ...delta("status", "c1", "queued"), ahead: 2 }]);
    const waiting = lastAgent(buildThread(queued, []));
    expect(waiting.status).toEqual({
      kind: "waiting_for_slot",
      ahead: 2,
      stepNo: 1,
      since: at(5),
    });
    expect(waiting).toMatchObject({ entries: [], answer: null });

    const started = applyDeltas(queued, [delta("status", "c1", "started")]);
    expect(lastAgent(buildThread(started, []))).toEqual(lastAgent(buildThread(requested, [])));
    const writing = applyDeltas(started, [delta("text", "c1", "The ans")]);
    expect(lastAgent(buildThread(writing, [])).status?.kind).toBe("writing");
  });

  it("is “stopping”, not waiting, once a queued model call is asked to stop", () => {
    const events = log(...opening(), ev.modelRequested("c1", "r1", 1), ev.cancel());
    const queued = applyDeltas(foldEvents(events.slice(0, 5)), [delta("status", "c1", "queued")]);
    const stopping = applyEvents(queued, events);
    expect(lastAgent(buildThread(stopping, [])).status?.kind).toBe("stopping");
  });

  it("is “waiting for a slot” after the model server's queue was full, until the next call", () => {
    const refused = [
      ...opening(),
      ev.modelRequested("c1", "r1", 1),
      ev.modelFailed("c1", "queue_full"),
    ];
    expect(lastAgent(thread(log(...refused))).status).toEqual({
      kind: "waiting_for_slot",
      ahead: 0,
      stepNo: 1,
      since: at(6),
    });
    const again = [...refused, ev.modelRequested("c2", "r1", 1)];
    expect(lastAgent(thread(log(...again))).status?.kind).toBe("thinking");
  });

  it("is “waiting for the server” from a call that the model server failed until the next", () => {
    const failed = [
      ...opening(),
      ev.modelRequested("c1", "r1", 1),
      ev.modelFailed("c1", "connection"),
    ];
    const block = lastAgent(thread(log(...failed)));
    expect(block.status).toEqual({ kind: "waiting_for_server", stepNo: 1, since: at(6) });
    const again = [...failed, ev.modelRequested("c2", "r1", 1)];
    expect(lastAgent(thread(log(...again))).status?.kind).toBe("thinking");
  });

  it("is “waiting for the server” also when no call could be requested yet", () => {
    const events = log(...opening(), ev.modelFailed("c1", "timeout"));
    expect(lastAgent(thread(events)).status).toEqual({
      kind: "waiting_for_server",
      stepNo: null,
      since: at(5),
    });
  });

  it("names the tool call that is running, since it started", () => {
    const block = lastAgent(
      thread(
        log(
          ...opening(),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          ev.toolRequested(edit("t1", "parser.py")),
          ev.toolStarted("t1"),
        ),
      ),
    );
    expect(block.status).toMatchObject({ kind: "running_tool", stepNo: 1, since: at(8) });
    const status = block.status?.kind === "running_tool" ? block.status : null;
    expect(status?.call).toBe(toolEntry(block, "t1"));
    expect(marked(status?.call.label ?? [])).toBe("Editing `parser.py`");
    expect(block.summary).toBeNull();
  });

  it("waits for the user while a call needs approval, and names the call", () => {
    const asked = [
      ...opening(),
      ev.modelRequested("c1", "r1", 1),
      ev.modelCompleted("c1", ""),
      ev.toolRequested(edit("t1", "a.py"), "ask"),
      ev.approvalRequested("t1"),
    ];
    const block = lastAgent(thread(log(...asked)));
    expect(block.status).toMatchObject({ kind: "waiting_for_approval", stepNo: 1, since: at(8) });
    const entry = toolEntry(block, "t1");
    expect(entry).toMatchObject({
      outcome: "waiting",
      item: { approval: { status: "pending", summary: "edit_file src/a.py" } },
    });
    expect(marked(entry.label)).toBe("Wants to edit `a.py`");

    const allowed = [...asked, ev.approvalResolved("t1", "allow"), ev.toolStarted("t1")];
    expect(lastAgent(thread(log(...allowed))).status).toMatchObject({
      kind: "running_tool",
      since: at(10),
    });
  });

  it("names the completion check that is running after an answer", () => {
    const answered = [...opening([TESTS, LINT]), ...answer(1, "Done.")];
    expect(lastAgent(thread(log(...answered))).status).toEqual({
      kind: "checking",
      check: TESTS,
      stepNo: 1,
      since: at(6),
    });
    const one = [...answered, checked("tests", true)];
    expect(lastAgent(thread(log(...one))).status).toMatchObject({ kind: "checking", check: LINT });
    const both = [...one, checked("lint", true)];
    expect(lastAgent(thread(log(...both))).status?.kind).toBe("preparing");
  });

  it("is “preparing” after an answer when the run has no checks", () => {
    const blocks = thread(log(...opening(), ...answer(1, "Done.")));
    expect(lastAgent(blocks).status?.kind).toBe("preparing");
  });

  it("is “stopping” from a cancel request until the run has closed", () => {
    const running = [
      ...opening(),
      ev.modelRequested("c1", "r1", 1),
      ev.modelCompleted("c1", ""),
      ev.toolRequested(run("t1", "sleep 60")),
      ev.toolStarted("t1"),
      ev.cancel(),
    ];
    const stopping = lastAgent(thread(log(...running)));
    expect(stopping.status).toEqual({ kind: "stopping", stepNo: 1, since: at(9) });
    expect(listed(stopping.entries)).toEqual(["Running `sleep 60`", "note:cancel"]);

    const closed = [...running, toolFailed("t1", "cancelled"), ended({ status: "cancelled" })];
    const stopped = lastAgent(thread(log(...closed)));
    expect(stopped).toMatchObject({ status: null, result: { status: "cancelled" } });
    expect(listed(stopped.entries)).toEqual(["Tried to run `sleep 60`", "note:cancel"]);
  });
});

describe("a message delivered in the middle of a run", () => {
  const events = log(
    ...opening(),
    ...toolStep(1, read("t1", "a.py")),
    ev.user("m2", "also b", "next_step"),
    ev.delivered("m2"),
    ...toolStep(2, edit("t2", "b.py")),
    ...answer(3, "Done."),
    ended(),
  );

  it("splits the agent's work into two blocks around its bubble", () => {
    const blocks = thread(events);
    expect(shape(blocks)).toEqual(["user:delivered", "agent", "user:delivered", "agent"]);
    const [before, after] = agents(blocks);
    expect(before).toMatchObject({ key: "a:m:m1", summary: { text: "Read a.py" }, answer: null });
    expect(after).toMatchObject({
      key: "a:m:m2",
      summary: { text: "Edited b.py" },
      answer: { text: "Done." },
    });
  });

  it("says which events each block spans", () => {
    const [before, after] = agents(thread(events));
    expect(before).toMatchObject({ seqStart: 5, seqEnd: 9 });
    expect(after).toMatchObject({ seqStart: 12, seqEnd: 19 });
    expect(before?.entries.map((entry) => entry.seq)).toEqual([7]);
  });

  it("puts the run's result and its fork point on the last block only", () => {
    const [before, after] = agents(thread(events));
    expect(before).toMatchObject({ result: null, forkSeq: null, status: null });
    expect(after).toMatchObject({ result: { status: "completed", steps: 1 }, forkSeq: 19 });
  });

  it("times each block on its own, up to the delivery and from it", () => {
    const [before, after] = agents(thread(events));
    expect(before?.elapsedMs).toBe(7000);
    expect(after?.elapsedMs).toBe(8000);
  });
});

describe("a message that interrupts a model call", () => {
  const events = log(
    ...opening(),
    ev.modelRequested("c1", "r1", 1),
    ev.user("m2", "stop, use b.py", "interrupt"),
    ev.modelFailed("c1", "interrupted"),
    ev.delivered("m2"),
    ...answer(1, "Using b.py."),
    ended(),
  );

  it("splits the thread after the call it stopped, which stays as an entry", () => {
    const blocks = thread(events);
    expect(shape(blocks)).toEqual(["user:delivered", "agent", "user:delivered", "agent"]);
    const [stopped, after] = agents(blocks);
    expect(stopped).toMatchObject({
      entries: [{ kind: "step", error: { kind: "interrupted" } }],
      summary: null,
      answer: null,
      result: null,
      elapsedMs: 4000,
    });
    expect(after).toMatchObject({
      answer: { text: "Using b.py." },
      result: { status: "completed" },
    });
  });
});

describe("how a run ended", () => {
  it.each([
    ["completed", true],
    ["completed", false],
    ["completed", null],
  ] as const)("says a run %s with checks verified %s", (status, verified) => {
    const blocks = thread(log(...opening(), ...answer(1, "Done."), ended({ status, verified })));
    expect(lastAgent(blocks).result).toMatchObject({ status, verified, error: null });
  });

  it.each([
    ["failed", "unusable_output"],
    ["cancelled", null],
    ["stalled", "stalled"],
    ["budget_exhausted", "max_steps"],
  ] as const)("says a run %s, with the error the log gives", (status, kind) => {
    const error = kind === null ? null : { kind, message: `The run ${status}.`, retryable: false };
    const blocks = thread(
      log(...opening(), ...toolStep(1, read("t1", "a.py")), ended({ status, error })),
    );
    expect(lastAgent(blocks)).toMatchObject({
      answer: null,
      result: { key: "e10", status, verified: null, error },
      forkSeq: 10,
    });
  });

  it("gives the facts of the run for the details line", () => {
    const blocks = thread(
      log(
        ...opening(),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", "", 640, 310),
        ev.toolRequested(read("t1", "a.py")),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", true),
        ev.modelRequested("c2", "r1", 2),
        ev.modelCompleted("c2", "Done.", 380, 200),
        ended({ steps: 2, duration_ms: 48_000 }),
      ),
    );
    expect(lastAgent(blocks).result).toMatchObject({
      steps: 2,
      tokens: 1050,
      cachedShare: "60%",
      ttftMs: 310,
      queueMs: 1020,
      durationMs: 48_000,
    });
  });

  it("does not know the cached share of a run that sent no prompt", () => {
    const usage = { prompt_tokens: 0, completion_tokens: 0, cached_tokens: 0 };
    const blocks = thread(
      log(...opening(), ev.cancel(), ended({ status: "cancelled", steps: 0, usage })),
    );
    expect(lastAgent(blocks).result).toMatchObject({ cachedShare: null, ttftMs: null, tokens: 0 });
  });
});

describe("completion checks", () => {
  const firstRound = [...opening([TESTS]), ...answer(1, "Both fixed."), checked("tests", false)];
  const events = log(
    ...firstRound,
    guard("check_failed", "The completion check `tests` failed."),
    ...toolStep(2, edit("t1", "a.py")),
    ...answer(3, "Fixed, and the suite passes."),
    checked("tests", true),
    ended({ verified: true }),
  );

  it("keeps a failed round in the entries and shows the last round with the answer", () => {
    const block = lastAgent(thread(events));
    expect(listed(block.entries)).toEqual(["step", "check", "note:guard", "Edited `a.py`"]);
    expect(block.entries[0]).toMatchObject({ kind: "step", text: "Both fixed." });
    expect(block.entries[1]).toMatchObject({ key: "e7", check: { name: "tests", ok: false } });
    expect(block.answer?.text).toBe("Fixed, and the suite passes.");
    expect(block.checks).toEqual([
      {
        key: "e16",
        name: "tests",
        command: "pytest -q",
        ok: true,
        exitCode: 0,
        output: "5 passed",
        durationMs: 1700,
      },
    ]);
    expect(block.result).toMatchObject({ status: "completed", verified: true });
  });

  it("shows a round that is still failing when the run ends on it", () => {
    const block = lastAgent(thread(log(...firstRound, ended({ verified: false }))));
    expect(block.checks).toMatchObject([{ name: "tests", ok: false, exitCode: 1 }]);
    expect(block.entries).toEqual([]);
    expect(block.answer?.text).toBe("Both fixed.");
    expect(block.result).toMatchObject({ status: "completed", verified: false });
  });

  it("has no command for a check that no message of the run set", () => {
    const block = lastAgent(
      thread(log(...opening(), ...answer(1, "Done."), checked("tests", true), ended())),
    );
    expect(block.checks).toMatchObject([{ name: "tests", command: null }]);
  });
});

describe("the files a block changed", () => {
  const firstRun = [
    ...opening(),
    ...toolStep(1, write("t1", "a.py")),
    ev.snapshot("snap_1", "t1"),
    ...answer(2, "Written."),
    ended(),
  ];

  it("lists them first touched first, with the snapshots before and after the block", () => {
    const blocks = thread(
      log(
        ...firstRun,
        ev.user("m2", "more"),
        ev.runStarted("r2"),
        ev.delivered("m2"),
        ...toolStep(1, edit("t2", "a.py")),
        ev.snapshot("snap_2", "t2"),
        ...toolStep(2, write("t3", "b.py")),
        ev.snapshot("snap_3", "t3"),
        ...toolStep(3, edit("t4", "b.py")),
        ev.snapshot("snap_4", "t4"),
        ...toolStep(4, run("t5", "pytest -q")),
        ev.snapshot("snap_5", "t5"),
        ...answer(5, "Done.", "a5"),
        ended({ run_id: "r2" }),
      ),
    );
    expect(lastAgent(blocks).changes).toEqual({
      files: [
        { path: "a.py", change: "edited" },
        { path: "b.py", change: "written" },
      ],
      before: "snap_1",
      after: "snap_5",
      noEarlierRecord: false,
    });
  });

  it("says so when the block holds the session's first change, which has no snapshot before", () => {
    expect(lastAgent(thread(log(...firstRun))).changes).toEqual({
      files: [{ path: "a.py", change: "written" }],
      before: null,
      after: "snap_1",
      noEarlierRecord: true,
    });
  });

  it("has no snapshot ids when the workspace could not be recorded", () => {
    const block = lastAgent(
      thread(
        log(
          ...firstRun.slice(0, 9),
          ev.snapshot(null, "t1", "too_large"),
          ...answer(2, "Written."),
          ended(),
          ev.user("m2", "more"),
          ev.runStarted("r2"),
          ev.delivered("m2"),
          ...toolStep(1, edit("t2", "a.py")),
          ev.snapshot(null, "t2", "failed"),
          ...answer(2, "Edited.", "a4"),
          ended({ run_id: "r2" }),
        ),
      ),
    );
    expect(block.changes).toEqual({
      files: [{ path: "a.py", change: "edited" }],
      before: null,
      after: null,
      noEarlierRecord: false,
    });
    expect(toolEntry(block, "t2")).toMatchObject({
      recorded: false,
      afterSeq: null,
      item: { notRecorded: "failed" },
    });
  });

  it("still lists the files of a session that takes no snapshots", () => {
    const blocks = thread(
      log(...opening(), ...toolStep(1, edit("t1", "a.py")), ...answer(2, "Done."), ended()),
    );
    expect(lastAgent(blocks).changes).toMatchObject({
      files: [{ path: "a.py", change: "edited" }],
      before: null,
      after: null,
    });
  });

  it("spans a command's snapshot though the log cannot name the files it changed", () => {
    const blocks = thread(
      log(
        ...opening(),
        ...toolStep(1, run("t1", "make build")),
        ev.snapshot("snap_1", "t1"),
        ...answer(2, "Built."),
        ended(),
      ),
    );
    expect(lastAgent(blocks).changes).toMatchObject({ files: [], after: "snap_1" });
  });

  it("is null when the block only read, or its edit failed", () => {
    const blocks = thread(
      log(
        ...opening(),
        ...toolStep(1, read("t1", "a.py")),
        ...toolStep(2, edit("t2", "a.py"), false),
        ...answer(3, "Done."),
        ended(),
      ),
    );
    expect(lastAgent(blocks).changes).toBeNull();
  });
});

describe("a forked session", () => {
  const parent = log(
    ev.created("ses_parent", 5),
    ev.user("m1", "go"),
    ev.runStarted("r1"),
    ev.delivered("m1"),
    ev.modelRequested("c1", "r1", 1),
    ev.cancel(),
    ev.modelFailed("c1", "cancelled"),
    ended({ status: "cancelled" }),
  );

  it("marks where it left its parent's history, and what it did itself comes after", () => {
    const blocks = thread(parent);
    expect(shape(blocks)).toEqual(["user:delivered", "agent", "fork", "agent"]);
    expect(blocks[2]).toEqual({ kind: "fork", key: "fork", parentId: "ses_parent", atSeq: 5 });
    const [copied, own] = agents(blocks);
    expect(copied).toMatchObject({ key: "a:m:m1", result: null, status: null });
    expect(own).toMatchObject({ key: "a:fork", result: { status: "cancelled" } });
    expect(listed(own?.entries ?? [])).toEqual(["note:cancel"]);
  });

  it("puts the marker last when the fork has added nothing yet", () => {
    const blocks = thread(parent.slice(0, 5));
    expect(shape(blocks)).toEqual(["user:delivered", "agent", "fork"]);
    expect(lastAgent(blocks).status?.kind).toBe("thinking");
  });
});

describe("messages the model does not have yet", () => {
  const working = [...opening(), ev.modelRequested("c1", "r1", 1)];
  const sent = [...working, ev.user("m2", "also", "next_step")];
  const events = log(...sent);
  const outbox: OutboxMessage[] = [
    { messageId: "m2", text: "also", delivery: "next_step", failed: null },
    { messageId: "m3", text: "and this", delivery: "after_turn", failed: null },
    { messageId: "m4", text: "and that", delivery: "interrupt", failed: "The server is busy." },
  ];

  it("come after the log: queued on the server, then being sent, then failed to send", () => {
    const blocks = thread(events, outbox);
    expect(shape(blocks)).toEqual([
      "user:delivered",
      "agent",
      "user:queued",
      "user:sending",
      "user:failed",
    ]);
    expect(bubble(blocks, "m2")).toMatchObject({ seq: 6, sentAt: at(6), delivery: "next_step" });
    expect(bubble(blocks, "m3")).toMatchObject({ text: "and this", seq: null, failure: null });
    expect(bubble(blocks, "m4")).toMatchObject({ seq: null, failure: "The server is busy." });
  });

  it("drops a message from the outbox once the log shows it", () => {
    const blocks = thread(events, outbox);
    expect(blocks.filter((b) => b.kind === "user" && b.messageId === "m2")).toHaveLength(1);
  });

  it("keeps a bubble's key from the outbox through the queue to its delivery", () => {
    const unsent = thread(log(...working), outbox);
    const queued = thread(events, outbox);
    const delivered = thread(log(...sent, ev.delivered("m2")), outbox);
    expect(bubble(unsent, "m2").state).toBe("sending");
    expect(bubble(queued, "m2").state).toBe("queued");
    expect(bubble(delivered, "m2").state).toBe("delivered");
    const keys = [unsent, queued, delivered].map((blocks) => bubble(blocks, "m2").key);
    expect(new Set(keys)).toEqual(new Set(["m:m2"]));
  });
});

describe("editing a message and sending it again", () => {
  const events = log(
    ...opening(),
    ...answer(1, "Hello."),
    ev.user("m2", "wait"),
    ended(),
    ev.runStarted("r2"),
    ev.delivered("m2"),
    ...answer(1, "Yes?", "a2"),
    ended({ run_id: "r2" }),
    ev.user("m3", "again"),
  );

  it("forks at the event before the message was sent", () => {
    const blocks = thread(events);
    expect(bubble(blocks, "m1").editSeq).toBe(1);
    expect(bubble(blocks, "m3")).toMatchObject({ state: "queued", seq: 14, editSeq: 13 });
  });

  it("cannot be done for a message sent while a run was open", () => {
    const blocks = thread(events);
    expect(bubble(blocks, "m2")).toMatchObject({ state: "delivered", seq: 10, editSeq: null });
  });

  it("cannot be done for a message the log does not hold", () => {
    const unsent: OutboxMessage = {
      messageId: "m4",
      text: "more",
      delivery: "after_turn",
      failed: null,
    };
    expect(bubble(thread(events, [unsent]), "m4").editSeq).toBeNull();
  });
});

describe("as more events arrive", () => {
  const firstRun = [
    ...opening(),
    ...toolStep(1, read("t1", "a.py")),
    ...answer(2, "Done."),
    ended(),
  ];
  const secondRun = [
    ...firstRun,
    ev.user("m2", "more"),
    ev.runStarted("r2"),
    ev.delivered("m2"),
    ev.modelRequested("c9", "r2", 1),
  ];

  it("keeps the key of a block from its first status to its end", () => {
    const events = log(...firstRun);
    const keys = events.slice(3).map((event) => lastAgent(thread(events.slice(0, event.seq))).key);
    expect(keys).toHaveLength(9);
    expect(new Set(keys)).toEqual(new Set(["a:m:m1"]));
  });

  it("keeps the key of an entry", () => {
    const events = log(...firstRun);
    expect(toolEntry(lastAgent(thread(events.slice(0, 7))), "t1").key).toBe("e7");
    expect(toolEntry(lastAgent(thread(events)), "t1").key).toBe("e7");
  });

  it("gives every block of a thread its own key", () => {
    const keys = thread(log(...secondRun)).map((block) => block.key);
    expect(keys).toEqual(["m:m1", "a:m:m1", "m:m2", "a:m:m2"]);
  });

  it("returns the same objects for bubbles and finished blocks, and builds the open one anew", () => {
    const idle = foldEvents(log(...firstRun));
    const opened = applyEvents(idle, log(...secondRun));
    const streaming = applyDeltas(opened, [delta("text", "c9", "On it")]);
    const first = buildThread(idle, []);
    const second = buildThread(opened, []);
    const third = buildThread(streaming, []);

    expect(second[0]).toBe(first[0]);
    expect(second[1]).toBe(first[1]);
    expect(third[1]).toBe(first[1]);
    expect(third[2]).toBe(second[2]);
    expect(third[3]).not.toBe(second[3]);
    expect(lastAgent(third).answer).toMatchObject({ text: "On it", streaming: true });
  });

  it("builds a block again when one of its items changed", () => {
    const events = log(...firstRun);
    const running = foldEvents(events.slice(0, 8));
    const done = applyEvents(running, events);
    expect(toolEntry(lastAgent(buildThread(running, [])), "t1").outcome).toBe("running");
    expect(toolEntry(lastAgent(buildThread(done, [])), "t1").outcome).toBe("ok");
  });
});

describe("the web and note tools", () => {
  const search = call("t1", "web_search", { query: "pytest fixtures" });
  const fetched = call("t2", "web_fetch", { url: "https://example.com/fixtures" });
  const remember = call("t3", "remember", { text: "Tests run with make test." });
  const recall = call("t4", "recall", { query: "how to run tests" });

  const turn = (...calls: ToolCall[]) =>
    lastAgent(
      thread(log(...opening(), ...calls.flatMap((one, index) => toolStep(index + 1, one)))),
    );

  it("are worded by what was searched for, read or saved", () => {
    expect(listed(turn(search, fetched, remember, recall).entries)).toEqual([
      "Searched the web for “pytest fixtures”",
      "Read `https://example.com/fixtures`",
      "Saved the note “Tests run with make test.”",
      "Searched the notes for “how to run tests”",
    ]);
  });

  it("are counted by their kind when there are several", () => {
    const other = call("t5", "web_fetch", { url: "https://example.com/marks" });
    expect(turn(fetched, other).summary?.text).toBe("Read 2 web pages");
    const second = call("t6", "remember", { text: "Tabs, not spaces." });
    expect(turn(remember, second).summary?.text).toBe("Saved 2 notes");
  });

  it("name a forgotten note by its words when the session has seen them, never by its id", () => {
    const forget = call("t7", "forget", { id: "note_1" });
    const unseen = turn(forget);
    expect(listed(unseen.entries)).toEqual(["Forgot a note"]);
    const events = log(
      ...opening(),
      ev.memoryShown({ id: "note_1", text: "Tabs." }),
      ...toolStep(1, forget),
    );
    expect(listed(lastAgent(thread(events)).entries)).toEqual(["Forgot the note “Tabs.”"]);
  });

  it("say that one did not go through in the words of any other failed step", () => {
    const events = log(...opening(), ...toolStep(1, fetched, false));
    expect(listed(lastAgent(thread(events)).entries)).toEqual([
      "Tried to read `https://example.com/fixtures`",
    ]);
  });

  it("offer no files and no fork after a step that only changed the notes", () => {
    const block = turn(fetched, remember);
    expect(toolEntry(block, "t2").afterSeq).not.toBeNull();
    expect(toolEntry(block, "t3").afterSeq).toBeNull();
  });

  it("start the thread of a session that was shown notes with them", () => {
    const events = log(
      ...opening(),
      ev.memoryShown({ id: "note_1", text: "Tabs." }),
      ...answer(1, "Hi."),
    );
    const blocks = thread(events);
    expect(shape(blocks)).toEqual(["notes", "user:delivered", "agent"]);
    expect(blocks[0]).toMatchObject({ seq: 5, notes: [{ id: "note_1", text: "Tabs." }] });
    // The same block as long as the notes are the same, so that it is not drawn again.
    const state = foldEvents(events);
    expect(buildThread(state, [])[0]).toBe(buildThread(state, [])[0]);
  });
});

// ---------------------------------------------------------------------------- sub-agents

const inside = (...events: EventData[]): EventData[] =>
  events.map((data) => ({ ...data, delegation: "d1" }) as EventData);

const delegate = call("d1", "delegate", { task: "write the notes" });

/** The agent's first step delegates, and the sub-agent's first step asks for a write. */
const delegating = (): EventData[] => [
  ...opening(),
  ev.modelRequested("c1", "r1", 1),
  modelCompleted("c1", {}),
  proposed(delegate),
  ev.toolStarted("d1"),
  ...inside(
    ev.modelRequested("s_c1", "r1", 1),
    modelCompleted("s_c1", {}),
    proposed(write("s1", "a.py")),
  ),
];

/** The write runs, the sub-agent answers, and that is the result of the delegation. */
const written: EventData[] = [
  ...inside(
    ev.toolStarted("s1"),
    ev.toolCompleted("s1", true),
    ev.snapshot("snap1", "s1"),
    ev.modelRequested("s_c2", "r1", 2),
    modelCompleted("s_c2", { text: "Wrote it." }),
  ),
  ev.toolCompleted("d1", true, "Wrote it."),
];

describe("a delegation", () => {
  const finished = () => log(...delegating(), ...written, ...answer(2, "Done."), ended());

  it("is one line of the work that holds the sub-agent's own lines", () => {
    const block = lastAgent(thread(finished()));
    expect(listed(block.entries)).toEqual(["Delegated “write the notes”"]);
    expect(listed(toolEntry(block, "d1").sub ?? [])).toEqual(["Wrote `a.py`"]);
    expect(block.summary && marked(block.summary.parts)).toBe("Delegated a task");
    expect(block.answer?.text).toBe("Done.");
  });

  it("words the web and note calls of its sub-agent like the agent's own", () => {
    const events = log(
      ...delegating().slice(0, -1),
      ...inside(
        proposed(call("s1", "web_search", { query: "fixtures" })),
        ev.toolStarted("s1"),
        ev.toolCompleted("s1", true),
        proposed(call("s2", "remember", { text: "Tabs." })),
        ev.toolStarted("s2"),
        ev.toolCompleted("s2", true),
      ),
    );
    const sub = toolEntry(lastAgent(thread(events)), "d1").sub ?? [];
    expect(listed(sub)).toEqual([
      "Searched the web for “fixtures”",
      "Saved the note “Tabs.”",
    ]);
    expect(sub[1]).toMatchObject({ afterSeq: null });
  });

  it("counts what the sub-agent changed as the block's, and is a point once it is over", () => {
    const events = finished();
    const block = lastAgent(thread(events));
    const end = events.find(
      (e) => e.data.type === "tool.completed" && e.data.call_id === "d1",
    )?.seq;
    expect(block.changes).toMatchObject({
      files: [{ path: "a.py", change: "written" }],
      after: "snap1",
    });
    expect(toolEntry(block, "d1")).toMatchObject({ recorded: true, afterSeq: end });
    expect(toolEntry(block, "d1").sub?.[0]).toMatchObject({ recorded: true });
    const points = pointsOf(foldEvents(events)).map((point) => point.where);
    expect(points).toContain("step 1");
    expect(points.filter((where) => where.includes("step"))).toEqual(["step 1"]);
  });

  it("says what its sub-agent is doing while it is at work", () => {
    const waiting = [
      ...delegating().slice(0, -1),
      ...inside(proposed(write("s1", "a.py"), { decision: "ask" }), ev.approvalRequested("s1")),
    ];
    const block = lastAgent(thread(log(...waiting)));
    expect(block.status).toMatchObject({
      kind: "waiting_for_approval",
      subAgent: true,
      stepNo: 1,
    });
    expect(foldEvents(log(...waiting)).pendingApprovals).toEqual(["s1"]);
  });

  it("keeps the streaming text of the sub-agent out of the block's answer", () => {
    const open = foldEvents(
      log(...delegating(), ...written.slice(0, 3), ...inside(ev.modelRequested("s_c2", "r1", 2))),
    );
    const streaming = applyDeltas(open, [delta("text", "s_c2", "Writing")]);
    const block = lastAgent(buildThread(streaming, []));
    expect(block.answer).toBeNull();
    expect(block.status).toMatchObject({ kind: "writing", subAgent: true, stepNo: 2 });
    expect(toolEntry(block, "d1").sub?.at(-1)).toMatchObject({ kind: "step", text: "Writing" });
  });

  it("that gave up is worded as work done, with the files it changed", () => {
    const failed = [
      ...delegating(),
      ...written.slice(0, 3),
      toolFailed("d1", "step_cap"),
      ...answer(2, "I could not."),
      ended(),
    ];
    const block = lastAgent(thread(log(...failed)));
    expect(toolEntry(block, "d1")).toMatchObject({ outcome: "failed" });
    expect(marked(toolEntry(block, "d1").label)).toBe("Delegated “write the notes”");
  });
});

describe("the steps of MCP tools", () => {
  const search = call("t1", "docs_search", { query: "setup" });
  const create = call("t2", "tickets_create_ticket", { title: "Broken" });
  const start = (unavailable: Record<string, "unreachable"> = {}): EventData[] => [
    ev.asking("docs", "tickets"),
    ...opening().slice(1),
    ev.offered(["docs_search", "tickets_create_ticket!", "recall"], unavailable),
  ];

  it("name the tool and its server", () => {
    const events = log(...start(), ...toolStep(1, search), ...toolStep(2, create));
    const block = lastAgent(thread(events));
    expect(listed(block.entries)).toEqual([
      "Called `search` on docs",
      "Called `create_ticket` on tickets",
    ]);
    expect(block.summary?.text).toBe("Called search on docs, called create_ticket on tickets");
  });

  it("say how often one was called, and that one did not go through", () => {
    const again = call("t3", "docs_search", { query: "more" });
    const twice = log(...start(), ...toolStep(1, search), ...toolStep(2, again));
    expect(lastAgent(thread(twice)).summary?.text).toBe("Called search on docs 2 times");
    const failed = log(...start(), ...toolStep(1, search, false));
    expect(listed(lastAgent(thread(failed)).entries)).toEqual(["Tried to call `search` on docs"]);
  });

  it("offer no files and no fork after a call that changed something of the server's", () => {
    const events = log(...start(), ...toolStep(1, search), ...toolStep(2, create));
    const block = lastAgent(thread(events));
    expect(toolEntry(block, "t1").afterSeq).not.toBeNull();
    expect(toolEntry(block, "t2").afterSeq).toBeNull();
  });

  it("are worded the same inside a delegation", () => {
    const events = log(
      ev.asking("docs"),
      ...delegating().slice(1, -1),
      ...inside(proposed(search), ev.toolStarted("t1"), ev.toolCompleted("t1", true)),
    );
    const sub = toolEntry(lastAgent(thread(events)), "d1").sub ?? [];
    expect(listed(sub)).toEqual(["Called `search` on docs"]);
  });

  it("are not looked for where a run had no tools of a server, which its block says", () => {
    const events = log(...start({ docs: "unreachable" }), ...answer(1, "Done."), ended());
    const block = lastAgent(thread(events));
    expect(block.unavailable).toEqual({ docs: "unreachable" });
    expect(block.entries).toEqual([]);
    expect(block.summary).toBeNull();
  });
});
