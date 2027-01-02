import { describe, expect, it } from "vitest";
import type { EventData, RunStatus } from "../../api/types";
import { call, ev, foldEvents, log } from "../../state/fixtures.test-util";
import {
  type AgentBlock,
  buildThread,
  type RunResult,
  type StepEntry,
  type ToolEntry,
} from "../../state/thread";
import {
  answerWords,
  callMark,
  callProblem,
  endWords,
  factsLine,
  noteWords,
  queuedWords,
  repairWords,
  statusParts,
  statusRing,
  stepProblem,
  stepTitle,
  tickName,
  tickNote,
  tickParts,
  unavailableWords,
} from "./words";

const opening = [ev.created(), ev.user("m1", "go"), ev.runStarted("r1"), ev.delivered("m1")];
const proposed = [ev.modelRequested("c1", "r1", 1), ev.modelCompleted("c1", "")];

const failed = (id: string, kind: string, message: string): EventData => ({
  type: "tool.completed",
  call_id: id,
  ok: false,
  output: "",
  error: { kind, message, retryable: false },
  refs: [],
  duration_ms: 12,
  truncated: false,
  full_output_path: null,
});

const block = (...bodies: EventData[]): AgentBlock => {
  const last = buildThread(foldEvents(log(...opening, ...bodies)), []).at(-1);
  if (last?.kind !== "agent") throw new Error("the thread does not end in an agent block");
  return last;
};

const said = (...bodies: EventData[]): string => {
  const { status } = block(...bodies);
  if (status === null) throw new Error("the block is not active");
  return statusParts(status)
    .map((part) => (part.code ? `\`${part.text}\`` : part.text))
    .join("");
};

const tool = (...bodies: EventData[]): ToolEntry => {
  const entry = block(...proposed, ...bodies).entries.find((e) => e.kind === "tool");
  if (entry?.kind !== "tool") throw new Error("the block has no tool call");
  return entry;
};

const step = (...bodies: EventData[]): StepEntry => {
  const entry = block(...bodies).entries.find((e) => e.kind === "step");
  if (entry?.kind !== "step") throw new Error("the block has no step entry");
  return entry;
};

const result = (over: Partial<RunResult>): RunResult => ({
  key: "e9",
  status: "completed",
  verified: null,
  error: null,
  steps: 6,
  tokens: 4400,
  cachedShare: "71%",
  ttftMs: 2400,
  queueMs: 0,
  durationMs: 48_000,
  ...over,
});

describe("the status line", () => {
  it("says what the run is doing in a word or two", () => {
    expect(said()).toBe("Starting");
    expect(said(ev.modelRequested("c1", "r1", 1))).toBe("Thinking");
    expect(said(ev.modelRequested("c1", "r1", 1), ev.modelFailed("c1", "queue_full"))).toBe(
      "Waiting for a model slot",
    );
    expect(said(...proposed, ev.toolRequested(call("t1")), ev.toolStarted("t1"))).toBe(
      "Reading `a.py`",
    );
    expect(said(...proposed, ev.toolRequested(call("t1")), ev.toolStarted("t1"), ev.cancel())).toBe(
      "Stopping",
    );
  });

  it("says “Working” between two steps", () => {
    const done = [...proposed, ev.toolRequested(call("t1")), ev.toolStarted("t1")];
    expect(said(...done, ev.toolCompleted("t1", true))).toBe("Working");
  });

  it("waits for the user with the ring that asks for them", () => {
    const asked = [...proposed, ev.toolRequested(call("t1", "edit_file"), "ask")];
    const { status } = block(...asked, ev.approvalRequested("t1"));
    expect(status && statusParts(status)).toEqual([{ text: "Waiting for you", code: false }]);
    expect(status && statusRing(status)).toBe("waiting");
  });

  it("says whose work it is while a sub-agent has it", () => {
    const delegation = [
      ...proposed,
      ev.toolRequested(call("d1", "delegate", { task: "look around" })),
      ev.toolStarted("d1"),
    ];
    const own = (data: EventData): EventData => ({ ...data, delegation: "d1" }) as EventData;
    expect(said(...delegation)).toBe("Sub-agent: starting");
    expect(said(...delegation, own(ev.modelRequested("s1", "r1", 1)))).toBe("Sub-agent: thinking");
    const reading = [
      own(ev.modelRequested("s1", "r1", 1)),
      own(ev.modelCompleted("s1", "")),
      own(ev.toolRequested(call("t1"))),
      own(ev.toolStarted("t1")),
    ];
    expect(said(...delegation, ...reading)).toBe("Sub-agent: reading `a.py`");

    const asked = [
      own(ev.toolRequested(call("t2", "edit_file"), "ask")),
      own(ev.approvalRequested("t2")),
    ];
    const entry = block(...delegation, ...asked).entries.at(-1);
    expect(entry?.kind === "tool" && callMark(entry)).toEqual({
      text: "needs your approval",
      tone: "warn",
    });
  });

  it("says that the model call waits for a slot, and how many were ahead when it joined", () => {
    const waiting = { kind: "waiting_for_slot", stepNo: 1, since: null } as const;
    const words = (ahead: number) => statusParts({ ...waiting, ahead });
    expect(words(0)).toEqual([{ text: "Waiting for a model slot", code: false }]);
    expect(words(1)).toEqual([
      { text: "Waiting for a model slot, 1 ahead when it joined", code: false },
    ]);
    expect(words(2)).toEqual([
      { text: "Waiting for a model slot, 2 ahead when it joined", code: false },
    ]);
    // Nothing works on the run meanwhile, and nobody has to act.
    expect(statusRing({ ...waiting, ahead: 2 })).toBe("idle");
  });

  it("says that the run waits for the model server, which nobody can speed up", () => {
    const waiting = { kind: "waiting_for_server", stepNo: 1, since: null } as const;
    expect(statusParts(waiting)).toEqual([{ text: "Waiting for the model server", code: false }]);
    expect(statusRing(waiting)).toBe("idle");
  });

  it("is live while the agent works and idle while it stops", () => {
    const thinking = block(ev.modelRequested("c1", "r1", 1)).status;
    const stopping = block(ev.modelRequested("c1", "r1", 1), ev.cancel()).status;
    expect(thinking && statusRing(thinking)).toBe("live");
    expect(stopping && statusRing(stopping)).toBe("idle");
  });
});

