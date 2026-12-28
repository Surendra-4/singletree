import { describe, expect, it } from "vitest";
import {
  formatAge,
  formatAverage,
  formatCount,
  formatCounter,
  formatDate,
  formatFor,
  formatKeyUse,
  formatLastActive,
  formatMoment,
  formatShare,
  formatTick,
  formatUserShare,
  formatWeekday,
  plural,
  utcDay,
} from "./words";

describe("the numbers of the admin page", () => {
  it("says a count in full up to ten thousand, and shortened above it like tokens", () => {
    expect([0, 999, 1240, 9999].map(formatCount)).toEqual(["0", "999", "1,240", "9,999"]);
    expect([10_000, 182_233, 3_100_000].map(formatCount)).toEqual(["10.0k", "182k", "3.1M"]);
    expect([plural(1, "run"), plural(2, "run")]).toEqual(["1 run", "2 runs"]);
  });

  it("labels an axis without needless decimals", () => {
    expect([0, 500, 2000, 12_500, 40_000_000, 2_000_000_000].map(formatTick)).toEqual([
      "0",
      "500",
      "2k",
      "12.5k",
      "40M",
      "2B",
    ]);
  });

  it("rounds a share down, so that what is not all is never 100%", () => {
    expect(formatShare(1301, 1422)).toBe("91.4%");
    expect(formatShare(2499, 2500)).toBe("99.9%");
    expect(formatShare(5, 5)).toBe("100%");
    expect(formatShare(0, 0)).toBe("–");
  });

  it("gives a share of the users in whole per cent, without rounding to all or to none", () => {
    expect(
      [
        [15, 42],
        [999, 1000],
        [1000, 1000],
        [1, 1000],
        [0, 42],
        [0, 0],
      ].map(([part, whole]) => formatUserShare(part ?? 0, whole ?? 0)),
    ).toEqual(["36%", "99%", "100%", "<1%", "0%", "–"]);
  });

  it("has a dash for what the process does not have", () => {
    expect([formatCounter(null), formatCounter(14)]).toEqual(["–", "14"]);
    expect([formatAverage(null), formatAverage(840), formatAverage(9200)]).toEqual([
      "–",
      "840 ms",
      "9.2 s",
    ]);
  });
});

describe("the days and times of the admin page", () => {
  it("writes them in UTC", () => {
    expect(formatDate("2026-12-29T23:30:00-05:00")).toBe("30 Dec 2026");
    expect(formatWeekday("2026-12-29")).toBe("Tue 29 Dec");
    expect(formatMoment("2026-12-28T22:10:03Z")).toBe("28 Dec 2026, 22:10 UTC");
    expect(utcDay(Date.parse("2026-01-02T23:59:59Z"))).toBe("2026-01-02");
  });

  it("says when a user was last active", () => {
    const today = "2026-12-29";
    expect(
      [today, "2026-12-28", "2026-12-20", "2026-11-29", "2026-11-28", null].map((day) =>
        formatLastActive(day, today),
      ),
    ).toEqual(["Today", "Yesterday", "9 days ago", "30 days ago", "28 Nov 2026", "Never"]);
  });

  it("says when a key was last used", () => {
    expect([formatKeyUse("2026-12-28"), formatKeyUse(null)]).toEqual([
      "last used 28 Dec",
      "never used",
    ]);
  });

  it("says how long something has gone on", () => {
    expect([42_000, 125_000, 2 * 3_600_000 + 5 * 60_000, 3 * 86_400_000].map(formatFor)).toEqual([
      "42 s",
      "2 min 05 s",
      "2 h 05 min",
      "3 days",
    ]);
  });

  it("says how old the numbers are", () => {
    expect([0, 4999, 12_000, 125_000, 7_300_000].map(formatAge)).toEqual([
      "just now",
      "just now",
      "12 s ago",
      "2 min ago",
      "2 h ago",
    ]);
  });
});
