import { describe, expect, it } from "vitest";
import type { EventData, FamilyMember, SessionFamily, SessionRecord } from "../api/types";
import {
  attemptsIn,
  ownPart,
  reread,
  shownOutcome,
  treeRows,
  withFork,
  withList,
  withOwn,
} from "./family";
import { ev, foldEvents, log } from "./fixtures.test-util";
import type { Transcript } from "./transcript";

const VERIFIED = { status: "completed", verified: true } as const;
const CHECK_FAILED = { status: "completed", verified: false } as const;
const STOPPED = { status: "cancelled", verified: null } as const;

/**
 * A session in which one message was answered and verified. `from` is the session it was forked
 * from, and where: the message comes right after that.
 */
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
    first_message_seq: (from?.[1] ?? 1) + 1,
    first_run: VERIFIED,
    left_run: from && VERIFIED,
    ...more,
  };
}

/** Nothing was said in it. */
const SILENT = { first_message: null, first_message_seq: null, first_run: null } as const;

const family = (...sessions: FamilyMember[]): SessionFamily => ({
  root_id: sessions[0]?.id ?? "",
  truncated: false,
  sessions,
});

const at = (minute: number) => ({ created_at: `2026-01-01T12:${minute}:00Z` });

/** The attempts of every message of session `id` that has some: by the event before it. */
const attempts = (of: SessionFamily, id: string) =>
  Object.fromEntries(
    [...attemptsIn(of, id)].map(([seq, { attempts: all, current }]) => [
      seq,
      all.map(({ session }, index) => (index === current ? `[${session.id}]` : session.id)),
    ]),
  );
const outcomes = (of: SessionFamily, id: string, seq: number) =>
  attemptsIn(of, id)
    .get(seq)
    ?.attempts.map(({ outcome }) => outcome);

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
    const silent = family(member("root"), member("fork", ["root", 18], SILENT));
    expect(attempts(silent, "root")).toEqual({});
    const ended = family(member("root", null, { head_seq: 18 }), member("fork", ["root", 18]));
    expect(attempts(ended, "fork")).toEqual({});
  });

  it("leave out a fork from the middle of a run, whose message has a point of its own", () => {
    // The run it was cut from is closed in it first, by events 19 and 20.
    const cut = member("cut", ["root", 18], { first_message_seq: 21 });
    expect(attempts(family(member("root"), cut), "root")).toEqual({});
    const again = member("again", ["cut", 20], at(30));
    expect(attempts(family(member("root"), cut, again), "again")).toEqual({
      20: ["cut", "[again]"],
    });
  });

  it("are none for a session that a cut family does not list, and before one is read", () => {
    const cut = { ...three, truncated: true };
    expect(attempts(cut, "past the end")).toEqual({});
    expect(attempts(cut, "root")).toEqual(attempts(three, "root"));
    expect(attemptsIn(null, "root").size).toBe(0);
  });
});

