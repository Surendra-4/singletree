import { describe, expect, it } from "vitest";
import type { EventData, SessionRecord } from "../api/types";
import type { OpenSession } from "./app";
import {
  COMMAND_WORDS,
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

const ids = (open: OpenSession, at: number | null = null, filesOpen = false) =>
  sessionCommands(open, at, filesOpen).map((command) => command.id);

describe("what the command bar offers for the open session", () => {
  it("is to try again, rewind and fork once a run is over", () => {
    const open = opened(...run(1), ...run(2));
    expect(sessionCommands(open, null, false)).toEqual([
      { id: "retry", seq: 5, text: "ask 2", checks: [] },
      { id: "rewind", seq: 5 },
      { id: "fork", seq: 9 },
      { id: "show_files" },
      { id: "rename" },
      { id: "delete" },
    ]);
  });

  it("is to stop a run that is open, and nothing that needs it to be over", () => {
    const running = [...run(1), ...ask(2), ev.delivered("m2")];
    expect(ids(opened(...running))).toEqual(["stop", "rewind", "show_files", "rename", "delete"]);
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
    // At the start of the last run already.
    expect(ids(open, 5)).toEqual(["now", "retry", "fork", "show_files", "rename", "delete"]);
    expect(sessionCommands(open, 1, false)).toContainEqual({ id: "fork", seq: 1 });
    expect(ids(open, 1)).toContain("rewind");
  });

  it("has only what is there: no last message, no record, files that are open", () => {
    expect(ids(opened())).toEqual(["show_files", "rename", "delete"]);
    expect(ids({ ...opened(), record: null }, null, true)).toEqual(["hide_files"]);
  });
});

describe("finding a command", () => {
  const find = (query: string) =>
    matchingCommands(
      [...sessionCommands(opened(...run(1)), null, false), ...generalCommands(true)],
      query,
    ).map((command) => COMMAND_WORDS[command.id]);

  it("goes by the beginnings of its words, in any order and case", () => {
    expect(find("th")).toEqual([
      "Try the last message again",
      "Rewind to the start of the last run",
      "Show the files",
      "Rename this session",
      "Delete this session",
      "Use the light theme",
    ]);
    expect(find("AGAIN try")).toEqual(["Try the last message again"]);
    expect(find("heme")).toEqual([]);
    expect(find("  ")).toHaveLength(10);
  });

  it("offers the theme that is not on", () => {
    expect(generalCommands(false)).toContainEqual({ id: "dark" });
    expect(generalCommands(true)).toContainEqual({ id: "light" });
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
  const find = (query: string, recent = false, among = sessions, visited: string[] = []) =>
    matchingSessions(groupSessions(among), visited, query, recent).map(({ session }) => session.id);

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
    expect(find("date", false, family)).toEqual(["retry"]);
    expect(find("date", false, family, ["b", "a"])).toEqual(["a"]);
    expect(find("the", false, family)).toEqual(["retry", "b", "c"]);
    // A title that only one of them has finds that one.
    expect(find("valueerror", false, family, ["a"])).toEqual(["renamed"]);
    expect(find("", true, family)).toEqual(["retry", "b", "c", "old 4", "old 3"]);
  });

  it("starts from the latest ones where they are asked for, and from none elsewhere", () => {
    expect(find("", true)).toEqual(["b", "c", "a", "old 4", "old 3"]);
    expect(find("  ")).toEqual([]);
  });
});
