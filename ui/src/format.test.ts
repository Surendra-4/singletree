import { describe, expect, it } from "vitest";
import { cachedShare, formatDuration, formatTokens, summarizeTool, ticksOf } from "./format";
import { call, ev, log } from "./state/fixtures.test-util";

describe("numbers", () => {
  it("words durations at the precision that matters", () => {
    expect(formatDuration(12)).toBe("12 ms");
    expect(formatDuration(1240)).toBe("1.2 s");
    expect(formatDuration(41_300)).toBe("41 s");
    expect(formatDuration(125_000)).toBe("2 min 05 s");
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
});
