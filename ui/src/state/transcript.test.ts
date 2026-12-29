import { describe, expect, it, vi } from "vitest";
import type { Delta, EventData, SessionEvent } from "../api/types";
import { call, ev, foldEvents, log } from "./fixtures.test-util";
import {
  applyDeltas,
  applyEvents,
  emptyTranscript,
  type Item,
  isRecorded,
  markLiveStale,
  type StepItem,
  serverWait,
  slotWait,
  snapshotAt,
  statusOf,
  type ToolItem,
  type Transcript,
} from "./transcript";

const delta = (kind: Delta["kind"], callId: string, text: string): Delta => ({
  type: "delta",
  kind,
  call_id: callId,
  text,
});

const queued = (callId: string, ahead?: number): Delta => ({
  ...delta("status", callId, "queued"),
  ahead,
});

const step = (state: Transcript, callId: string): StepItem => {
  const item = state.items.find((i) => i.kind === "step" && i.callId === callId);
  if (item?.kind !== "step") throw new Error(`no step ${callId}`);
  return item;
};

const tool = (state: Transcript, callId: string): ToolItem => {
  const item = state.items.find((i) => i.kind === "tool" && i.callId === callId);
  if (item?.kind !== "tool") throw new Error(`no tool ${callId}`);
  return item;
};

const kinds = (items: readonly Item[]) => items.map((i) => i.kind);

/** One finished run: a message, a step that reads a file, a final answer. */
const finishedRun = (): SessionEvent[] =>
  log(
    ev.created(),
    ev.user("m1", "fix it"),
    ev.runStarted("r1"),
    ev.delivered("m1"),
    ev.modelRequested("c1", "r1", 1),
    ev.modelCompleted("c1", "Reading the file.", 120, 310),
    ev.toolRequested(call("t1")),
    ev.toolStarted("t1"),
    ev.toolCompleted("t1", true, "1: x = 1"),
    ev.modelRequested("c2", "r1", 2),
    ev.modelCompleted("c2", "Done.", 30, 200),
    ev.runCompleted("r1"),
  );

