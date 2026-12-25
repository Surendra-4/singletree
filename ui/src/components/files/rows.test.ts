import { describe, expect, it } from "vitest";
import { languageOf } from "../../code/tones";
import { columnsOf, fileDiff, hunkHeader, textLines } from "./rows";

const numbered = (count: number, from = 1) =>
  Array.from({ length: count }, (_, at) => `line ${from + at}\n`).join("");

describe("a file's diff as rows", () => {
  it("heads each hunk with where it starts and how many lines it spans on each side", () => {
    const before = numbered(30);
    const after = before.replace("line 20\n", "line twenty\nline twenty and a half\n");
    const diff = fileDiff(before, after, null, null);
    expect(diff.rows[0]).toEqual({ kind: "hunk", text: "@@ -17,7 +17,8 @@" });
    expect(diff.rows).toHaveLength(1 + 3 + 1 + 2 + 3);
    expect(diff).toMatchObject({ added: 2, removed: 1, lastLine: 24 });
  });

  it("starts a new hunk where the unchanged lines between two changes are left out", () => {
    const before = numbered(40);
    const after = before.replace("line 5\n", "five\n").replace("line 30\n", "thirty\n");
    const heads = fileDiff(before, after, null, null).rows.filter((row) => row.kind === "hunk");
    expect(heads).toEqual([
      { kind: "hunk", text: "@@ -2,7 +2,7 @@" },
      { kind: "hunk", text: "@@ -27,7 +27,7 @@" },
    ]);
  });

  it("shows a file that is all new or all gone whole, under one line that says so", () => {
    const added = fileDiff("", numbered(12), "New file", null);
    expect(added.rows[0]).toEqual({ kind: "hunk", text: "New file" });
    expect(added.rows).toHaveLength(13);
    expect(added).toMatchObject({ added: 12, removed: 0, lastLine: 12 });
    const deleted = fileDiff(numbered(3), "", "Deleted file", null);
    expect(deleted).toMatchObject({ added: 0, removed: 3, lastLine: 3 });
  });

  it("has no rows for two equal texts", () => {
    expect(fileDiff("a\n", "a\n", null, null)).toMatchObject({ rows: [], added: 0, removed: 0 });
  });

  it("takes the highest line number from either side", () => {
    expect(fileDiff(numbered(120), "short\n", null, null).lastLine).toBe(120);
  });

  it("writes a hunk with no line on one side as starting at line 0 there", () => {
    const lines = [{ kind: "add" as const, text: "a", before: null, after: 1 }];
    expect(hunkHeader(lines)).toBe("@@ -0,0 +1,1 @@");
  });

  it("gives each line its tones in the file's language", () => {
    const { rows } = fileDiff("x = 1\n", "x = 2  # two\n", null, languageOf("a.py"));
    expect(rows.map((row) => (row.kind === "line" ? row.spans : row.text))).toEqual([
      "@@ -1,1 +1,1 @@",
      [
        { text: "x = ", tone: null },
        { text: "1", tone: "value" },
      ],
      [
        { text: "x = ", tone: null },
        { text: "2", tone: "value" },
        { text: "  ", tone: null },
        { text: "# two", tone: "comment" },
      ],
    ]);
  });

  it("shows a change of 5,000 lines as every old line removed and every new one added", () => {
    const diff = fileDiff(numbered(5000), numbered(5000, 100_000), null, null);
    expect(diff.rows).toHaveLength(10_001);
    expect(diff).toMatchObject({ added: 5000, removed: 5000, lastLine: 5000 });
  });
});

describe("the width of the longest line", () => {
  it("counts character cells, with a tab at its full width", () => {
    expect(columnsOf(["ab", "abcd", ""])).toBe(4);
    expect(columnsOf(["\tif x:", "\t\treturn"])).toBe(14);
    expect(columnsOf([])).toBe(0);
  });
});

describe("the lines of a file", () => {
  it("ends the last line at a final newline", () => {
    expect(textLines("a\nb\n")).toEqual(["a", "b"]);
    expect(textLines("a\n\nb")).toEqual(["a", "", "b"]);
    expect(textLines("")).toEqual([]);
  });
});