describe("how an attempt ended", () => {
  it("is how its own message was answered, whatever has come after", () => {
    const answered = family(
      // The first session has gone on, and is at work on something else by now.
      member("root", null, { status: "running" }),
      member("stopped", ["root", 18], { ...at(20), first_run: STOPPED, left_run: CHECK_FAILED }),
      member("busy", ["root", 18], { ...at(30), status: "waiting" }),
    );
    expect(outcomes(answered, "stopped", 18)).toEqual(["check_failed", "cancelled", "verified"]);
  });

  it("is what the session is doing until its message is answered, or nothing yet", () => {
    const open = { first_run: null };
    const working = family(
      member("root", null, { status: "running" }),
      member("queued", ["root", 18], { ...at(20), ...open, left_run: null, status: "queued" }),
      member("idle", ["root", 18], { ...at(30), ...open, left_run: null }),
    );
    expect(outcomes(working, "root", 18)).toEqual(["running", "queued", "none"]);
  });

  it("has no verdict where no fork tells how the session it was made of went on", () => {
    // An early message of the parent, tried again from a fork that shares it.
    const told = family(
      member("root"),
      member("fork", ["root", 40], at(20)),
      member("again", ["fork", 18], at(30)),
    );
    expect(attempts(told, "root")).toMatchObject({ 18: ["[root]", "again"] });
    expect(outcomes(told, "again", 18)).toEqual(["ended", "verified"]);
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

  it("numbers the attempts as the switcher does, and nothing else", () => {
    const numbers = (of: SessionFamily) =>
      Object.fromEntries(treeRows(of).map(({ session, attempt }) => [session.id, attempt]));
    expect(
      numbers(
        family(
          member("root"),
          member("second", ["root", 18], at(20)),
          member("third", ["root", 18], at(30)),
          member("alone", ["third", 60], at(40)),
          member("silent", ["root", 18], { ...at(50), ...SILENT }),
          member("cut", ["root", 18], { ...at(55), first_message_seq: 21 }),
        ),
      ),
    ).toEqual({ root: null, second: 2, third: 3, alone: null, silent: null, cut: null });
    // The first session's row is an attempt too when it is its first message that was tried again.
    expect(numbers(family(member("root"), member("second", ["root", 1])))).toEqual({
      root: 1,
      second: 2,
    });
  });

  it("says what a session is doing, and at rest how the message that names it was answered", () => {
    const rows = treeRows(
      family(
        member("root", null, { status: "waiting" }),
        member("failed", ["root", 18], { ...at(20), first_run: CHECK_FAILED }),
        member("silent", ["root", 18], { ...at(30), ...SILENT }),
      ),
    );
    expect(rows.map(({ outcome }) => outcome)).toEqual(["waiting", "check_failed", "none"]);
  });
});

describe("the open session's own log", () => {
  const run = (n: number, status?: "failed" | "cancelled"): EventData[] => [
    ev.user(`m${n}`, `ask ${n}`),
    ev.runStarted(`r${n}`),
    ev.delivered(`m${n}`),
    ev.runCompleted(`r${n}`, status),
  ];
  const fold = (...events: EventData[]) => foldEvents(log(...events));
  const own = (transcript: Transcript, texts: string[] = []) =>
    ownPart({
      id: "open",
      transcript,
      outbox: texts.map((text) => ({
        messageId: "m",
        text,
        delivery: "after_turn",
        failed: null,
      })),
    });

  it("tells how each message was answered, and not how the last one was", () => {
    // Event 1 creates it. The messages are events 2, 6 and 10.
    const asked = fold(ev.created(), ...run(1), ...run(2, "failed"), ev.user("m3", "ask 3"));
    expect(shownOutcome(asked, 1, true)).toBe("completed");
    expect(shownOutcome(asked, 5, true)).toBe("failed");
    expect(shownOutcome(asked, 9, true)).toBe("queued");
  });

  it("tells of a session it was forked from only what the two share", () => {
    const fork = fold(ev.created("root", 5), ...run(1), ...run(2, "failed"));
    expect(shownOutcome(fork, 1, false)).toBe("completed");
    // The second message is the fork's own.
    expect(shownOutcome(fork, 5, false)).toBeNull();
    expect(shownOutcome(fork, 5, true)).toBe("failed");
  });

  it("does not take the end of an earlier run for the answer to a message sent into it", () => {
    const into = [
      ev.user("m1", "ask 1"),
      ev.runStarted("r1"),
      ev.delivered("m1"),
      ev.user("m2", "ask 2"),
      ev.runCompleted("r1", "failed"),
    ];
    const queued = fold(ev.created("root", 4), ...into);
    expect(own(queued)).toMatchObject({ first_message: "ask 2", first_run: null });
    const answered = fold(
      ev.created("root", 4),
      ...into,
      ev.runStarted("r2"),
      ev.delivered("m2"),
      ev.runCompleted("r2"),
    );
    expect(own(answered).first_run).toEqual({ status: "completed", verified: null });
  });

  it("is ahead of the server on the session's own part of the family", () => {
    const fork = fold(ev.created("root", 5), ...run(1), ...run(2));
    expect(own(fork)).toEqual({
      id: "open",
      status: "idle",
      head_seq: 6,
      first_message: "ask 2",
      first_message_seq: 6,
      first_run: { status: "completed", verified: null },
    });
    // A message that is on its way is going to be the next event.
    const silent = fold(ev.created("root", 5), ...run(1));
    expect(own(silent)).toMatchObject({ first_message: null, first_message_seq: null });
    expect(own(silent, ["ask"])).toMatchObject({
      head_seq: 6,
      first_message: "ask",
      first_message_seq: 6,
    });
    const known = family(member("root"), member("open", ["root", 5], SILENT));
    expect(attempts(withOwn(known, own(silent, ["ask"])), "open")).toEqual({
      5: ["root", "[open]"],
    });
  });
});

describe("a family that changes while it is shown", () => {
  const record = (id: string, more: Partial<SessionRecord> = {}): SessionRecord => {
    const created = ev.created();
    if (created.type !== "session.created") throw new Error("the fixture changed");
    const {
      first_message: _message,
      first_message_seq: _seq,
      first_run: _first,
      left_run: _left,
      ...kept
    } = member(id);
    return { ...kept, tenant_id: "tenant_1", config: created.config, ...more };
  };
  const known = family(member("root"), member("fork", ["root", 18], { status: "running" }));

  it("has a fork as soon as it is made, with how the session it left had gone on", () => {
    const fork = record("new", { parent_id: "root", forked_at_seq: 1, head_seq: 1 });
    const from = foldEvents(
      log(
        ev.created(),
        ev.user("m1", "ask"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.runCompleted("r1", "failed"),
      ),
    );
    const grown = withFork(known, fork, "Once more.", from);
    expect(grown.sessions.at(-1)).toEqual(
      member("new", ["root", 1], {
        head_seq: 1,
        first_message: "Once more.",
        first_run: null,
        left_run: { status: "failed", verified: null },
      }),
    );
    // The message is kept until the server has it too.
    const read = reread(grown, family(member("root"), member("new", ["root", 1], SILENT)));
    expect(read.sessions.at(-1)).toMatchObject({
      first_message: "Once more.",
      first_message_seq: 2,
    });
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
