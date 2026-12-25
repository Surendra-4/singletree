import { describe, expect, it } from "vitest";
import { type DiffLine, diffLines, diffStats, toHunks } from "./lines";

/** One character per line: space for unchanged, + for added, - for deleted. */
function shape(lines: DiffLine[]): string {
  return lines
    .map((line) => (line.kind === "same" ? " " : line.kind === "add" ? "+" : "-"))
    .join("");
}

function numbered(count: number, prefix = "line"): string[] {
  return Array.from({ length: count }, (_, index) => `${prefix} ${index + 1}`);
}

/** Rebuilds both sides from a diff, to prove no line was lost or invented. */
function sides(lines: DiffLine[]): { before: string[]; after: string[] } {
  return {
    before: lines.filter((line) => line.kind !== "add").map((line) => line.text),
    after: lines.filter((line) => line.kind !== "del").map((line) => line.text),
  };
}

describe("diffLines", () => {
  it("reports identical text as unchanged", () => {
    const lines = diffLines("a\nb\nc", "a\nb\nc");
    expect(shape(lines)).toBe("   ");
    expect(lines[2]).toEqual({ kind: "same", text: "c", before: 3, after: 3 });
  });

  it("finds an added line and numbers both sides", () => {
    expect(diffLines("a\nc", "a\nb\nc")).toEqual([
      { kind: "same", text: "a", before: 1, after: 1 },
      { kind: "add", text: "b", before: null, after: 2 },
      { kind: "same", text: "c", before: 2, after: 3 },
    ]);
  });

  it("finds a deleted line", () => {
    expect(diffLines("a\nb\nc", "a\nc")).toEqual([
      { kind: "same", text: "a", before: 1, after: 1 },
      { kind: "del", text: "b", before: 2, after: null },
      { kind: "same", text: "c", before: 3, after: 2 },
    ]);
  });

  it("shows a replaced line as the deletion followed by the addition", () => {
    expect(diffLines("a\nold\nc", "a\nnew\nc")).toEqual([
      { kind: "same", text: "a", before: 1, after: 1 },
      { kind: "del", text: "old", before: 2, after: null },
      { kind: "add", text: "new", before: null, after: 2 },
      { kind: "same", text: "c", before: 3, after: 3 },
    ]);
  });

  it("keeps lines that both sides share inside a changed region", () => {
    const lines = diffLines("a\nb\nc\nd\ne", "x\nb\ny\nd\nz");
    expect(shape(lines)).toBe("-+ -+ -+");
    expect(sides(lines)).toEqual({
      before: ["a", "b", "c", "d", "e"],
      after: ["x", "b", "y", "d", "z"],
    });
  });

  it("handles an empty side", () => {
    expect(diffLines("", "")).toEqual([]);
    expect(diffLines("", "a\nb")).toEqual([
      { kind: "add", text: "a", before: null, after: 1 },
      { kind: "add", text: "b", before: null, after: 2 },
    ]);
    expect(diffLines("a\nb", "")).toEqual([
      { kind: "del", text: "a", before: 1, after: null },
      { kind: "del", text: "b", before: 2, after: null },
    ]);
  });

  it("does not invent an empty line for a trailing newline", () => {
    expect(diffLines("a\nb\n", "a\nb\n")).toHaveLength(2);
    expect(shape(diffLines("a\nb\n", "a\nb"))).toBe("  ");
    expect(shape(diffLines("a\n", "a\nb\n"))).toBe(" +");
  });

  it("keeps real empty lines", () => {
    const lines = diffLines("a\n\nb\n", "a\n\n\nb\n");
    expect(shape(lines)).toBe("  + ");
    expect(lines.filter((line) => line.text === "")).toEqual([
      { kind: "same", text: "", before: 2, after: 2 },
      { kind: "add", text: "", before: null, after: 3 },
    ]);
  });

  it("diffs repeated lines without losing any", () => {
    const before = "x\nx\ny\nx\n";
    const after = "x\ny\nx\nx\ny\n";
    const lines = diffLines(before, after);
    expect(sides(lines)).toEqual({
      before: ["x", "x", "y", "x"],
      after: ["x", "y", "x", "x", "y"],
    });
    expect(lines.filter((line) => line.kind === "same").length).toBe(3);
  });

  it("falls back to one replacement when the changed region is too large", () => {
    const shared = "shared in the middle";
    const before = [...numbered(1000, "old"), shared, ...numbered(1000, "old tail")];
    const after = [...numbered(1000, "new"), shared, ...numbered(1000, "new tail")];
    const lines = diffLines(
      ["first", ...before, "last"].join("\n"),
      ["first", ...after, "last"].join("\n"),
    );
    // 2001 x 2001 pairs is over the limit, so the shared middle line is not matched.
    expect(shape(lines)).toBe(` ${"-".repeat(2001)}${"+".repeat(2001)} `);
    expect(lines[0]).toEqual({ kind: "same", text: "first", before: 1, after: 1 });
    expect(lines.at(-1)).toEqual({ kind: "same", text: "last", before: 2003, after: 2003 });
  });

  it("still finds the shared line just under the limit", () => {
    const shared = "shared in the middle";
    const before = [...numbered(999, "old"), shared, ...numbered(1000, "old tail")];
    const after = [...numbered(999, "new"), shared, ...numbered(1000, "new tail")];
    const lines = diffLines(before.join("\n"), after.join("\n"));
    expect(lines.filter((line) => line.kind === "same").map((line) => line.text)).toEqual([shared]);
  });
});

