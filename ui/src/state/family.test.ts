import { describe, expect, it } from "vitest";
import type { FamilyMember, SessionFamily, SessionRecord } from "../api/types";
import { attemptsIn, outcomeOf, ownOutcome, reread, treeRows, withFork, withList } from "./family";
import { ev, foldEvents, log } from "./fixtures.test-util";

/** A session that ran and was verified. `from` is the session it was forked from, and where. */
function member(
  id: string,
  from: [parent: string, seq: number] | null = null,
  more: Partial<FamilyMember> = {},
): FamilyMember {
  return {
    id,
    parent_id: from?.[0] ?? null,
    forked_at_seq: from?.[1] ?? null,
    title: "Fix the date parser",
    created_at: "2026-01-01T12:00:00Z",
    updated_at: "2026-01-01T12:05:00Z",
    status: "idle",
    head_seq: 60,
    first_message: `asked in ${id}`,
    last_run: { status: "completed", verified: true },
    ...more,
  };
}

const family = (...sessions: FamilyMember[]): SessionFamily => ({
  root_id: sessions[0]?.id ?? "",
  truncated: false,
  sessions,
});

const at = (minute: number) => ({ created_at: `2026-01-01T12:${minute}:00Z` });

/** The attempts of every message of session `id` that has some: by the event before it. */
const attempts = (of: SessionFamily, id: string) =>
  Object.fromEntries(
    [...attemptsIn(of, id)].map(([seq, { sessions, current }]) => [
      seq,
      sessions.map((session, index) => (index === current ? `[${session.id}]` : session.id)),
    ]),
  );

describe("the attempts at a message", () => {
  const three = family(
    member("root"),
    member("late", ["root", 18], at(30)),
    member("early", ["root", 18], at(20)),
    member("elsewhere", ["root", 40], at(40)),
  );

  it("are the session's own way on and every fork made right before the message, oldest first", () => {
    expect(attempts(three, "root")).toEqual({
      18: ["[root]", "early", "late"],
      40: ["[root]", "elsewhere"],
    });
  });

  it("are the same ones from a fork, which finds itself among them", () => {
    expect(attempts(three, "early")).toEqual({ 18: ["root", "[early]", "late"] });
    expect(attempts(three, "late")).toEqual({ 18: ["root", "early", "[late]"] });
  });

  it("count an attempt that was tried again from a fork with the others", () => {
    // The second fork was made from the first one, at the point where that one begins.
    const again = family(
      member("root"),
      member("second", ["root", 18], at(20)),
      member("third", ["second", 18], at(30)),
    );
    const all = ["root", "second", "third"];
    for (const [index, id] of all.entries()) {
      expect(attempts(again, id)).toEqual({ 18: all.with(index, `[${id}]`) });
    }
  });

  it("are told apart by where they were made: a later message of a fork has its own", () => {
    const later = family(
      member("root"),
      member("fork", ["root", 18], at(20)),
      member("of the fork", ["fork", 30], at(30)),
    );
    expect(attempts(later, "root")).toEqual({ 18: ["[root]", "fork"] });
    expect(attempts(later, "fork")).toEqual({
      18: ["root", "[fork]"],
      30: ["[fork]", "of the fork"],
    });
    // Its log goes through the fork, so the message it shares with it is at the fork's attempt.
    expect(attempts(later, "of the fork")).toEqual({
      18: ["root", "[fork]"],
      30: ["fork", "[of the fork]"],
    });
  });

  it("keep the attempts of a message that came with the parent's log", () => {
    const shared = family(
      member("root"),
      member("other", ["root", 1], at(20)),
      member("fork", ["root", 18], at(30)),
    );
    expect(attempts(shared, "fork")).toEqual({ 1: ["[root]", "other"], 18: ["root", "[fork]"] });
    expect(attempts(shared, "other")).toEqual({ 1: ["root", "[other]"] });
  });

  it("leave out a fork in which nothing was said, and a session that ended at the point", () => {
    const quiet = { first_message: null, last_run: null };
    expect(attempts(family(member("root"), member("fork", ["root", 18], quiet)), "root")).toEqual(
      {},
    );
    const ended = family(member("root", null, { head_seq: 18 }), member("fork", ["root", 18]));
    expect(attempts(ended, "fork")).toEqual({});
  });

  it("have the open session among them, whatever the server had read of it", () => {
    const quiet = { first_message: null, last_run: null };
    const asking = family(member("root"), member("fork", ["root", 18], quiet));
    expect(attempts(asking, "fork")).toEqual({ 18: ["root", "[fork]"] });
    const goingOn = family(member("root", null, { head_seq: 18 }), member("fork", ["root", 18]));
    expect(attempts(goingOn, "root")).toEqual({ 18: ["[root]", "fork"] });
  });

  it("take a fork whose parent was deleted for a first session", () => {
    const orphans = family(
      member("root"),
      member("orphan", ["gone", 18]),
      member("its fork", ["orphan", 30]),
    );
    expect(attempts(orphans, "orphan")).toEqual({ 30: ["[orphan]", "its fork"] });
    expect(attempts(orphans, "root")).toEqual({});
  });

  it("are none for a session that a cut family does not list, and before one is read", () => {
    const cut = { ...three, truncated: true };
    expect(attempts(cut, "past the end")).toEqual({});
    expect(attempts(cut, "root")).toEqual(attempts(three, "root"));
    expect(attemptsIn(null, "root").size).toBe(0);
  });
});

