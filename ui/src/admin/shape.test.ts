import { describe, expect, it, vi } from "vitest";
import {
  completion,
  labelled,
  moreUsers,
  niceScale,
  PAGE,
  type Rows,
  readUsers,
  stack,
} from "./shape";
import type { Counts, UserRow, UsersPage, UsersQuery } from "./types";

const counts = (over: Partial<Counts>): Counts => ({
  sessions: 0,
  runs: 0,
  completed: 0,
  failed: 0,
  cancelled: 0,
  stalled: 0,
  budget_exhausted: 0,
  prompt_tokens: 0,
  completion_tokens: 0,
  ...over,
});

describe("the share of runs that completed", () => {
  it("counts the runs that ended, in every way they can, and no run that goes on", () => {
    const days = [
      counts({ runs: 9, completed: 4, failed: 1, cancelled: 1 }),
      counts({ runs: 4, completed: 2, stalled: 1, budget_exhausted: 1 }),
    ];
    expect(completion(days)).toEqual({ completed: 6, ended: 10 });
  });
});

describe("a count axis", () => {
  it("goes from zero to a round number at or above the most, in round steps", () => {
    expect(niceScale(212)).toEqual({ top: 300, ticks: [0, 100, 200, 300] });
    expect(niceScale(1422)).toEqual({ top: 1500, ticks: [0, 500, 1000, 1500] });
    expect(niceScale(8)).toEqual({ top: 8, ticks: [0, 2, 4, 6, 8] });
  });

  it("has whole steps for small counts and an axis when there is nothing", () => {
    expect(niceScale(1)).toEqual({ top: 1, ticks: [0, 1] });
    expect(niceScale(3)).toEqual({ top: 3, ticks: [0, 1, 2, 3] });
    expect(niceScale(0)).toEqual({ top: 1, ticks: [0, 1] });
  });
});

describe("the dates under a chart", () => {
  it("always names the last day, and as many before it as have room", () => {
    expect(labelled(7, 600)).toEqual([0, 1, 2, 3, 4, 5, 6]);
    expect(labelled(30, 440)).toEqual([4, 9, 14, 19, 24, 29]);
    expect(labelled(90, 300).at(-1)).toBe(89);
    expect(labelled(90, 300).length).toBeLessThanOrEqual(4);
  });
});

describe("a stacked column", () => {
  it("gives no room to what is nothing, and keeps the pieces a pixel apart", () => {
    expect(stack([10, 0, 5], 2)).toEqual([
      { series: 0, bottom: 0, height: 20 },
      { series: 2, bottom: 21, height: 9 },
    ]);
  });

  it("keeps what is there visible, however little it is", () => {
    const [, small] = stack([1000, 1], 0.1);
    expect(small?.height).toBe(1.5);
  });
});

const user = (n: number): UserRow => ({
  id: `ten_${n}`,
  name: `user ${n}`,
  email: null,
  created_at: "2026-01-01T00:00:00Z",
  last_active_day: null,
  active_now: false,
  sessions: 0,
  keys: 0,
  runs_30d: 0,
  tokens_30d: 0,
});

/** A server with `total` users, whose cursor is how many came before. */
function server(total: number) {
  return vi.fn(async (asked: { limit: number; cursor?: string | undefined }) => {
    const from = Number(asked.cursor ?? 0);
    const to = Math.min(total, from + asked.limit);
    const page: UsersPage = {
      total,
      matching: total,
      users: Array.from({ length: to - from }, (_, i) => user(from + i)),
      next_cursor: to < total ? String(to) : null,
    };
    return page;
  });
}

const QUERY: UsersQuery = { q: "", sort: "last_active", order: "desc" };
const signal = new AbortController().signal;

describe("the list of users", () => {
  it("begins with one page and grows by the next one", async () => {
    const read = server(60);
    const first = await readUsers(read, QUERY, null, signal);
    expect(first.users).toHaveLength(PAGE);
    const more = await moreUsers(read, QUERY, first, signal);
    expect(more.users.map((one) => one.id)).toEqual(
      Array.from({ length: 50 }, (_, i) => `ten_${i}`),
    );
    expect(read.mock.lastCall?.[0]).toMatchObject({ limit: PAGE, cursor: "25" });
    expect(more.next_cursor).toBe("50");
  });

  it("is read again at the length it has, over as many requests as that takes", async () => {
    const read = server(500);
    const shown: Rows = {
      ...(await readUsers(read, QUERY, null, signal)),
      users: Array.from({ length: 275 }, (_, i) => user(i)),
    };
    read.mockClear();
    const again = await readUsers(read, QUERY, shown, signal);
    expect(again.users).toHaveLength(275);
    expect(read.mock.calls.map(([asked]) => asked.limit)).toEqual([200, 75]);
  });

  it("begins again for a new search or order, and reads no further than there is", async () => {
    const read = server(30);
    const long = await moreUsers(read, QUERY, await readUsers(read, QUERY, null, signal), signal);
    expect(long.users).toHaveLength(30);
    const searched = await readUsers(read, { ...QUERY, q: "a" }, long, signal);
    expect(searched.users).toHaveLength(PAGE);
  });
});
