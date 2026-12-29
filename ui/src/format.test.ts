import { describe, expect, it } from "vitest";
import {
  cachedShare,
  dayOf,
  firstWords,
  formatAgo,
  formatDuration,
  formatElapsed,
  formatTokens,
  summarizeTool,
} from "./format";

describe("numbers", () => {
  it("words durations at the precision that matters", () => {
    expect(formatDuration(12)).toBe("12 ms");
    expect(formatDuration(1240)).toBe("1.2 s");
    expect(formatDuration(41_300)).toBe("41 s");
    expect(formatDuration(125_000)).toBe("2 min 05 s");
  });

  it("counts time that is still passing in whole seconds", () => {
    expect(formatElapsed(-40)).toBe("0 s");
    expect(formatElapsed(9900)).toBe("9 s");
    expect(formatElapsed(125_400)).toBe("2 min 05 s");
  });

  it("shortens token counts", () => {
    expect(formatTokens(950)).toBe("950");
    expect(formatTokens(18_400)).toBe("18.4k");
    expect(formatTokens(412_000)).toBe("412k");
    expect(formatTokens(48_210_000)).toBe("48.2M");
    expect(formatTokens(2_340_000_000)).toBe("2.3B");
  });

  it("gives the cached share of the prompt, or nothing when there was no prompt", () => {
    expect(cachedShare(600, 1000)).toBe("60%");
    expect(cachedShare(0, 0)).toBeNull();
  });
});

describe("days", () => {
  // Local times, as the days are the user's own.
  const now = new Date(2026, 2, 10, 9, 30).getTime();
  const at = (day: number, hour: number, minute = 0) =>
    new Date(2026, 2, day, hour, minute).toISOString();

  it("sorts a time into today, yesterday or earlier by the calendar, not by 24 hours", () => {
    expect(dayOf(at(10, 0), now)).toBe("today");
    expect(dayOf(at(9, 23, 59), now)).toBe("yesterday");
    expect(dayOf(at(9, 0), now)).toBe("yesterday");
    expect(dayOf(at(8, 23, 59), now)).toBe("earlier");
  });

  it("counts a time ahead of the clock as today", () => {
    expect(dayOf(at(10, 9, 31), now)).toBe("today");
    expect(formatAgo(at(10, 9, 31), now)).toBe("just now");
  });

  it("says how long ago a time was in the largest unit that fits", () => {
    const ago = [at(10, 9, 29), at(10, 8, 31), at(10, 8, 30), at(9, 9, 31), at(9, 9), at(7, 9)];
    expect(ago.map((iso) => formatAgo(iso, now))).toEqual([
      "1 min ago",
      "59 min ago",
      "1 h ago",
      "23 h ago",
      "1 day ago",
      "3 days ago",
    ]);
  });
});

describe("tool summaries", () => {
  it("names the target of each built-in tool and what narrows it", () => {
    expect(summarizeTool("read_file", { path: "a.py", start_line: 10, max_lines: 20 })).toEqual({
      target: "a.py",
      detail: "lines 10–29",
    });
    expect(summarizeTool("search", { pattern: "parse_date", glob: "*.py" })).toMatchObject({
      target: "“parse_date”",
      detail: "in *.py",
    });
    expect(summarizeTool("write_file", { path: "b.md", content: "one\ntwo" })).toMatchObject({
      detail: "2 lines",
    });
    expect(summarizeTool("run", { command: "pytest -q\necho done" }).target).toBe("pytest -q …");
    expect(summarizeTool("list_files", {})).toMatchObject({
      target: ".",
      detail: "the whole workspace",
    });
  });

  it("names what a web or note tool was asked about, quoting what was written in words", () => {
    expect(summarizeTool("web_search", { query: "pytest fixtures" }).target).toBe(
      "“pytest fixtures”",
    );
    expect(summarizeTool("web_fetch", { url: "https://example.com/a" }).target).toBe(
      "https://example.com/a",
    );
    expect(summarizeTool("remember", { text: "Tabs, not spaces." }).target).toBe(
      "“Tabs, not spaces.”",
    );
    expect(summarizeTool("recall", { query: "tests" }).target).toBe("“tests”");
    expect(summarizeTool("forget", { id: "note_1" }).target).toBe("note_1");
  });

  it("falls back to the tool's own name and arguments for a tool it does not know", () => {
    expect(summarizeTool("fetch_url", { url: "http://x" })).toMatchObject({
      target: '{"url":"http://x"}',
    });
  });
});

describe("the first words of a text", () => {
  it("are the whole of a short text, on one line", () => {
    expect(firstWords("  Fix the date parser.\n\nAnd add a test. ")).toBe(
      "Fix the date parser. And add a test.",
    );
  });

  it("stop at a word and say that more follows", () => {
    const long = "The date parser swaps day and month for dates like 03/04/2024. Fix it.";
    expect(firstWords(long)).toBe("The date parser swaps day and month for dates…");
  });

  it("cut a word that has no end in sight", () => {
    expect(firstWords("x".repeat(80))).toBe(`${"x".repeat(48)}…`);
  });
});
