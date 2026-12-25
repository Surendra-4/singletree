import { describe, expect, it } from "vitest";
import {
  cachedShare,
  dayOf,
  formatDuration,
  formatElapsed,
  formatTokens,
  sectionEnd,
  summarizeTool,
  ticksOf,
} from "./format";
import { call, ev, log } from "./state/fixtures.test-util";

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
  });
});

describe("tool summaries", () => {
  it("names the verb and the target of each built-in tool", () => {
    expect(summarizeTool("read_file", { path: "a.py", start_line: 10, max_lines: 20 })).toEqual({
      verb: "Read",
      target: "a.py",
      detail: "lines 10–29",
    });
    expect(summarizeTool("search", { pattern: "parse_date", glob: "*.py" })).toMatchObject({
      verb: "Search",
      target: "“parse_date”",
      detail: "in *.py",
    });
    expect(summarizeTool("write_file", { path: "b.md", content: "one\ntwo" })).toMatchObject({
      verb: "Write",
      detail: "2 lines",
    });
    expect(summarizeTool("run", { command: "pytest -q\necho done" }).target).toBe("pytest -q …");
    expect(summarizeTool("list_files", {})).toMatchObject({
      target: ".",
      detail: "the whole workspace",
    });
  });

  it("falls back to the tool's own name and arguments for a tool it does not know", () => {
    expect(summarizeTool("fetch_url", { url: "http://x" })).toMatchObject({
      verb: "fetch_url",
      target: '{"url":"http://x"}',
    });
  });
});

describe("timeline ticks", () => {
  it("says when the workspace was not recorded, and why", () => {
    const ticks = ticksOf(
      log(
        ev.created(),
        ev.snapshot("s1", null),
        ev.snapshot(null, null, "too_large"),
        ev.snapshot(null, null, "failed"),
      ),
    );
    expect(ticks.map((t) => t.kind)).toEqual(["minor", "snapshot", "unrecorded", "unrecorded"]);
    expect(ticks[2]?.label).toBe("Workspace not recorded: it is over the snapshot size limit");
    expect(ticks[3]?.label).toBe("Workspace not recorded: recording it failed");
  });

  it("gives every event a tick, a label and the section it belongs to", () => {
    const ticks = ticksOf(
      log(
        ev.created(),
        ev.user("m1", "fix it"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", ""),
        ev.toolRequested(call("t1", "edit_file", { path: "a.py" })),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", false),
        ev.snapshot("s1", "t1"),
        ev.runCompleted("r1", "failed"),
      ),
    );
    expect(ticks.map((t) => t.kind)).toEqual([
      "minor",
      "user",
      "run",
      "minor",
      "step",
      "minor",
      "tool",
      "minor",
      "fail",
      "snapshot",
      "fail",
    ]);
    expect(ticks[2]).toMatchObject({ runNo: 1, section: "1", label: "Run 1 started" });
    expect(ticks[6]).toMatchObject({ section: "1.1", label: "Edit a.py" });
    expect(ticks[8]?.label).toBe("Failed: Edit a.py");
  });

  it("finds where a section ends, so a margin number means the whole step", () => {
    const ticks = ticksOf(
      log(
        ev.created(),
        ev.user("m1", "fix it"),
        ev.runStarted("r1"),
        ev.delivered("m1"),
        ev.modelRequested("c1", "r1", 1),
        ev.modelCompleted("c1", ""),
        ev.toolRequested(call("t1")),
        ev.toolStarted("t1"),
        ev.toolCompleted("t1", true),
        ev.modelRequested("c2", "r1", 2),
        ev.modelCompleted("c2", "Done."),
        ev.runCompleted("r1"),
        ev.user("m2", "and then"),
      ),
    );
    expect(sectionEnd(ticks, 4)).toBe(4); // the run's opening, up to its first model call
    expect(sectionEnd(ticks, 5)).toBe(9); // step 1.1 with its tool call
    expect(sectionEnd(ticks, 7)).toBe(9);
    expect(sectionEnd(ticks, 10)).toBe(12); // the last step takes the run's close with it
  });
});
