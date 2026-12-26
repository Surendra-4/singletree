import { describe, expect, it } from "vitest";
import type { EventData } from "../api/types";
import type { OutboxMessage } from "./app";
import { call, ev, foldEvents, log } from "./fixtures.test-util";
import { happenedBy, type Point, pointsOf, relationOf, stepFrom, whereOf } from "./rewind";
import { buildThread, type ForkBlock } from "./thread";

/** A run of three steps: the first reads a file, the second edits one, the third answers. */
const run = (n: number): EventData[] => [
  ev.user(`m${n}`, "do it"),
  ev.runStarted(`r${n}`),
  ev.delivered(`m${n}`),
  ev.modelRequested(`c${n}a`, `r${n}`, 1),
  ev.modelCompleted(`c${n}a`, ""),
  ev.toolRequested(call(`t${n}a`)),
  ev.toolStarted(`t${n}a`),
  ev.toolCompleted(`t${n}a`, true),
  ev.modelRequested(`c${n}b`, `r${n}`, 2),
  ev.modelCompleted(`c${n}b`, ""),
  ev.toolRequested(call(`t${n}b`, "edit_file")),
  ev.toolStarted(`t${n}b`),
  ev.toolCompleted(`t${n}b`, true),
  ev.snapshot(`snap_${n}`, `t${n}b`),
  ev.modelRequested(`c${n}c`, `r${n}`, 3),
  ev.modelCompleted(`c${n}c`, "Done."),
  ev.runCompleted(`r${n}`),
];

// Event 1 creates the session. Run 1 is events 2 to 18: its message is sent at 2 and delivered
// at 4, the edit of step 2 ends at 14 and is recorded at 15, the run ends at 18. Run 2 is
// events 19 to 35, each seventeen later.
const oneRun = foldEvents(log(ev.created(), ...run(1)));
const twoRuns = foldEvents(log(ev.created(), ...run(1), ...run(2)));

describe("the points a view can be rewound to", () => {
  it("are before each message, after each recorded call and the end of each run", () => {
    expect(pointsOf(twoRuns)).toEqual([
      { seq: 1, where: "before your first message" },
      { seq: 15, where: "step 2 of the first run" },
      { seq: 18, where: "the end of the first run" },
      { seq: 32, where: "step 2 of the second run" },
    ]);
  });

  it("leave out a call the workspace was not recorded after", () => {
    // The read of step 1 ends at event 9.
    expect(pointsOf(twoRuns).map((point) => point.seq)).not.toContain(9);
  });

  it("leave out the end of the log, which is now", () => {
    expect(pointsOf(oneRun).map((point) => point.seq)).toEqual([1, 15]);
    // A message that waits after the run makes the run's end an earlier point.
    const queued = foldEvents(log(ev.created(), ...run(1), ev.user("m2", "and then")));
    expect(pointsOf(queued).map((point) => point.seq)).toEqual([1, 15, 18]);
  });

  it("do not name the run in a session that has one", () => {
    expect(pointsOf(oneRun)[1]).toEqual({ seq: 15, where: "step 2" });
    const queued = foldEvents(log(ev.created(), ...run(1), ev.user("m2", "and then")));
    expect(whereOf(pointsOf(queued), 18)).toBe("the end of the run");
  });

  it("name the end of a run and not the message after it, where the two are one event", () => {
    // The second message is sent at 19, so the point before it is 18, where run 1 ends.
    expect(whereOf(pointsOf(twoRuns), 18)).toBe("the end of the first run");
  });

  it("name the call when a step proposed more than one", () => {
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", ""),
        ev.toolRequested(call("t1", "edit_file")),
        ev.toolRequested(call("t2", "write_file")),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", true),
        ev.snapshot("snap_1", "t1"),
        ev.toolStarted("t2"),
        ev.toolCompleted("t2", true),
        ev.snapshot("snap_2", "t2"),
        ev.modelRequested("c2", "r1", 2),
      ),
    );
    expect(pointsOf(session).slice(1)).toEqual([
      { seq: 11, where: "call 1 of step 1" },
      { seq: 14, where: "call 2 of step 1" },
    ]);
  });

  it("have none before a message that was sent into a run", () => {
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.user("m2", "wait", "next_step"),
        ev.modelCompleted("c1", "On it."),
        ev.delivered("m2"),
        ev.modelRequested("c2", "r1", 2),
      ),
    );
    expect(pointsOf(session)).toEqual([{ seq: 1, where: "before your first message" }]);
  });

  it("say so when the harness made the call", () => {
    const byHarness: EventData = {
      type: "tool.requested",
      call: call("h1", "write_file"),
      origin: "harness",
      model_call_id: null,
      repairs: [],
      invalid: null,
      decision: "allow",
      rule: "harness",
    };
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        byHarness,
        ev.toolStarted("h1"),
        ev.toolCompleted("h1", true),
        ev.snapshot("snap_1", "h1"),
        ev.modelRequested("c1", "r1", 1),
      ),
    );
    expect(whereOf(pointsOf(session), 8)).toBe("a call the harness made");
  });

  it("name a message by its place where nothing else ends before it", () => {
    // Two messages are sent one after the other, and then the run starts.
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.user("m2", "and this"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.delivered("m2"),
        ev.modelRequested("c1", "r1", 1),
      ),
    );
    expect(pointsOf(session)).toEqual([
      { seq: 1, where: "before your first message" },
      { seq: 2, where: "before your second message" },
    ]);
  });

  it("name a run past the tenth by its number", () => {
    const turns = Array.from({ length: 11 }, (_, n) => run(n + 1)).flat();
    const session = foldEvents(log(ev.created(), ...turns, ev.user("m12", "one more")));
    expect(pointsOf(session).at(-1)?.where).toBe("the end of run 11");
  });

  it("are the same list for the same transcript", () => {
    expect(pointsOf(twoRuns)).toBe(pointsOf(twoRuns));
  });

  it("fall back to plain words for an event that is not a point", () => {
    expect(whereOf(pointsOf(twoRuns), 7)).toBe("an earlier point");
  });
});

