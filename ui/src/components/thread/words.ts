// How the thread words what the log says: the live status, a queued message, how a run ended,
// harness notes, calls and model calls that went wrong, and the facts of a run.

import type { Delivery, Unavailable } from "../../api/types";
import { formatDuration, formatTokens, sentence } from "../../format";
import type {
  Answer,
  NoteEntry,
  Part,
  RunResult,
  Status,
  StepEntry,
  ToolEntry,
} from "../../state/thread";
import type { RingState } from "../Ring";

const plain = (text: string): Part => ({ text, code: false });

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function statusParts(status: Status): Part[] {
  const parts = doingParts(status);
  if (!status.subAgent) return parts;
  const [first, ...rest] = parts;
  if (!first) return parts;
  // A file name or a command keeps its letters; a word after the colon starts small.
  const text = first.code ? first.text : first.text.charAt(0).toLowerCase() + first.text.slice(1);
  return [plain("Sub-agent: "), { ...first, text }, ...rest];
}

function doingParts(status: Status): Part[] {
  switch (status.kind) {
    case "preparing":
      return [plain(status.stepNo === null ? "Starting" : "Working")];
    case "waiting_for_slot":
      return [
        // The count is from the moment the call joined the queue: the server does not update it.
        plain(
          `Waiting for a model slot${status.ahead > 0 ? `, ${status.ahead} ahead when it joined` : ""}`,
        ),
      ];
    case "waiting_for_server":
      return [plain("Waiting for the model server")];
    case "thinking":
      return [plain("Thinking")];
    case "writing":
      return [plain("Writing")];
    case "running_tool":
      return status.call.label;
    case "waiting_for_approval":
      return [plain("Waiting for you")];
    case "checking":
      return [plain("Running the check "), { text: status.check.command, code: true }];
    case "stopping":
      return [plain("Stopping")];
  }
}

export function statusRing(status: Status): RingState {
  switch (status.kind) {
    case "waiting_for_approval":
      return "waiting";
    // Nothing works on the run meanwhile.
    case "stopping":
    case "waiting_for_slot":
    case "waiting_for_server":
      return "idle";
    default:
      return "live";
  }
}

/** When a message the server holds will reach the agent. */
export function queuedWords(delivery: Delivery, runOpen: boolean): string {
  if (!runOpen) return "Queued. The agent has not started on it yet.";
  if (delivery === "next_step") return "Queued. Goes to the agent at its next step.";
  if (delivery === "interrupt") return "Queued. Interrupts the agent now.";
  return "Queued. Goes to the agent after this turn.";
}

const BUDGETS: Record<string, string> = {
  max_steps: "step",
  max_tokens: "token",
  max_seconds: "time",
};

/** How a run ended, when it did not simply complete. */
export function endWords(result: RunResult): { text: string; ring: RingState } | null {
  const said = result.error?.message ? sentence(result.error.message) : null;
  switch (result.status) {
    case "completed":
      return result.verified === false
        ? { text: "Completed, but a completion check still fails.", ring: "bad" }
        : null;
    case "failed":
      return { text: said ? `The run failed. ${said}` : "The run failed.", ring: "bad" };
    case "cancelled":
      return { text: "The run was stopped.", ring: "idle" };
    case "stalled":
      return { text: said ? `The run stalled. ${said}` : "The run stalled.", ring: "bad" };
    case "budget_exhausted": {
      const budget = BUDGETS[result.error?.kind ?? ""];
      return {
        text: budget ? `The run used up its ${budget} budget.` : "The run used up its budget.",
        ring: "bad",
      };
    }
  }
}

/** The facts of a run in one line. Queue wait is said only when it was long enough to feel. */
export function factsLine(result: RunResult): string {
  const facts = [count(result.steps, "step"), `${formatTokens(result.tokens)} tokens`];
  if (result.cachedShare !== null) facts.push(`${result.cachedShare} of the prompt from cache`);
  if (result.ttftMs !== null) facts.push(`first token ${formatDuration(result.ttftMs)}`);
  if (result.queueMs >= 1000) facts.push(`waited ${formatDuration(result.queueMs)} for a slot`);
  return facts.join(" · ");
}

/**
 * What is said under an answer that may fall short: the harness asked for it as the final one, or
 * a limit cut it off. Null for any other, and while the answer is still arriving.
 */
export function answerWords({ streaming, cut, forced }: Answer): string | null {
  if (streaming) return null;
  if (!forced) return cut ? "The answer was cut off at the output limit." : null;
  // Cut at the bound or at the output limit: the log does not say which, so neither is named.
  return cut
    ? "The answer was cut off. The agent was repeating itself and had been asked for its final answer."
    : "The agent was repeating itself and was asked for its final answer, so some of the work may not be done.";
}

/** "docs", "docs and tickets", "docs, tickets and billing". */
const named = (names: readonly string[]): string =>
  names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;

const UNAVAILABLE: Record<Unavailable, (names: readonly string[]) => string> = {
  unreachable: (names) =>
    `${named(names)} could not be reached, so the agent did not have ${
      names.length === 1 ? "its" : "their"
    } tools.`,
  pin_mismatch: (names) =>
    `The tools of ${named(names)} changed after the operator approved them, so the agent did not have them.`,
  not_configured: (names) =>
    names.length === 1
      ? `${named(names)} is no longer set up on this server, so the agent did not have its tools.`
      : `${named(names)} are no longer set up on this server, so the agent did not have their tools.`,
};

