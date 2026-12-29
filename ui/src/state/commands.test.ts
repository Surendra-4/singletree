import { describe, expect, it } from "vitest";
import type { EventData, SessionRecord } from "../api/types";
import type { OpenSession } from "./app";
import {
  type Command,
  commandWords,
  deleteWords,
  generalCommands,
  matchingCommands,
  matchingSessions,
  sessionCommands,
} from "./commands";
import { call, ev, foldEvents, log } from "./fixtures.test-util";
import { groupSessions } from "./groups";

const created = ev.created();
if (created.type !== "session.created") throw new Error("the fixture changed");

const record = (id: string, title: string, minute = 0): SessionRecord => ({
  id,
  tenant_id: "tenant_1",
  title,
  status: "idle",
  config: created.config,
  head_seq: 7,
  created_at: "2026-01-01T12:00:00Z",
  updated_at: `2026-01-01T12:${String(minute).padStart(2, "0")}:00Z`,
  parent_id: null,
  forked_at_seq: null,
});

const opened = (...events: EventData[]): OpenSession => ({
  id: "ses_1",
  record: record("ses_1", "Fix the date parser"),
  transcript: foldEvents(log(created, ...events)),
  stream: { phase: "open", attempt: 0, reason: null },
  outbox: [],
  checks: [],
  historyEnd: 1,
  landing: null,
});

const ask = (n: number) => [ev.user(`m${n}`, `ask ${n}`), ev.runStarted(`r${n}`)];
/** Events 2 to 5, and 6 to 9 for the second run. */
const run = (n: number) => [...ask(n), ev.delivered(`m${n}`), ev.runCompleted(`r${n}`)];

const commandsFor = (open: OpenSession, at: number | null = null, filesOpen = false): Command[] =>
  sessionCommands(open, at, filesOpen, 1);
const ids = (open: OpenSession, at: number | null = null, filesOpen = false) =>
  commandsFor(open, at, filesOpen).map((command) => command.id);

describe("what the command bar offers for the open session", () => {
  it("starts with what only changes the view, and has the rest once a run is over", () => {
    const open = opened(...run(1), ...run(2));
    expect(commandsFor(open)).toEqual([
      { id: "rewind", seq: 5 },
      { id: "show_files" },
      { id: "retry", seq: 5, text: "ask 2", checks: [] },
      { id: "fork", seq: 9 },
      { id: "rename" },
      { id: "delete", sessions: 1 },
    ]);
  });

  it("is to stop a run that is open, and nothing that needs it to be over", () => {
    const running = [...run(1), ...ask(2), ev.delivered("m2")];
    expect(ids(opened(...running))).toEqual(["rewind", "show_files", "stop", "rename", "delete"]);
    const waiting = [
      ...running,
      ev.toolRequested(call("t1", "edit_file"), "ask"),
      ev.approvalRequested("t1"),
    ];
    expect(ids(opened(...waiting))).toContain("stop");
    expect(ids(opened(...running, ev.cancel()))).not.toContain("stop");
  });

  it("goes by the point in a view that is rewound", () => {
    const open = opened(...run(1), ...run(2));
    // Before the last message already.
    expect(ids(open, 5)).toEqual(["now", "show_files", "retry", "fork_here", "rename", "delete"]);
    expect(commandsFor(open, 1)).toContainEqual({ id: "fork_here", seq: 1 });
    expect(ids(open, 1)).toContain("rewind");
  });

  it("does not go to an earlier message when there is no point before the last one", () => {
    // The second message was sent into the run, and the last one has not reached the server.
    const into = opened(
      ...ask(1),
      ev.delivered("m1"),
      ev.user("m2", "ask 2", "next_step"),
      ev.delivered("m2"),
      ev.runCompleted("r1"),
    );
    expect(ids(into)).toEqual(["show_files", "fork", "rename", "delete"]);
    const failed = {
      messageId: "m2",
      text: "ask 2",
      delivery: "after_turn",
      failed: "No.",
    } as const;
    const unsent = { ...opened(...run(1)), outbox: [failed] };
    expect(ids(unsent)).toEqual(["show_files", "fork", "rename", "delete"]);
  });

  it("has only what is there: no last message, no record, files that are open", () => {
    expect(ids(opened())).toEqual(["show_files", "rename", "delete"]);
    expect(ids({ ...opened(), record: null }, null, true)).toEqual(["hide_files"]);
  });
});

describe("finding a command", () => {
  const find = (query: string) =>
    matchingCommands(
      [...commandsFor(opened(...run(1))), ...generalCommands(true, true)],
      query,
    ).map(commandWords);

  it("goes by the beginnings of its words, in any order and case", () => {
    expect(find("th")).toEqual([
      "Rewind to before the last message",
      "Show the files",
      "Try the last message again",
      "Fork this session",
      "Rename this session",
      "Delete this session",
      "Use the light theme",
    ]);
    expect(find("AGAIN try")).toEqual(["Try the last message again"]);
    expect(find("heme")).toEqual([]);
    expect(find("  ")).toHaveLength(11);
  });

  it("says that deleting takes all that is related to the session", () => {
    expect([1, 2, 5, null].map(deleteWords)).toEqual([
      "Delete this session",
      "Delete both sessions",
      "Delete all 5 sessions",
      "Delete all its sessions",
    ]);
  });

  it("offers the theme that is not on", () => {
    expect(generalCommands(false, false)).toContainEqual({ id: "dark" });
    expect(generalCommands(true, false)).toContainEqual({ id: "light" });
  });

  it("offers the notes only where there are some to see or to add", () => {
    expect(generalCommands(false, true)).toContainEqual({ id: "memory" });
    expect(generalCommands(false, false)).not.toContainEqual({ id: "memory" });
  });
});

describe("finding a session", () => {
  const forkOf = (parent: string, session: SessionRecord) => ({ ...session, parent_id: parent });
  const sessions = [
    record("a", "Fix the date parser", 10),
    record("b", "Draft the release notes", 30),
    record("c", "Find the slow query", 20),
    ...[1, 2, 3, 4].map((n) => record(`old ${n}`, `Older session ${n}`, n)),
  ];
  const find = (query: string, among = sessions, visited: string[] = [], openId?: string) =>
    matchingSessions(groupSessions(among), visited, query, openId ?? null).map(
      ({ session }) => session.id,
    );

  it("goes by what the title contains, the most recent session first", () => {
    expect(find("the")).toEqual(["b", "c", "a"]);
    expect(find(" DATE ")).toEqual(["a"]);
    expect(find("zebra")).toEqual([]);
  });

  it("has a session and its forks as one result, which opens the one that was open last", () => {
    const family = [
      forkOf("a", record("retry", "Fix the date parser", 50)),
      forkOf("a", record("renamed", "Raise ValueError", 40)),
      ...sessions,
    ];
    expect(find("date", family)).toEqual(["retry"]);
    expect(find("date", family, ["b", "a"])).toEqual(["a"]);
    expect(find("the", family)).toEqual(["retry", "b", "c"]);
    // A title that only one of them has finds that one.
    expect(find("valueerror", family, ["a"])).toEqual(["renamed"]);
    // The open one is not one to go to, and can be found by its title all the same.
    expect(find("", family, ["a"], "a")).toEqual(["b", "c", "old 4", "old 3", "old 2"]);
    expect(find("date", family, ["a"], "a")).toEqual(["a"]);
  });

  it("starts from the latest ones", () => {
    expect(find("  ")).toEqual(["b", "c", "a", "old 4", "old 3"]);
  });
});