describe("stepping between the points", () => {
  const points = pointsOf(twoRuns);

  it("goes back from now to the newest point, and on to older ones", () => {
    expect(stepFrom(points, null, -1)).toBe(32);
    expect(stepFrom(points, 32, -1)).toBe(18);
    expect(stepFrom(points, 15, -1)).toBe(1);
  });

  it("stays on the oldest point when asked to go back from it", () => {
    expect(stepFrom(points, 1, -1)).toBe(1);
  });

  it("goes forward to the next point, and from the newest to now", () => {
    expect(stepFrom(points, 1, 1)).toBe(15);
    expect(stepFrom(points, 18, 1)).toBe(32);
    expect(stepFrom(points, 32, 1)).toBeNull();
  });

  it("has nowhere to go forward from now, and nowhere to go back to in an empty session", () => {
    expect(stepFrom(points, null, 1)).toBeNull();
    expect(stepFrom([], null, -1)).toBeNull();
  });

  it("steps from an event that is not a point to the points around it", () => {
    expect(stepFrom(points, 20, -1)).toBe(18);
    expect(stepFrom(points, 20, 1)).toBe(32);
  });

  it("replays a session by going forward until it arrives at now", () => {
    const visited: (number | null)[] = [];
    const walk = (from: readonly Point[], start: number) => {
      for (let at: number | null = start; at !== null; ) {
        at = stepFrom(from, at, 1);
        visited.push(at);
      }
    };
    walk(points, 1);
    expect(visited).toEqual([15, 18, 32, null]);
  });
});

describe("how a block lies to the point a view is rewound to", () => {
  // The bubbles are delivered at events 4 and 21; the agent's blocks are events 5 to 18 and
  // 22 to 35.
  const blocks = buildThread(twoRuns, []);
  const relations = (seq: number) => blocks.map((block) => relationOf(block, seq));

  it("is past for what had happened by then and future for what had not", () => {
    expect(relations(18)).toEqual(["past", "past", "future", "future"]);
    expect(relations(1)).toEqual(["future", "future", "future", "future"]);
  });

  it("is split for the block the agent was in the middle of", () => {
    expect(relations(15)).toEqual(["past", "split", "future", "future"]);
    expect(relations(32)).toEqual(["past", "past", "past", "split"]);
  });

  it("is split for a block at work, also when all it has logged lies before the point", () => {
    // The step's call is recorded at event 10, and then a message is queued for the next step.
    const working = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", ""),
        ev.toolRequested(call("t1", "edit_file")),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", true),
        ev.snapshot("snap_1", "t1"),
        ev.user("m2", "wait", "next_step"),
      ),
    );
    const block = buildThread(working, []).find((one) => one.kind === "agent");
    if (block?.kind !== "agent") throw new Error("the run has no block");
    expect(block.seqEnd).toBe(10);
    expect(relationOf(block, 10)).toBe("split");
  });

  it("is future for a message the log does not hold yet", () => {
    const outbox: OutboxMessage[] = [
      { messageId: "m9", text: "next", delivery: "after_turn", failed: null },
    ];
    const unsent = buildThread(twoRuns, outbox).at(-1);
    expect(unsent?.kind).toBe("user");
    if (unsent) expect(relationOf(unsent, 32)).toBe("future");
  });

  it("is future for a block of an open run that has logged nothing", () => {
    const starting = foldEvents(
      log(ev.created(), ...run(1), ev.user("m2", "go on"), ev.runStarted("r2"), ev.delivered("m2")),
    );
    const live = buildThread(starting, []).at(-1);
    expect(live?.kind).toBe("agent");
    if (live) expect(relationOf(live, 18)).toBe("future");
  });

  it("is past for a message once it was sent, before the agent had it", () => {
    // Two messages are sent at events 2 and 3, and the run that takes them delivers them later.
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.user("m2", "and this"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.delivered("m2"),
        ev.modelRequested("c1", "r1", 1),
      ),
    );
    const lies = buildThread(session, []).map((block) => relationOf(block, 2));
    expect(lies).toEqual(["past", "future", "future"]);
  });

  it("places the mark of a fork by the event the fork was made at", () => {
    const fork: ForkBlock = { kind: "fork", key: "fork", parentId: "ses_0", atSeq: 18 };
    expect(relationOf(fork, 18)).toBe("past");
    expect(relationOf(fork, 15)).toBe("future");
  });
});

describe("which lines of a block's work had happened at the point", () => {
  // One step proposes two edits at events 7 and 8. The first is recorded at 11, the second at 14.
  const entriesOf = (...rest: EventData[]) => {
    const session = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", ""),
        ev.toolRequested(call("t1", "edit_file")),
        ev.toolRequested(call("t2", "edit_file")),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", true),
        ev.snapshot("snap_1", "t1"),
        ev.toolStarted("t2"),
        ...rest,
      ),
    );
    const block = buildThread(session, []).at(-1);
    return block?.kind === "agent" ? block.entries : [];
  };

  it("counts a call from its end and not from when it was asked for", () => {
    const entries = entriesOf(ev.toolCompleted("t2", true), ev.snapshot("snap_2", "t2"));
    expect(entries.map((entry) => happenedBy(entry, 11))).toEqual([true, false]);
    expect(entries.map((entry) => happenedBy(entry, 14))).toEqual([true, true]);
  });

  it("leaves out a call that is still open", () => {
    expect(entriesOf().map((entry) => happenedBy(entry, 12))).toEqual([true, false]);
  });
});