describe("replay", () => {
  it("folds a finished run into message, steps, tool row and footer", () => {
    const state = foldEvents(finishedRun());
    expect(kinds(state.items)).toEqual(["user", "step", "tool", "step", "run"]);
    expect(state.lastSeq).toBe(12);
    expect(state.run).toBeNull();
    expect(statusOf(state)).toBe("idle");
    expect(step(state, "c1").text).toBe("Reading the file.");
    expect(step(state, "c1").streaming).toBe(false);
    expect(tool(state, "t1")).toMatchObject({ state: "ok", output: "1: x = 1", durationMs: 12 });
  });

  it("numbers runs and steps, and puts the run number on the message that opens it", () => {
    const state = foldEvents(finishedRun());
    expect(state.items[0]).toMatchObject({ kind: "user", runNo: 1, delivered: true });
    expect(step(state, "c2")).toMatchObject({ runNo: 1, stepNo: 2 });
  });

  it("sums queue wait over the run and keeps the first call's time to first token", () => {
    const footer = foldEvents(finishedRun()).items.at(-1);
    expect(footer).toMatchObject({
      kind: "run",
      queueMs: 150,
      ttftMs: 310,
      steps: 1,
      status: "completed",
    });
  });

  it("gives the same transcript whether the log arrives at once or one event at a time", () => {
    const events = finishedRun();
    let incremental = emptyTranscript;
    for (const event of events) incremental = applyEvents(incremental, [event]);
    expect(incremental).toEqual(foldEvents(events));
  });

  it("knows when the session last moved on, which a message being queued does not do", () => {
    const events = log(
      ev.created(),
      ev.user("m1", "go"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.modelRequested("c1", "r1", 1),
      ev.user("m2", "wait"),
    );
    expect(foldEvents(events.slice(0, 2)).movedAt).toBe(events[0]?.ts);
    expect(foldEvents(events.slice(0, 5)).movedAt).toBe(events[4]?.ts);
    expect(foldEvents(events).movedAt).toBe(events[4]?.ts);
  });

  it("folds a prefix of the log to the session as of that event", () => {
    const state = foldEvents(finishedRun().slice(0, 8));
    expect(statusOf(state)).toBe("running");
    expect(tool(state, "t1").state).toBe("running");
    expect(state.run).toMatchObject({ runNo: 1, steps: 1 });
  });
});

describe("idempotence and ordering", () => {
  it("ignores an event whose seq it has already seen", () => {
    const events = finishedRun();
    const once = foldEvents(events);
    expect(applyEvents(once, events)).toBe(once);
    expect(applyEvents(once, events.slice(3, 9))).toBe(once);
  });

  it("applies an overlapping batch only from the first new seq", () => {
    const events = finishedRun();
    const partial = foldEvents(events.slice(0, 6));
    expect(applyEvents(partial, events.slice(2))).toEqual(foldEvents(events));
  });

  it("stops at an event that skips ahead, which the server's stream never sends", () => {
    const events = finishedRun();
    const sixth = foldEvents(events.slice(0, 6));
    expect(applyEvents(sixth, events.slice(7))).toBe(sixth);
    expect(
      applyEvents(
        sixth,
        [events[6], events[8]].filter((e) => e !== undefined),
      ).lastSeq,
    ).toBe(7);
  });
});

describe("live output", () => {
  const streaming = () =>
    foldEvents(
      log(
        ev.created(),
        ev.user("m1", "hi"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
      ),
    );

  it("merges text and reasoning deltas into the step in flight", () => {
    const state = applyDeltas(streaming(), [
      delta("reasoning", "c1", "Think"),
      delta("text", "c1", "Hel"),
      delta("reasoning", "c1", "ing."),
      delta("text", "c1", "lo"),
    ]);
    expect(step(state, "c1")).toMatchObject({
      text: "Hello",
      reasoning: "Thinking.",
      streaming: true,
    });
  });

  it("replaces the streamed text with the final event", () => {
    const live = applyDeltas(streaming(), [delta("text", "c1", "Hel")]);
    const done = applyEvents(live, [
      {
        ...live.items[0],
        session_id: "ses_1",
        seq: 6,
        ts: "",
        data: ev.modelCompleted("c1", "Hello there."),
      },
    ]);
    expect(step(done, "c1")).toMatchObject({ text: "Hello there.", streaming: false });
  });

  it("drops deltas for unknown calls, finished calls and the status kind", () => {
    const done = foldEvents(finishedRun());
    expect(
      applyDeltas(done, [
        delta("text", "c2", "late"),
        delta("text", "nope", "x"),
        delta("status", "c2", "done"),
      ]),
    ).toBe(done);
  });

  it("changes only the item a delta belongs to", () => {
    const before = streaming();
    const after = applyDeltas(before, [delta("text", "c1", "x")]);
    expect(after.items[0]).toBe(before.items[0]);
    expect(after.items[1]).not.toBe(before.items[1]);
  });

  it("after a reconnect, the merged in-flight delta replaces what was on screen instead of doubling it", () => {
    const live = applyDeltas(streaming(), [delta("text", "c1", "Hello wor")]);
    const reconnected = markLiveStale(live);
    expect(step(reconnected, "c1").text).toBe("Hello wor");
    const caughtUp = applyDeltas(reconnected, [
      delta("text", "c1", "Hello world"),
      delta("text", "c1", "!"),
    ]);
    expect(step(caughtUp, "c1").text).toBe("Hello world!");
    expect(caughtUp.stale.size).toBe(0);
  });

  it("marks nothing stale when nothing is streaming", () => {
    const done = foldEvents(finishedRun());
    expect(markLiveStale(done)).toBe(done);
  });
});

describe("a model call that waits for a slot", () => {
  const requested = log(
    ev.created(),
    ev.user("m1", "hi"),
    ev.runStarted("r1"),
    ev.delivered("m1"),
    ev.modelRequested("c1", "r1", 1),
  );
  const open = foldEvents(requested);
  /** The log goes on: `bodies` are the events after the request. */
  const after = (state: Transcript, ...bodies: Parameters<typeof log>) =>
    applyEvents(state, log(...requested.map((event) => event.data), ...bodies));

  it("waits behind the calls that were ahead, until it has started, and then writes", () => {
    const waiting = applyDeltas(open, [queued("c1", 2)]);
    expect(step(waiting, "c1")).toMatchObject({ queuedBehind: 2, streaming: true, text: "" });
    expect(slotWait(waiting)).toBe(2);
    expect(slotWait(open)).toBeNull();

    const started = applyDeltas(waiting, [delta("status", "c1", "started")]);
    expect(slotWait(started)).toBeNull();
    const writing = applyDeltas(started, [delta("text", "c1", "Hel"), delta("text", "c1", "lo")]);
    expect(step(writing, "c1")).toMatchObject({ text: "Hello", queuedBehind: null });
  });

  it("waits with none ahead when the server says so, or does not say how many", () => {
    expect(slotWait(applyDeltas(open, [queued("c1", 0)]))).toBe(0);
    expect(slotWait(applyDeltas(open, [queued("c1")]))).toBe(0);
  });

  it("is the same for a reader who joins late and gets the wait right after the log", () => {
    const joined = applyDeltas(foldEvents(requested), [queued("c1", 2)]);
    expect(joined).toEqual(applyDeltas(open, [queued("c1", 2)]));
    expect(slotWait(applyDeltas(joined, [delta("status", "c1", "started")]))).toBeNull();
  });

  it("has its slot once it writes, also when the word that it started was lost", () => {
    const waiting = applyDeltas(open, [queued("c1", 1)]);
    expect(slotWait(applyDeltas(waiting, [delta("reasoning", "c1", "Hm")]))).toBeNull();
    expect(slotWait(applyDeltas(waiting, [delta("text", "c1", "Hi")]))).toBeNull();
  });

  it("no longer waits after a reconnect unless the server says it again", () => {
    const waiting = applyDeltas(open, [queued("c1", 2)]);
    const reconnected = markLiveStale(waiting);
    expect(slotWait(reconnected)).toBeNull();
    expect(slotWait(applyDeltas(reconnected, [queued("c1", 2)]))).toBe(2);
    // It got its slot meanwhile: the text so far comes merged, and nothing is said of the wait.
    const caughtUp = applyDeltas(reconnected, [
      delta("text", "c1", "Hello"),
      delta("text", "c1", "!"),
    ]);
    expect(step(caughtUp, "c1")).toMatchObject({ text: "Hello!", queuedBehind: null });
    expect(slotWait(waiting)).toBe(2);
  });

  it("no longer waits when it has ended", () => {
    const waiting = applyDeltas(open, [queued("c1", 2)]);
    expect(slotWait(applyDeltas(waiting, [delta("status", "c1", "done")]))).toBeNull();
    for (const end of [ev.modelCompleted("c1", "Hello."), ev.modelFailed("c1", "interrupted")]) {
      expect(step(after(waiting, end), "c1").queuedBehind).toBeNull();
      expect(slotWait(after(waiting, end))).toBeNull();
    }
    expect(slotWait(after(waiting, ev.cancel()))).toBeNull();
  });

  it("waits too when the full queue turned it away, until the harness calls again or gives up", () => {
    const refused = [ev.modelFailed("c1", "queue_full")];
    expect(slotWait(after(open, ...refused))).toBe(0);
    expect(slotWait(after(open, ...refused, ev.modelRequested("c2", "r1", 1)))).toBeNull();
    expect(slotWait(after(open, ...refused, ev.runCompleted("r1", "failed")))).toBeNull();
  });

  it("changes nothing for a call that did not wait, as with a server that never says so", () => {
    expect(applyDeltas(open, [delta("status", "c1", "started")])).toBe(open);
    expect(applyDeltas(open, [delta("status", "c1", "done")])).toBe(open);
    expect(markLiveStale(open)).toBe(open);
  });
});

describe("a run whose model server is away", () => {
  const requested = [
    ev.created(),
    ev.user("m1", "hi"),
    ev.runStarted("r1"),
    ev.delivered("m1"),
    ev.modelRequested("c1", "r1", 1),
  ];
  const failed = [...requested, ev.modelFailed("c1", "connection")];
  const waits = (...bodies: Parameters<typeof log>) => serverWait(foldEvents(log(...bodies)));

  it("waits from the failed call until the harness calls again, gives up or is stopped", () => {
    expect(waits(...requested)).toBe(false);
    expect(waits(...failed)).toBe(true);
    expect(waits(...failed, ev.modelRequested("c2", "r1", 1))).toBe(false);
    expect(waits(...failed, ev.runCompleted("r1", "failed"))).toBe(false);
    expect(waits(...failed, ev.cancel())).toBe(false);
  });

  it("goes on waiting when a message comes in, and when the next call cannot be requested", () => {
    expect(waits(...failed, ev.user("m2", "still there?"))).toBe(true);
    expect(waits(...failed, ev.user("m2", "still there?"), ev.delivered("m2"))).toBe(true);
    expect(waits(...failed, ev.modelFailed("c2", "timeout"))).toBe(true);
  });

  it("does not wait for the server after a call that a message stopped, or the queue refused", () => {
    expect(waits(...requested, ev.modelFailed("c1", "interrupted"))).toBe(false);
    expect(waits(...requested, ev.modelFailed("c1", "queue_full"))).toBe(false);
  });

  it("learns nothing more from the stream, whose word is about a call the log does not have", () => {
    const waiting = foldEvents(log(...failed));
    expect(applyDeltas(waiting, [delta("status", "c2", "retrying")])).toBe(waiting);
  });
});

describe("queued messages", () => {
  it("keeps a message queued until its delivery event and then places it at that point in the log", () => {
    const events = log(
      ev.created(),
      ev.user("m1", "first"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.modelRequested("c1", "r1", 1),
      ev.user("m2", "and also this", "next_step"),
      ev.modelCompleted("c1", "ok"),
      ev.delivered("m2"),
    );
    const waiting = foldEvents(events.slice(0, 7));
    expect(waiting.queued.map((m) => m.messageId)).toEqual(["m2"]);
    expect(waiting.queued[0]).toMatchObject({ delivered: false, delivery: "next_step" });
    expect(kinds(waiting.items)).toEqual(["user", "step"]);

    const delivered = foldEvents(events);
    expect(delivered.queued).toEqual([]);
    expect(kinds(delivered.items)).toEqual(["user", "step", "user"]);
    expect(delivered.items[2]).toMatchObject({
      messageId: "m2",
      seq: 8,
      delivered: true,
      runNo: null,
    });
    expect(delivered.messageIds.has("m2")).toBe(true);
  });

  it("keeps where and when a message was sent after its delivery moved it", () => {
    const events = log(
      ev.created(),
      ev.user("m1", "first"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.user("m2", "and also this", "next_step"),
      ev.delivered("m2"),
    );
    const [first, second] = foldEvents(events).items;
    expect(first).toMatchObject({ sentSeq: 2, seq: 4, sentDuringRun: false });
    expect(first).toMatchObject({ ts: events[1]?.ts, deliveredTs: events[3]?.ts });
    expect(second).toMatchObject({ sentSeq: 5, seq: 6, sentDuringRun: true });
    expect(foldEvents(events.slice(0, 5)).queued[0]).toMatchObject({
      sentSeq: 5,
      sentDuringRun: true,
      deliveredTs: null,
    });
  });

  it("reports queued when a message waits and no run is open", () => {
    const state = foldEvents(log(ev.created(), ev.user("m1", "hi")));
    expect(statusOf(state)).toBe("queued");
  });
});

describe("approvals", () => {
  const asking = () =>
    log(
      ev.created(),
      ev.user("m1", "edit"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.modelRequested("c1", "r1", 1),
      ev.modelCompleted("c1", ""),
      ev.toolRequested(call("t1", "edit_file"), "ask"),
      ev.approvalRequested("t1"),
    );

  it("is pending after a replay, which is what a reload does", () => {
    const state = foldEvents(asking());
    expect(state.pendingApprovals).toEqual(["t1"]);
    expect(statusOf(state)).toBe("waiting");
    expect(tool(state, "t1")).toMatchObject({
      state: "awaiting_approval",
      approval: { status: "pending", summary: "edit_file src/a.py" },
    });
  });

  it("records an allow with its scope and lets the call run", () => {
    const events = [
      ...asking(),
      ...log(ev.approvalResolved("t1", "allow", "session"), ev.toolStarted("t1")).map((e, i) => ({
        ...e,
        seq: 9 + i,
      })),
    ];
    const state = foldEvents(events);
    expect(state.pendingApprovals).toEqual([]);
    expect(tool(state, "t1")).toMatchObject({
      state: "running",
      approval: { status: "allowed", scope: "session" },
    });
    expect(statusOf(state)).toBe("running");
  });

  it("records a deny and the failed completion that follows", () => {
    const events = [
      ...asking(),
      ...log(ev.approvalResolved("t1", "deny"), ev.toolCompleted("t1", false)).map((e, i) => ({
        ...e,
        seq: 9 + i,
      })),
    ];
    const state = foldEvents(events);
    expect(tool(state, "t1")).toMatchObject({
      state: "failed",
      approval: { status: "denied" },
      error: { kind: "denied" },
    });
  });
});

describe("runs that end early", () => {
  it("shows a cancelled run as the server logs it: the model call is closed, then the run", () => {
    const events = log(
      ev.created(),
      ev.user("m1", "go"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.modelRequested("c1", "r1", 1),
      ev.cancel(),
      ev.modelFailed("c1", "cancelled"),
      ev.runCompleted("r1", "cancelled"),
    );
    const stopping = applyDeltas(foldEvents(events.slice(0, 6)), [delta("text", "c1", "Part")]);
    expect(stopping.cancelRequested).toBe(true);
    const state = applyEvents(stopping, events.slice(6));
    expect(step(state, "c1")).toMatchObject({
      streaming: false,
      text: "Part",
      error: { kind: "cancelled" },
    });
    expect(state.items.at(-1)).toMatchObject({ kind: "run", status: "cancelled" });
    expect(state.cancelRequested).toBe(false);
    expect(statusOf(state)).toBe("idle");
  });

  it("keeps a failed model call visible with its error", () => {
    const state = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "go"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelFailed("c1", "timeout"),
      ),
    );
    expect(step(state, "c1")).toMatchObject({ streaming: false, error: { kind: "timeout" } });
  });
});

describe("a broken log", () => {
  it("warns about an event for a call the log never opened, and carries on", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const state = foldEvents(
      log(
        ev.created(),
        ev.toolCompleted("ghost", true),
        ev.delivered("nobody"),
        ev.user("m1", "hi"),
      ),
    );
    expect(warn).toHaveBeenCalledTimes(2);
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("event 2 refers to tool call ghost"));
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("event 3 refers to message nobody"));
    expect(state.lastSeq).toBe(4);
    expect(statusOf(state)).toBe("queued");
    warn.mockRestore();
  });
});

describe("snapshots", () => {
  it("lists snapshots in order and attaches each to its tool call", () => {
    const events = [
      ...finishedRun().slice(0, 9),
      ...log(ev.snapshot("snap_1", "t1")).map((e) => ({ ...e, seq: 10 })),
    ];
    const state = foldEvents(events);
    expect(state.snapshots).toEqual([{ seq: 10, id: "snap_1", reason: "" }]);
    expect(tool(state, "t1")).toMatchObject({ snapshotId: "snap_1", notRecorded: null });
  });

  it("keeps the last event of a tool call: its result, then the workspace record after it", () => {
    const events = [
      ...finishedRun().slice(0, 9),
      ...log(ev.snapshot("snap_1", "t1")).map((e) => ({ ...e, seq: 10 })),
    ];
    expect(tool(foldEvents(events.slice(0, 8)), "t1").endSeq).toBeNull();
    expect(tool(foldEvents(events.slice(0, 9)), "t1").endSeq).toBe(9);
    expect(tool(foldEvents(events), "t1").endSeq).toBe(10);
  });

  it("keeps a point where the workspace could not be recorded, with the reason", () => {
    const events = [
      ...finishedRun().slice(0, 9),
      ...log(ev.snapshot(null, "t1", "too_large")).map((e) => ({ ...e, seq: 10 })),
    ];
    const state = foldEvents(events);
    expect(state.snapshots).toEqual([{ seq: 10, id: null, reason: "too_large" }]);
    expect(tool(state, "t1")).toMatchObject({ snapshotId: null, notRecorded: "too_large" });
  });

  it("finds the newest snapshot at or before an event", () => {
    const snapshots = [
      { seq: 10, id: "a", reason: "" },
      { seq: 20, id: "b", reason: "" },
    ];
    expect(snapshotAt(snapshots, 9)).toBeNull();
    expect(snapshotAt(snapshots, 10)?.id).toBe("a");
    expect(snapshotAt(snapshots, 19)?.id).toBe("a");
    expect(snapshotAt(snapshots, 99)?.id).toBe("b");
  });

  it("does not pass an older snapshot off as the workspace at a point that was not recorded", () => {
    const snapshots = [
      { seq: 10, id: "a", reason: "" },
      { seq: 20, id: null, reason: "too_large" },
      { seq: 30, id: null, reason: "failed" },
      { seq: 40, id: "d", reason: "" },
    ];
    const at25 = snapshotAt(snapshots, 25);
    expect(at25).toEqual({ seq: 20, id: null, reason: "too_large" });
    expect(isRecorded(at25)).toBe(false);
    expect(isRecorded(snapshotAt(snapshots, 45))).toBe(true);
  });
});

describe("forks", () => {
  it("remembers where a forked session came from", () => {
    const state = foldEvents(log(ev.created("ses_parent", 42)));
    expect(state).toMatchObject({ parentId: "ses_parent", forkedAtSeq: 42 });
  });
});

describe("notes", () => {
  const note = (value: string) => ({ kind: "note", value });
  const forget = (id: string, noteId: string) =>
    ev.toolRequested(call(id, "forget", { id: noteId }));

  it("keeps the notes a session was shown, and puts no item in the transcript for them", () => {
    const shown = ev.memoryShown({ id: "note_1", text: "Tabs." });
    const state = foldEvents(log(ev.created(), shown));
    expect(state.shown).toEqual({ seq: 2, notes: [{ id: "note_1", text: "Tabs." }] });
    expect(state.items).toEqual([]);
  });

  it("knows what a forgotten note said from where the session saw it", () => {
    const state = foldEvents(
      log(
        ev.created(),
        ev.memoryShown({ id: "note_1", text: "Shown." }),
        ev.toolRequested(call("t1", "remember", { text: "Saved." })),
        ev.toolCompleted("t1", true, "Saved as note note_2.", [note("note_2")]),
        ev.toolRequested(call("t2", "recall", { query: "found" })),
        ev.toolCompleted("t2", true, "- note_3: Found.\n- note_4: Found too.", [
          note("note_3"),
          note("note_4"),
        ]),
        forget("t3", "note_1"),
        forget("t4", "note_2"),
        forget("t5", "note_4"),
        forget("t6", "note_9"),
      ),
    );
    const named = state.items.flatMap((item) =>
      item.kind === "tool" && item.name === "forget" ? [item.noteText] : [],
    );
    expect(named).toEqual(["Shown.", "Saved.", "Found too.", null]);
  });
});

describe("the tools of MCP servers", () => {
  const sources = (...events: EventData[]) =>
    foldEvents(log(...events)).items.flatMap((item) =>
      item.kind === "tool" ? [item.source] : [],
    );
  const asked = (name: string) => ev.toolRequested(call(name, name, {}));

  it("are told by the name of a server the session asked for, the longest that fits", () => {
    const offered = ev.offered(["docs_search", "my_docs_search!", "web_search", "forget!"]);
    expect(
      sources(
        ev.asking("docs", "my_docs", "my"),
        offered,
        asked("docs_search"),
        asked("my_docs_search"),
        // The record holds Singletree's own tools too. They are no server's.
        asked("web_search"),
        asked("forget"),
      ),
    ).toEqual([
      { server: "docs", tool: "search", mutating: false },
      { server: "my_docs", tool: "search", mutating: true },
      null,
      null,
    ]);
  });

  it("are none where the session asked for no server", () => {
    expect(sources(ev.created(), ev.offered(["docs_search"]), asked("docs_search"))).toEqual([
      null,
    ]);
  });

  it("leave a note when a server that was asked for had none, and not otherwise", () => {
    const state = foldEvents(
      log(
        ev.asking("docs"),
        ev.offered(["remember!"]),
        ev.offered([], { docs: "unreachable" }),
      ),
    );
    expect(state.items.map((item) => item.kind === "note" && item.note)).toEqual([
      { type: "unavailable", servers: { docs: "unreachable" } },
    ]);
  });
});
