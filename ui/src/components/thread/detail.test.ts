import { describe, expect, it } from "vitest";
import type { ToolCall } from "../../api/types";
import { call, ev, foldEvents, log } from "../../state/fixtures.test-util";
import type { Changes } from "../../state/thread";
import type { ToolItem } from "../../state/transcript";
import type { FileStat } from "../../state/workspace";
import { callDetail, shownChanges } from "./detail";

/** A call as the reducer holds it once it has run with this output. */
function ran(toolCall: ToolCall, output = "", ok = true): ToolItem {
  const { items } = foldEvents(
    log(
      ev.created(),
      ev.toolRequested(toolCall),
      ev.toolStarted(toolCall.call_id),
      ev.toolCompleted(toolCall.call_id, ok, output),
    ),
  );
  const item = items[0];
  if (item?.kind !== "tool") throw new Error("the log holds no tool call");
  return item;
}

describe("an opened tool call", () => {
  it("shows a command and what it printed", () => {
    const detail = callDetail(
      ran(call("t1", "run", { command: "pytest -q" }), "exit code 0\n5 passed"),
    );
    expect(detail).toEqual({
      head: "$ pytest -q",
      aside: "",
      lines: null,
      cut: 0,
      output: "exit code 0\n5 passed",
    });
  });

  it("does not repeat a command that its own output starts with", () => {
    const item = ran(call("t1", "run", { command: "pytest -q" }), "$ pytest -q\n5 passed");
    expect(callDetail(item).output).toBe("5 passed");
  });

  it("shows the path, the range and the excerpt of a read", () => {
    const item = ran(
      call("t1", "read_file", { path: "a.py", start_line: 10, max_lines: 20 }),
      "10: x",
    );
    expect(callDetail(item)).toMatchObject({ head: "a.py", aside: "lines 10–29", output: "10: x" });
  });

  it("shows the pattern of a search, where it looked and what matched", () => {
    const item = ran(call("t1", "search", { pattern: "parse_date", glob: "*.py" }), "a.py:3: def");
    expect(callDetail(item)).toMatchObject({
      head: "parse_date",
      aside: "in *.py",
      output: "a.py:3: def",
    });
  });

  it("shows a written file as added lines, not the tool's one-line receipt", () => {
    const item = ran(
      call("t1", "write_file", { path: "a.py", content: "x = 1\ny = 2\n" }),
      "Wrote a.py.",
    );
    const detail = callDetail(item);
    expect(detail).toMatchObject({ head: "a.py", cut: 0, output: "" });
    expect(detail.lines?.map((line) => `${line.kind} ${line.text}`)).toEqual([
      "add x = 1",
      "add y = 2",
    ]);
  });

  it("shows an edit as the lines it took out and put in", () => {
    const args = { path: "a.py", old_text: "a\nb\nc", new_text: "a\nB\nc", replace_all: true };
    const detail = callDetail(ran(call("t1", "edit_file", args), "Edited a.py."));
    expect(detail.aside).toBe("every match");
    expect(detail.lines?.map((line) => `${line.kind} ${line.text}`)).toEqual([
      "same a",
      "del b",
      "add B",
      "same c",
    ]);
  });

  it("keeps what an edit that failed printed, which says why", () => {
    const args = { path: "a.py", old_text: "a", new_text: "b" };
    const detail = callDetail(ran(call("t1", "edit_file", args), "old_text was not found", false));
    expect(detail.output).toBe("old_text was not found");
  });

  it("leaves out an output that only repeats the error", () => {
    const detail = callDetail(ran(call("t1", "read_file", { path: "a.py" }), "denied", false));
    expect(detail.output).toBe("");
  });

  it("shows the first 200 lines of a long change and counts the rest", () => {
    const content = Array.from({ length: 260 }, (_, n) => `line ${n}`).join("\n");
    const detail = callDetail(ran(call("t1", "write_file", { path: "a.py", content })));
    expect(detail.lines).toHaveLength(200);
    expect(detail.cut).toBe(60);
  });

  it("shows the address of a page that was read, as a link, and its text", () => {
    const page = "Web page https://example.com/a, title: A\n\nThe text.";
    const detail = callDetail(ran(call("t1", "web_fetch", { url: "https://example.com/a" }), page));
    expect(detail).toMatchObject({
      head: "https://example.com/a",
      href: "https://example.com/a",
      output: page,
      wrap: true,
    });
  });

  it("makes no link of an address that is not a web address", () => {
    for (const url of ["javascript:alert(1)", "mailto:a@example.com", "file:///etc/passwd", "x"]) {
      expect(callDetail(ran(call("t1", "web_fetch", { url }))).href).toBeUndefined();
    }
  });

  it("shows what was searched for and the results, without the line that repeats it", () => {
    const output = "Web search results for: fixtures\n1. Title\n   https://example.com/a";
    const detail = callDetail(ran(call("t1", "web_search", { query: "fixtures" }), output));
    expect(detail).toMatchObject({
      head: "fixtures",
      output: "1. Title\n   https://example.com/a",
    });
  });

  it("shows the note that was saved, the query for notes and what was answered", () => {
    const saved = ran(call("t1", "remember", { text: "Tabs." }), "Saved as note note_1.");
    expect(callDetail(saved)).toMatchObject({ head: "Tabs.", output: "Saved as note note_1." });
    const found = ran(call("t1", "recall", { query: "tabs" }), "- note_1: Tabs.");
    expect(callDetail(found)).toMatchObject({ head: "tabs", output: "- note_1: Tabs." });
  });

  it("names a forgotten note by its id only when its words were never seen", () => {
    const item = ran(call("t1", "forget", { id: "note_1" }), "Forgot note note_1.");
    expect(callDetail(item).head).toBe("note_1");
    expect(callDetail({ ...item, noteText: "Tabs." }).head).toBe("Tabs.");
  });

  it("shows the arguments and the answer of an MCP server's tool, named with its server", () => {
    const item = ran(call("t1", "docs_search", { query: "setup", limit: 3 }), "1. Setup guide");
    const source = { server: "docs", tool: "search", mutating: false };
    expect(callDetail({ ...item, source })).toMatchObject({
      head: "search on docs",
      output: "query: setup\nlimit: 3\n\n1. Setup guide",
      wrap: true,
    });
  });

  it("lists the arguments of a tool it does not know, one to a line", () => {
    const item = ran(call("t1", "fetch_url", { url: "http://x", depth: 2 }), "ok");
    expect(callDetail(item)).toMatchObject({
      head: "fetch_url",
      output: "url: http://x\ndepth: 2\n\nok",
    });
  });
});

