import { describe, expect, it } from "vitest";
import { call, ev, log } from "../state/fixtures.test-util";
import { foldEvents } from "../state/transcript";
import { buildRows } from "./rows";

const summary = (rows: ReturnType<typeof buildRows>) =>
  rows.map((row) => `${row.type}${"section" in row && row.section ? `:${row.section}` : ""}`);

describe("transcript rows", () => {
  it("numbers the run on its opening message and each step on its first row", () => {
    const rows = buildRows(
      foldEvents(
        log(
          ev.created(),
          ev.user("m1", "go"),
          ev.runStarted("r1"),
          ev.delivered("m1"),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", "Reading."),
          ev.toolRequested(call("t1")),
          ev.toolStarted("t1"),
          ev.toolCompleted("t1", true),
          ev.modelRequested("c2", "r1", 2),
          ev.modelCompleted("c2", "Done."),
          ev.runCompleted("r1"),
        ),
      ),
      [],
    );
    expect(summary(rows)).toEqual(["user:1", "step:1.1", "tool", "step:1.2", "run"]);
  });

  it("gives a silent step's number to the tool call it made", () => {
    const rows = buildRows(
      foldEvents(
        log(
          ev.created(),
          ev.user("m1", "go"),
          ev.runStarted("r1"),
          ev.delivered("m1"),
          ev.modelRequested("c1", "r1", 1),
          ev.modelCompleted("c1", ""),
          ev.toolRequested(call("t1")),
          ev.toolRequested(call("t2")),
        ),
      ),
      [],
    );
    expect(summary(rows)).toEqual(["user:1", "tool:1.1", "tool"]);
  });

  it("shows a step that is still waiting for its first token", () => {
    const rows = buildRows(
      foldEvents(
        log(
          ev.created(),
          ev.user("m1", "go"),
          ev.runStarted("r1"),
          ev.delivered("m1"),
          ev.modelRequested("c1", "r1", 1),
        ),
      ),
      [],
    );
    expect(summary(rows)).toEqual(["user:1", "step:1.1"]);
  });

  it("puts queued messages and unsent ones after the log, and drops a sent one once the log has it", () => {
    const transcript = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.user("m2", "also", "next_step"),
      ),
    );
    const outbox = [
      { messageId: "m2", text: "also", delivery: "next_step" as const, failed: null },
      { messageId: "m3", text: "and this", delivery: "after_turn" as const, failed: null },
    ];
    expect(summary(buildRows(transcript, outbox))).toEqual([
      "user:1",
      "step:1.1",
      "queued",
      "outbox",
    ]);
  });

  it("marks where a fork left its parent's history", () => {
    const parent = log(
      ev.created("ses_parent", 5),
      ev.user("m1", "go"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.modelRequested("c1", "r1", 1),
      ev.cancel(),
      ev.modelFailed("c1", "cancelled"),
      ev.runCompleted("r1", "cancelled"),
    );
    expect(summary(buildRows(foldEvents(parent), []))).toEqual([
      "user:1",
      "step:1.1",
      "fork",
      "note",
      "run",
    ]);
    expect(summary(buildRows(foldEvents(parent.slice(0, 5)), []))).toEqual([
      "user:1",
      "step:1.1",
      "fork",
    ]);
  });
});
