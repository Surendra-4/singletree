import { describe, expect, it } from "vitest";
import type { EventData } from "../api/types";
import { call, ev, log } from "./fixtures.test-util";
import { beforeMessage, changesAt, changesIn, endOfCall, filesAt, recordedAt } from "./points";
import { foldEvents } from "./transcript";

/** A run that edits a file (recorded as `first`) and then writes one (recorded as `second`). */
const run = (
  n: number,
  first: EventData = ev.snapshot(`snap_${n}a`, `t${n}a`),
  second: EventData = ev.snapshot(`snap_${n}b`, `t${n}b`),
): EventData[] => [
  ev.user(`m${n}`, "do it"),
  ev.runStarted(`r${n}`),
  ev.delivered(`m${n}`),
  ev.modelRequested(`c${n}`, `r${n}`, 1),
  ev.modelCompleted(`c${n}`, ""),
  ev.toolRequested(call(`t${n}a`, "edit_file")),
  ev.toolStarted(`t${n}a`),
  ev.toolCompleted(`t${n}a`, true),
  first,
  ev.toolRequested(call(`t${n}b`, "write_file")),
  ev.toolStarted(`t${n}b`),
  ev.toolCompleted(`t${n}b`, true),
  second,
  ev.runCompleted(`r${n}`),
];

// seq 1 is session.created, so run 1 is events 2 to 15 and run 2 is events 16 to 29:
// in run 1 the edit's result is event 9 and its record event 10, the write's are 13 and 14.
const twoRuns = log(ev.created(), ...run(1), ...run(2));
const session = foldEvents(twoRuns);

describe("what the log recorded at a point", () => {
  it("is the newest record at or before the event", () => {
    expect(recordedAt(session, 10)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_1a" },
    });
    expect(recordedAt(session, 12)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_1a" },
    });
    expect(recordedAt(session, 15)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_1b" },
    });
  });

  it("takes the record that follows a call's result as the files after that call", () => {
    expect(recordedAt(session, 9)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_1a" },
    });
    expect(recordedAt(session, 13)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_1b" },
    });
  });

  it("is the newest record of all for the end of the log", () => {
    expect(recordedAt(session, null)).toMatchObject({
      state: "recorded",
      snapshot: { id: "snap_2b", seq: 28 },
    });
  });

  it("tells nothing recorded yet from too large and from failed", () => {
    const events = log(
      ev.created(),
      ...run(1, ev.snapshot(null, "t1a", "too_large"), ev.snapshot(null, "t1b", "failed")),
    );
    const transcript = foldEvents(events);
    expect(recordedAt(transcript, 6)).toEqual({ state: "nothing_yet" });
    expect(recordedAt(transcript, 10)).toEqual({ state: "too_large", seq: 10 });
    expect(recordedAt(transcript, null)).toEqual({ state: "failed", seq: 14 });
    expect(recordedAt(foldEvents(log(ev.created())), null)).toEqual({ state: "nothing_yet" });
  });

  it("does not let an older record stand in for a point that was not recorded", () => {
    const events = log(ev.created(), ...run(1, undefined, ev.snapshot(null, "t1b", "too_large")));
    expect(recordedAt(foldEvents(events), 15)).toEqual({ state: "too_large", seq: 14 });
  });
});

describe("where the files of a point are read from", () => {
  it("reads a past point from its snapshot, and says so when there is none", () => {
    expect(filesAt(session, 10)).toEqual({
      state: "readable",
      source: { from: "snapshot", id: "snap_1a" },
    });
    expect(filesAt(session, 6)).toEqual({ state: "nothing_yet" });
  });

  it("reads the end of the log from the workspace, even where it was not recorded", () => {
    const events = log(ev.created(), ...run(1, undefined, ev.snapshot(null, "t1b", "failed")));
    expect(filesAt(foldEvents(events), null)).toMatchObject({
      state: "readable",
      source: { from: "live" },
    });
  });

  it("asks for the workspace again only when it was recorded or a run ended", () => {
    const revisions = twoRuns.map((_event, at) => {
      const files = filesAt(foldEvents(twoRuns.slice(0, at + 1)), null);
      return files.state === "readable" && files.source.from === "live"
        ? files.source.revision
        : "";
    });
    const moved = revisions.flatMap((revision, at) =>
      revision === revisions[at - 1] ? [] : at + 1,
    );
    // The first event, then each record of the workspace and each end of a run.
    expect(moved).toEqual([1, 10, 14, 15, 24, 28, 29]);
  });
});

describe("what a session has changed by a point", () => {
  it("compares with the empty workspace a session begins with", () => {
    expect(changesAt(session, 10)).toEqual({ state: "range", from: null, to: "snap_1a" });
    expect(changesAt(session, null)).toEqual({ state: "range", from: null, to: "snap_2b" });
    expect(changesAt(session, 6)).toEqual({ state: "nothing_yet" });
  });

  it("compares a fork with the files it started from", () => {
    // Forked after run 1: events 2 to 15 are the parent's, run 2 is the fork's own.
    const fork = foldEvents(log(ev.created("ses_0", 15), ...run(1), ...run(2)));
    expect(changesAt(fork, null)).toEqual({ state: "range", from: "snap_1b", to: "snap_2b" });
    expect(changesAt(fork, 20)).toEqual({ state: "unchanged" });
  });

  it("starts a fork that was made before any change from the empty workspace", () => {
    const fork = foldEvents(log(ev.created("ses_0", 1), ...run(1)));
    expect(changesAt(fork, null)).toEqual({ state: "range", from: null, to: "snap_1b" });
  });

  it("has no answer where the point was not recorded", () => {
    const events = log(ev.created(), ...run(1, undefined, ev.snapshot(null, "t1b", "too_large")));
    expect(changesAt(foldEvents(events), null)).toEqual({ state: "too_large", seq: 14 });
  });
});

describe("what one answer changed", () => {
  it("compares the record before its first event with the one at its last", () => {
    expect(changesIn(session, 2, 15)).toEqual({ state: "range", from: null, to: "snap_1b" });
    expect(changesIn(session, 16, 29)).toEqual({ state: "range", from: "snap_1b", to: "snap_2b" });
  });

  it("follows an answer that is still being written", () => {
    expect(changesIn(session, 16, 20)).toEqual({ state: "unchanged" });
    expect(changesIn(session, 16, 23)).toEqual({ state: "range", from: "snap_1b", to: "snap_2a" });
    expect(changesIn(session, 2, 6)).toEqual({ state: "nothing_yet" });
  });

  it("has no answer when either end was not recorded", () => {
    const events = log(
      ev.created(),
      ...run(1, undefined, ev.snapshot(null, "t1b", "failed")),
      ...run(2),
    );
    const transcript = foldEvents(events);
    expect(changesIn(transcript, 2, 15)).toEqual({ state: "failed", seq: 14 });
    expect(changesIn(transcript, 16, 29)).toEqual({ state: "failed", seq: 14 });
  });
});

describe("where a step and a message end", () => {
  it("finds the result of a call, and nothing while the call is running", () => {
    expect(endOfCall(twoRuns, "t1a")).toBe(9);
    expect(endOfCall(twoRuns, "t2b")).toBe(27);
    expect(endOfCall(twoRuns.slice(0, 8), "t1a")).toBeNull();
  });

  it("finds the event before a message was sent, not before it was delivered", () => {
    expect(beforeMessage(twoRuns, "m1")).toBe(1);
    expect(beforeMessage(twoRuns, "m2")).toBe(15);
    expect(beforeMessage(twoRuns, "m9")).toBeNull();
  });
});