describe("what is said under an answer", () => {
  const answer = { key: "e1", text: "Done.", streaming: false, cut: false, forced: false };

  it("is nothing for one that ended on its own, or that is still arriving", () => {
    expect(answerWords(answer)).toBeNull();
    expect(answerWords({ ...answer, forced: true, streaming: true })).toBeNull();
  });

  it("names the output limit for one that the limit cut off", () => {
    expect(answerWords({ ...answer, cut: true })).toBe(
      "The answer was cut off at the output limit.",
    );
  });

  it("says that the harness asked for it, and that work may be left", () => {
    expect(answerWords({ ...answer, forced: true })).toBe(
      "The agent was repeating itself and was asked for its final answer, so some of the work may not be done.",
    );
  });

  it("says both for one that was asked for and cut off, and names no limit", () => {
    expect(answerWords({ ...answer, forced: true, cut: true })).toBe(
      "The answer was cut off. The agent was repeating itself and had been asked for its final answer.",
    );
  });
});

describe("a queued message", () => {
  it("says when it will reach the agent, by its delivery", () => {
    expect(queuedWords("after_turn", true)).toBe("Queued. Goes to the agent after this turn.");
    expect(queuedWords("next_step", true)).toBe("Queued. Goes to the agent at its next step.");
    expect(queuedWords("interrupt", true)).toBe("Queued. Interrupts the agent now.");
  });

  it("says the agent has not started when no run is open", () => {
    expect(queuedWords("after_turn", false)).toBe("Queued. The agent has not started on it yet.");
  });
});

describe("how a run ended", () => {
  it("says nothing of a run that simply completed", () => {
    expect(endWords(result({}))).toBeNull();
    expect(endWords(result({ verified: true }))).toBeNull();
  });

  it("says that a check still fails", () => {
    expect(endWords(result({ verified: false }))).toEqual({
      text: "Completed, but a completion check still fails.",
      ring: "bad",
    });
  });

  it.each<[RunStatus, string | null, string]>([
    [
      "failed",
      "The model gave no usable output",
      "The run failed. The model gave no usable output.",
    ],
    ["failed", null, "The run failed."],
    ["stalled", "It repeated a failing action.", "The run stalled. It repeated a failing action."],
    ["cancelled", null, "The run was stopped."],
  ])("says a run %s in plain words", (status, message, text) => {
    const error = message === null ? null : { kind: status, message, retryable: false };
    expect(endWords(result({ status, error }))?.text).toBe(text);
  });

  it("names the budget a run used up", () => {
    const over = (kind: string) =>
      endWords(
        result({ status: "budget_exhausted", error: { kind, message: "", retryable: false } }),
      );
    expect(over("max_steps")?.text).toBe("The run used up its step budget.");
    expect(over("max_tokens")?.text).toBe("The run used up its token budget.");
    expect(over("max_seconds")?.text).toBe("The run used up its time budget.");
    expect(over("other")?.text).toBe("The run used up its budget.");
  });

  it("marks a stopped run as idle and every other early end as bad", () => {
    expect(endWords(result({ status: "cancelled" }))?.ring).toBe("idle");
    expect(endWords(result({ status: "stalled" }))?.ring).toBe("bad");
  });
});

