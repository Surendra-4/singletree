import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { EventData } from "../../api/types";
import { call, ev, foldEvents, log } from "../../state/fixtures.test-util";
import { buildThread } from "../../state/thread";
import { Entries } from "./Entries";

/** The work list of the block that `bodies` make, as it is drawn when it is unfolded. */
function drawn(...bodies: EventData[]): string {
  const opening = [ev.created(), ev.user("m1", "go"), ev.runStarted("r1"), ev.delivered("m1")];
  const last = buildThread(foldEvents(log(...opening, ...bodies)), []).at(-1);
  if (last?.kind !== "agent") throw new Error("the thread does not end in an agent block");
  const { entries } = last;
  return renderToStaticMarkup(createElement(Entries, { entries, until: null, marked: false }));
}

const step = (id: string, no: number) => [
  ev.modelRequested(id, "r1", no),
  ev.modelCompleted(id, ""),
];

const exited: EventData = {
  type: "tool.completed",
  call_id: "t1",
  ok: false,
  output: "",
  error: { kind: "exit_code", message: "The command exited with code 1.", retryable: false },
  refs: [],
  duration_ms: 12,
  truncated: false,
  full_output_path: null,
};

const checked = (name: string, ok: boolean): EventData => ({
  type: "check.completed",
  name,
  ok,
  exit_code: ok ? 0 : 1,
  output: "",
  duration_ms: 500,
});

describe("a line of the work list", () => {
  // The first of the two parts is the one that is cut with an ellipsis when the line is too long.
  const line = (words: string, mark: string) =>
    `<span class="marked"><span>${words}</span><span> ${mark}</span></span>`;
  const failed = '<span class="mark bad">failed</span>';

  it("keeps the mark of a call apart from the words that are cut short", () => {
    const html = drawn(
      ...step("c1", 1),
      ev.toolRequested(call("t1", "run", { command: "pytest -q" })),
      ev.toolStarted("t1"),
      exited,
    );
    expect(html).toContain(line("Ran <code>pytest -q</code>", failed));
  });

  it("keeps how a check ended apart from its command in the same way", () => {
    // A check is a line of the list once the model was called again after it.
    const html = drawn(
      ...step("c1", 1),
      checked("lint", true),
      checked("tests", false),
      ...step("c2", 2),
    );
    expect(html).toContain(line("Check <code>lint</code>", "passed"));
    expect(html).toContain(line("Check <code>tests</code>", failed));
  });

  it("is one run of words when it has no mark", () => {
    const html = drawn(
      ...step("c1", 1),
      ev.toolRequested(call("t1", "run", { command: "pytest -q" })),
      ev.toolStarted("t1"),
      ev.toolCompleted("t1", true),
    );
    expect(html).toContain("<span>Ran <code>pytest -q</code></span>");
    expect(html).not.toContain("marked");
  });
});