/** Why the agent had no tools of the servers a session asked for, a line for each reason. */
export function unavailableWords(servers: Readonly<Record<string, Unavailable>>): string[] {
  return Object.entries(UNAVAILABLE).flatMap(([reason, words]) => {
    const names = Object.keys(servers).filter((name) => servers[name] === reason);
    return names.length === 0 ? [] : [words(names)];
  });
}

/** A harness note in one line, and what it told the model or kept, to read on request. */
export function noteWords(note: NoteEntry["note"]): { text: string; detail: string | null } {
  switch (note.type) {
    case "guard": {
      if (note.finalOnly) {
        return {
          text: "The harness took the tools away and asked for the final answer: the agent was still repeating itself.",
          detail: note.text || null,
        };
      }
      const text = {
        stall: "The harness stepped in: the agent was repeating itself.",
        repair_limit: "The harness stepped in: too many calls in a row were not valid.",
        check_failed: "The harness sent the agent back to work: a completion check failed.",
        empty_output: "The harness asked the model again: it could not use the output.",
        missing_file: "The harness sent the agent back to work: a requested file is missing.",
      }[note.guard];
      return { text, detail: note.text || null };
    }
    case "compaction": {
      const what =
        note.strategy === "summarize"
          ? "earlier steps summarised"
          : `${count(note.elided, "tool output")} shortened`;
      const size = `${formatTokens(note.tokensBefore)} to ${formatTokens(note.tokensAfter)} tokens`;
      return {
        text: `The harness compacted the context: ${what}, ${size}.`,
        detail: note.summary,
      };
    }
    case "cancel":
      return {
        text: note.reason === "user" ? "You asked the run to stop." : "A stop was requested.",
        detail: null,
      };
  }
}

export function repairWords(repairs: readonly string[]): string {
  return `The harness repaired this call: ${repairs.join("; ")}.`;
}

/** The one-line name of a step that proposed no call. */
export function stepTitle(entry: StepEntry): string {
  if (entry.error !== null) {
    if (entry.error.kind === "interrupted") return "Model call stopped by your message";
    if (entry.error.kind === "cancelled") return "Model call stopped";
    if (entry.error.kind === "queue_full") return "Model server busy, called again";
    if (entry.error.kind === "connection") return "Model server unreachable";
    return "Model call failed";
  }
  if (entry.parseError !== null) return "Output the harness could not use";
  return entry.reasoning.trim() !== "" ? "Thought" : "Said";
}

/** What went wrong in a step, in a sentence. Null when nothing did. */
export function stepProblem(entry: StepEntry): string | null {
  if (entry.parseError !== null) {
    return `The harness could not use this output. ${sentence(entry.parseError.message)}`;
  }
  if (entry.error === null) return null;
  if (entry.error.kind === "interrupted") return "A message you sent stopped this model call.";
  if (entry.error.kind === "cancelled") return "The model call was stopped with the run.";
  return sentence(entry.error.message || `The model call failed (${entry.error.kind})`);
}

/** The word that marks a call which did not go through, beside its label. */
export function callMark(entry: ToolEntry): { text: string; tone: "bad" | "warn" } | null {
  // A delegation whose sub-agent waits for an approval needs it as much as the call itself.
  if (entry.sub?.some((line) => line.kind === "tool" && line.outcome === "waiting")) {
    return { text: "needs your approval", tone: "warn" };
  }
  switch (entry.outcome) {
    case "failed":
      return { text: entry.item.error?.kind === "cancelled" ? "stopped" : "failed", tone: "bad" };
    case "invalid":
      return { text: "not valid", tone: "bad" };
    case "denied":
      return { text: "denied", tone: "bad" };
    case "waiting":
      return { text: "needs your approval", tone: "warn" };
    default:
      return null;
  }
}

/** Why a call did not go through, in a sentence. Null for one that did, or may still. */
export function callProblem(entry: ToolEntry): string | null {
  const { item, outcome } = entry;
  if (outcome === "invalid") return sentence(item.invalid?.message || "The call was not valid");
  if (outcome === "denied") {
    if (item.approval?.status !== "denied") {
      return sentence(item.error?.message || "The call was not allowed");
    }
    return item.approval.note
      ? `You denied this call: ${sentence(item.approval.note)}`
      : "You denied this call.";
  }
  if (outcome === "failed") return sentence(item.error?.message || "The call failed");
  return null;
}

/**
 * A call as the label of its tick on the line words it: "Step 3: edited `parser.py`". What
 * `tickNote` says of the call follows it.
 */
export function tickParts(entry: ToolEntry): Part[] {
  const [verb, ...rest] = entry.label;
  const which = entry.stepNo === null ? "A call by the harness" : `Step ${entry.stepNo}`;
  const did = verb?.text ?? "";
  return [plain(`${which}: ${did.charAt(0).toLowerCase()}${did.slice(1)}`), ...rest];
}

/** What a tick's label ends with: what went wrong with the call, or that it was repaired. */
export function tickNote(entry: ToolEntry): string {
  const mark = callMark(entry);
  if (mark) return ` (${mark.text})`;
  return entry.item.repairs.length > 0 ? " (the harness repaired the call)" : "";
}

/** The name of a tick that rewinds to its call: "Rewind to step 3: edited parser.py". */
export function tickName(entry: ToolEntry): string {
  const said = [...tickParts(entry).map((part) => part.text), tickNote(entry)].join("");
  return `Rewind to ${said.charAt(0).toLowerCase()}${said.slice(1)}`;
}

export function filesChangedWords(files: number): string {
  return `${count(files, "file")} changed`;
}