describe("the facts of a run", () => {
  it("are one line of steps, tokens, cache share and time to first token", () => {
    expect(factsLine(result({}))).toBe(
      "6 steps · 4.4k tokens · 71% of the prompt from cache · first token 2.4 s",
    );
  });

  it("leave out what is not known and say a queue wait of a second or more", () => {
    expect(factsLine(result({ steps: 1, cachedShare: null, ttftMs: null, queueMs: 2300 }))).toBe(
      "1 step · 4.4k tokens · waited 2.3 s for a slot",
    );
    expect(factsLine(result({ queueMs: 640 }))).not.toContain("waited");
  });
});

describe("harness notes", () => {
  it("say what a guard did and keep what it told the model for those who ask", () => {
    const stall = { type: "guard", guard: "stall", text: "You ran it three times." } as const;
    expect(noteWords({ ...stall, finalOnly: false })).toEqual({
      text: "The harness stepped in: the agent was repeating itself.",
      detail: "You ran it three times.",
    });
  });

  it("say when a file the request names was missing", () => {
    const text = "The request names `answer.txt`, and no file exists at that path.";
    expect(noteWords({ type: "guard", guard: "missing_file", finalOnly: false, text })).toEqual({
      text: "The harness sent the agent back to work: a requested file is missing.",
      detail: text,
    });
  });

  it("say when the stall guard took the tools away", () => {
    const text = "You ran it three times. No tools are available in your next step.";
    expect(noteWords({ type: "guard", guard: "stall", finalOnly: true, text })).toEqual({
      text: "The harness took the tools away and asked for the final answer: the agent was still repeating itself.",
      detail: text,
    });
  });

  it("say how much a compaction shortened", () => {
    const note = {
      type: "compaction" as const,
      strategy: "elide" as const,
      tokensBefore: 11_840,
      tokensAfter: 6120,
      elided: 2,
      summary: null,
    };
    expect(noteWords(note).text).toBe(
      "The harness compacted the context: 2 tool outputs shortened, 11.8k to 6.1k tokens.",
    );
    expect(noteWords({ ...note, strategy: "summarize", summary: "So far: ..." })).toEqual({
      text: "The harness compacted the context: earlier steps summarised, 11.8k to 6.1k tokens.",
      detail: "So far: ...",
    });
  });

  it("say who asked a run to stop when it was the user", () => {
    expect(noteWords({ type: "cancel", reason: "user" }).text).toBe("You asked the run to stop.");
    expect(noteWords({ type: "cancel", reason: "fork" }).text).toBe("A stop was requested.");
  });

  it("list the repairs of a call in one sentence", () => {
    expect(repairWords(["tool name: Read_File -> read_file", "removed a trailing comma"])).toBe(
      "The harness repaired this call: tool name: Read_File -> read_file; removed a trailing comma.",
    );
  });
});

describe("a tool call that did not go through", () => {
  it("is marked failed, with the error as a sentence", () => {
    const entry = tool(
      ev.toolRequested(call("t1")),
      ev.toolStarted("t1"),
      failed("t1", "not_found", "a.py does not exist"),
    );
    expect(callMark(entry)).toEqual({ text: "failed", tone: "bad" });
    expect(callProblem(entry)).toBe("a.py does not exist.");
  });

  it("is marked denied, and says so when the user denied it", () => {
    const asked = [ev.toolRequested(call("t1", "edit_file"), "ask"), ev.approvalRequested("t1")];
    const entry = tool(...asked, ev.approvalResolved("t1", "deny"), ev.toolCompleted("t1", false));
    expect(callMark(entry)?.text).toBe("denied");
    expect(callProblem(entry)).toBe("You denied this call.");
  });

  it("says why the permission mode refused it", () => {
    const entry = tool(
      ev.toolRequested(call("t1", "write_file"), "deny"),
      failed("t1", "denied", "write_file is not allowed: this session is read-only."),
    );
    expect(callProblem(entry)).toBe("write_file is not allowed: this session is read-only.");
  });

  it("asks for the user while it needs approval, and has no problem yet", () => {
    const entry = tool(
      ev.toolRequested(call("t1", "edit_file"), "ask"),
      ev.approvalRequested("t1"),
    );
    expect(callMark(entry)).toEqual({ text: "needs your approval", tone: "warn" });
    expect(callProblem(entry)).toBeNull();
  });

  it("is marked stopped when the run ended before it could finish", () => {
    const entry = tool(
      ev.toolRequested(call("t1")),
      ev.toolStarted("t1"),
      failed("t1", "cancelled", "The run ended first (cancelled)."),
    );
    expect(callMark(entry)?.text).toBe("stopped");
  });

  it("has no mark and no problem when it went well", () => {
    const entry = tool(
      ev.toolRequested(call("t1")),
      ev.toolStarted("t1"),
      ev.toolCompleted("t1", true),
    );
    expect(callMark(entry)).toBeNull();
    expect(callProblem(entry)).toBeNull();
  });
});

