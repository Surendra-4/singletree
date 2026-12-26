import { describe, expect, it } from "vitest";
import type { SessionRecord } from "../api/types";
import { ev } from "./fixtures.test-util";
import { faceOf, groupSessions, groupStatus } from "./groups";

const created = ev.created();
if (created.type !== "session.created") throw new Error("the fixture changed");
const { config } = created;

/** A session that was updated at `minute`, forked from `parent` if there is one. */
const session = (id: string, minute: number, parent: string | null = null): SessionRecord => ({
  id,
  tenant_id: "tenant_1",
  title: "Fix the date parser",
  status: "idle",
  config,
  head_seq: 7,
  created_at: "2026-01-01T12:00:00Z",
  updated_at: `2026-01-01T12:${minute}:00Z`,
  parent_id: parent,
  forked_at_seq: parent === null ? null : 7,
});

const grouped = (sessions: SessionRecord[]) =>
  groupSessions(sessions).map((group) => [group.id, ...group.sessions.map(({ id }) => id)]);

describe("the rows of the session list", () => {
  it("have a session and all forks that go back to it in one, where the newest of them stands", () => {
    const list = [
      session("fork of a fork", 50, "fork"),
      session("other", 40),
      session("fork", 30, "root"),
      session("root", 20),
      session("last", 10),
    ];
    expect(grouped(list)).toEqual([
      ["root", "fork of a fork", "fork", "root"],
      ["other", "other"],
      ["last", "last"],
    ]);
  });

  it("keep two families apart, also when their sessions are listed in turns", () => {
    const list = [
      session("a2", 50, "a"),
      session("b2", 40, "b"),
      session("a", 30),
      session("b", 20),
    ];
    expect(grouped(list)).toEqual([
      ["a", "a2", "a"],
      ["b", "b2", "b"],
    ]);
  });

  it("join when a later page brings the parent, and no other row moves", () => {
    const first = [
      session("one", 50, "root"),
      session("other", 40),
      session("two", 30, "root"),
      session("last", 20),
    ];
    expect(grouped(first)).toEqual([
      ["one", "one"],
      ["other", "other"],
      ["two", "two"],
      ["last", "last"],
    ]);
    expect(grouped([...first, session("root", 10)])).toEqual([
      ["root", "one", "two", "root"],
      ["other", "other"],
      ["last", "last"],
    ]);
  });

  it("start a family of its own at a fork whose parent was deleted", () => {
    const list = [
      session("its fork", 50, "orphan"),
      session("orphan", 40, "gone"),
      session("also", 30, "gone"),
    ];
    expect(grouped(list)).toEqual([
      ["orphan", "its fork", "orphan"],
      ["also", "also"],
    ]);
  });

  it("are dated by the session that was updated last, whichever that is", () => {
    const [group] = groupSessions([session("fork", 20, "root"), session("root", 50)]);
    expect(group?.latest.id).toBe("root");
  });
});

describe("the session that a row names and opens", () => {
  const [group] = groupSessions([
    session("late", 30, "root"),
    session("early", 50, "root"),
    session("root", 40),
  ]);
  if (!group) throw new Error("the sessions are one group");

  it("is the one that was open last, whatever else has been open since", () => {
    expect(faceOf(group, ["elsewhere", "root", "late"]).id).toBe("root");
    expect(faceOf(group, ["late", "root"]).id).toBe("late");
  });

  it("is the one that was updated last when none of them has been open", () => {
    expect(faceOf(group, []).id).toBe("early");
    expect(faceOf(group, ["elsewhere"]).id).toBe("early");
  });
});

describe("what a row is doing", () => {
  it("is waiting if any of its sessions waits for the user, and then running, and then queued", () => {
    expect(groupStatus(["idle", "running", "waiting", "queued"])).toBe("waiting");
    expect(groupStatus(["queued", "running", "idle"])).toBe("running");
    expect(groupStatus(["idle", "queued"])).toBe("queued");
    expect(groupStatus(["idle", "idle"])).toBe("idle");
    expect(groupStatus([])).toBe("idle");
  });
});