describe("diffStats", () => {
  it("counts added and removed lines", () => {
    expect(diffStats(diffLines("a\nb\nc", "a\nx\ny\nc"))).toEqual({ added: 2, removed: 1 });
    expect(diffStats([])).toEqual({ added: 0, removed: 0 });
  });
});

describe("toHunks", () => {
  const before = numbered(30);

  it("returns no hunks for an unchanged file", () => {
    const text = before.join("\n");
    expect(toHunks(diffLines(text, text))).toEqual({ hunks: [], skippedAfter: 30 });
    expect(toHunks([])).toEqual({ hunks: [], skippedAfter: 0 });
  });

  it("surrounds a change with context and counts what it leaves out", () => {
    const after = [...before];
    after[14] = "changed";
    const { hunks, skippedAfter } = toHunks(diffLines(before.join("\n"), after.join("\n")));
    expect(hunks).toHaveLength(1);
    expect(hunks[0]?.skippedBefore).toBe(11);
    expect(shape(hunks[0]?.lines ?? [])).toBe("   -+   ");
    expect(hunks[0]?.lines[0]?.before).toBe(12);
    expect(skippedAfter).toBe(12);
  });

  it("merges changes whose context touches and splits ones further apart", () => {
    const after = [...before];
    after[4] = "changed 5";
    after[10] = "changed 11";
    after[25] = "changed 26";
    const { hunks, skippedAfter } = toHunks(diffLines(before.join("\n"), after.join("\n")));
    expect(hunks.map((hunk) => shape(hunk.lines))).toEqual(["   -+     -+   ", "   -+   "]);
    expect(hunks.map((hunk) => hunk.skippedBefore)).toEqual([1, 8]);
    expect(skippedAfter).toBe(1);
  });

  it("accounts for every line exactly once", () => {
    const after = [...before];
    after.splice(2, 1);
    after.splice(20, 0, "inserted");
    const lines = diffLines(before.join("\n"), after.join("\n"));
    for (const context of [0, 1, 3, 100]) {
      const { hunks, skippedAfter } = toHunks(lines, context);
      const rebuilt = hunks.flatMap((hunk) => hunk.lines);
      const skipped = hunks.reduce((sum, hunk) => sum + hunk.skippedBefore, 0) + skippedAfter;
      expect(rebuilt.length + skipped).toBe(lines.length);
      expect(rebuilt.filter((line) => line.kind !== "same")).toEqual(
        lines.filter((line) => line.kind !== "same"),
      );
    }
  });

  it("clips context at the ends of the file", () => {
    const { hunks, skippedAfter } = toHunks(diffLines("a\nb", "x\nb"));
    expect(hunks).toEqual([
      {
        skippedBefore: 0,
        lines: [
          { kind: "del", text: "a", before: 1, after: null },
          { kind: "add", text: "x", before: null, after: 1 },
          { kind: "same", text: "b", before: 2, after: 2 },
        ],
      },
    ]);
    expect(skippedAfter).toBe(0);
  });
});