describe("a step that proposed no call", () => {
  it("is named for what went wrong with its model call", () => {
    const interrupted = step(ev.modelRequested("c1", "r1", 1), ev.modelFailed("c1", "interrupted"));
    expect(stepTitle(interrupted)).toBe("Model call stopped by your message");
    expect(stepProblem(interrupted)).toBe("A message you sent stopped this model call.");

    const broken = step(ev.modelRequested("c1", "r1", 1), ev.modelFailed("c1", "server_error"));
    expect(stepTitle(broken)).toBe("Model call failed");
    expect(stepProblem(broken)).toBe("server_error.");

    const away = step(ev.modelRequested("c1", "r1", 1), ev.modelFailed("c1", "connection"));
    expect(stepTitle(away)).toBe("Model server unreachable");
  });

  it("is named “Said” when it only wrote text the agent went on from", () => {
    const entry = step(
      ev.modelRequested("c1", "r1", 1),
      ev.modelCompleted("c1", "Let me look."),
      ev.modelRequested("c2", "r1", 2),
    );
    expect(stepTitle(entry)).toBe("Said");
    expect(stepProblem(entry)).toBeNull();
  });
});

describe("a call's tick on the line", () => {
  const edited = [
    ev.toolRequested(call("t1", "edit_file")),
    ev.toolStarted("t1"),
    ev.toolCompleted("t1", true),
  ];

  /** A call to read a.py that the harness had to repair. */
  const requestedWith = (repairs: string[]): EventData => ({
    type: "tool.requested",
    call: call("t1"),
    origin: "model",
    model_call_id: null,
    repairs,
    invalid: null,
    decision: "allow",
    rule: "",
  });

  /** The words of a tick's label, with what is set in the code font in backticks. */
  const labelOf = (entry: ToolEntry) =>
    tickParts(entry)
      .map((part) => (part.code ? `\`${part.text}\`` : part.text))
      .join("") + tickNote(entry);

  it("is labelled with its step and what the call did", () => {
    expect(labelOf(tool(...edited))).toBe("Step 1: edited `a.py`");
  });

  it("is named as the way back to the step", () => {
    expect(tickName(tool(...edited, ev.snapshot("snap_1", "t1")))).toBe(
      "Rewind to step 1: edited a.py",
    );
  });

  it("says that the call failed, or that the harness repaired it", () => {
    const broke = tool(
      ev.toolRequested(call("t1")),
      ev.toolStarted("t1"),
      failed("t1", "not_found", "a.py does not exist"),
    );
    expect(labelOf(broke)).toBe("Step 1: tried to read `a.py` (failed)");

    const repaired = tool(
      requestedWith(["tool name: Read_File -> read_file"]),
      ev.toolStarted("t1"),
      ev.toolCompleted("t1", true),
    );
    expect(labelOf(repaired)).toBe("Step 1: read `a.py` (the harness repaired the call)");
  });

  it("says only that it failed for a repaired call that failed all the same", () => {
    const both = tool(
      requestedWith(["arguments: removed a trailing comma"]),
      ev.toolStarted("t1"),
      failed("t1", "not_found", "a.py does not exist"),
    );
    expect(labelOf(both)).toBe("Step 1: tried to read `a.py` (failed)");
  });

  it("says that the harness made the call when no step proposed it", () => {
    const byHarness = block(
      {
        type: "tool.requested",
        call: call("h1", "list_files", { path: "." }),
        origin: "harness",
        model_call_id: null,
        repairs: [],
        invalid: null,
        decision: "allow",
        rule: "harness",
      },
      ev.toolStarted("h1"),
      ev.toolCompleted("h1", true),
    ).entries[0];
    if (byHarness?.kind !== "tool") throw new Error("the block has no tool call");
    expect(labelOf(byHarness)).toBe("A call by the harness: listed the workspace");
  });
});

describe("servers a run had no tools from", () => {
  it("are named with why, a line for each reason", () => {
    expect(
      unavailableWords({
        docs: "unreachable",
        billing: "pin_mismatch",
        tickets: "unreachable",
        old: "not_configured",
      }),
    ).toEqual([
      "docs and tickets could not be reached, so the agent did not have their tools.",
      "The tools of billing changed after the operator approved them, so the agent did not have them.",
      "old is no longer set up on this server, so the agent did not have its tools.",
    ]);
    expect(unavailableWords({ a: "unreachable", b: "unreachable", c: "unreachable" })).toEqual([
      "a, b and c could not be reached, so the agent did not have their tools.",
    ]);
    expect(unavailableWords({})).toEqual([]);
  });
});