describe("the tree of a family", () => {
  const drawn = (of: SessionFamily) =>
    treeRows(of).map(({ session, depth, parent, passing }) => [session.id, depth, parent, passing]);

  it("has under each session its forks, by where they left it and then by age", () => {
    const tree = family(
      member("root"),
      member("at 40", ["root", 40], at(20)),
      member("at 18, late", ["root", 18], at(30)),
      member("at 18, early", ["root", 18], at(10)),
      member("of a fork", ["at 18, early", 30], at(50)),
    );
    expect(drawn(tree)).toEqual([
      ["root", 0, null, []],
      ["at 18, early", 1, 0, [0]],
      // The line to the forks below goes on past it.
      ["of a fork", 2, 1, [0]],
      ["at 18, late", 1, 0, [0]],
      ["at 40", 1, 0, []],
    ]);
    expect(treeRows(tree).map((row) => row.forks)).toEqual([true, true, false, false, false]);
  });

  it("has an attempt that was tried again beside the first one and not under it", () => {
    const again = family(
      member("root"),
      member("second", ["root", 18], at(20)),
      member("third", ["second", 18], at(30)),
    );
    expect(drawn(again)).toEqual([
      ["root", 0, null, []],
      ["second", 1, 0, [0]],
      ["third", 1, 0, []],
    ]);
  });

  it("starts again at a fork whose parent was deleted", () => {
    const orphans = family(
      member("root"),
      member("orphan", ["gone", 18]),
      member("its fork", ["orphan", 30]),
    );
    expect(drawn(orphans)).toEqual([
      ["root", 0, null, []],
      ["orphan", 0, null, []],
      ["its fork", 1, 1, []],
    ]);
  });
});

describe("how a session stands", () => {
  const ended = (status: "completed" | "failed" | "cancelled" | "stalled" | "budget_exhausted") =>
    outcomeOf(member("a", null, { last_run: { status, verified: null } }));

  it("is how its last run ended", () => {
    const completed = (verified: boolean | null) =>
      outcomeOf(member("a", null, { last_run: { status: "completed", verified } }));
    expect([true, false, null].map(completed)).toEqual(["verified", "check_failed", "completed"]);
    expect(ended("failed")).toBe("failed");
    expect(ended("stalled")).toBe("stalled");
    expect(ended("cancelled")).toBe("cancelled");
    expect(ended("budget_exhausted")).toBe("budget_exhausted");
  });

  it("is what it is doing while it does something", () => {
    for (const status of ["queued", "running", "waiting"] as const) {
      expect(outcomeOf(member("a", null, { status }))).toBe(status);
    }
  });

  it("is no run in a fork nothing was said in, though closing the run it was cut from is one", () => {
    expect(outcomeOf(member("a", null, { last_run: null }))).toBe("none");
    const cut = { first_message: null, last_run: { status: "cancelled", verified: null } } as const;
    expect(outcomeOf(member("a", ["root", 18], cut))).toBe("none");
  });

  it("is read from the log for the open session, from its fork point on", () => {
    const run = [
      ev.user("m1", "go"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.runCompleted("r1"),
    ];
    expect(ownOutcome(foldEvents(log(ev.created(), ...run)))).toBe("completed");
    expect(ownOutcome(foldEvents(log(ev.created(), ...run.slice(0, -1))))).toBe("running");
    // The same run came with the parent's log.
    const fork = [ev.created("root", 5), ...run];
    expect(ownOutcome(foldEvents(log(...fork)))).toBe("none");
    const said = [...fork, ev.user("m2", "again"), ev.runStarted("r2"), ev.delivered("m2")];
    expect(ownOutcome(foldEvents(log(...said, ev.runCompleted("r2", "failed"))))).toBe("failed");
  });
});

describe("a family that changes while it is shown", () => {
  const record = (id: string, more: Partial<SessionRecord> = {}): SessionRecord => {
    const created = ev.created();
    if (created.type !== "session.created") throw new Error("the fixture changed");
    const { first_message: _first, last_run: _last, ...kept } = member(id);
    return { ...kept, tenant_id: "tenant_1", config: created.config, ...more };
  };
  const known = family(member("root"), member("fork", ["root", 18], { status: "running" }));

  it("has a fork as soon as it is made, and keeps its message until the server has it too", () => {
    const fork = record("new", { parent_id: "root", forked_at_seq: 18, head_seq: 18 });
    const grown = withFork(known, fork, "Once more.");
    expect(grown.sessions.at(-1)).toEqual(
      member("new", ["root", 18], { first_message: "Once more.", last_run: null, head_seq: 18 }),
    );
    const early = member("new", ["root", 18], { first_message: null, last_run: null });
    const read = reread(grown, family(member("root"), early));
    expect(read.sessions.at(-1)?.first_message).toBe("Once more.");
    // The run that was closed when the fork was cut is not how that message ended.
    const closed = { status: "cancelled", verified: null } as const;
    const cut = reread(grown, family(member("root"), { ...early, last_run: closed }));
    expect(cut.sessions.map(outcomeOf)).toEqual(["verified", "none"]);
    expect(reread(null, known)).toEqual(known);
  });

  it("follows what the session list says the sessions are doing", () => {
    const { family: now, outdated } = withList(known, [record("root", { status: "queued" })], null);
    expect(now.sessions.map((session) => session.status)).toEqual(["queued", "running"]);
    expect(outdated).toBe(false);
    // Nothing new is no change.
    expect(withList(known, [record("root")], null).family).toBe(known);
  });

  it("is read again when a run has ended elsewhere, or a fork was made there", () => {
    expect(withList(known, [record("fork")], "root").outdated).toBe(true);
    expect(withList(known, [record("fork")], "fork").outdated).toBe(false);
    const elsewhere = record("new", { parent_id: "fork", forked_at_seq: 30 });
    expect(withList(known, [elsewhere], null).outdated).toBe(true);
    expect(withList({ ...known, truncated: true }, [elsewhere], null).outdated).toBe(false);
    expect(withList(known, [record("a stranger", { parent_id: "x" })], null).outdated).toBe(false);
  });
});