describe("the files-changed row", () => {
  const changes: Changes = {
    files: [
      { path: "tests/test_a.py", change: "written" },
      { path: "a.py", change: "edited" },
    ],
    before: "s1",
    after: "s2",
    noEarlierRecord: false,
  };
  const stat = (path: string, added: number, removed: number): FileStat => ({
    path,
    change: "modified",
    added,
    removed,
  });

  it("names the files the log names, without line counts, until the diff has loaded", () => {
    expect(shownChanges(changes, null)).toEqual({
      count: 2,
      named: [
        { path: "tests/test_a.py", added: null, removed: null },
        { path: "a.py", added: null, removed: null },
      ],
    });
  });

  it("counts every file of the diff and names the agent's own first, in the order it touched them", () => {
    const stats = [stat("a.py", 3, 1), stat("build/out.txt", 9, 0), stat("tests/test_a.py", 5, 0)];
    expect(shownChanges(changes, stats)).toEqual({
      count: 3,
      named: [
        { path: "tests/test_a.py", added: 5, removed: 0 },
        { path: "a.py", added: 3, removed: 1 },
      ],
    });
  });

  it("has nothing to say when the diff is empty, or not loaded and the log names no file", () => {
    expect(shownChanges(changes, [])).toBeNull();
    expect(shownChanges({ ...changes, files: [] }, null)).toBeNull();
  });
});
