import { describe, expect, it } from "vitest";
import type { DirEntry } from "../../api/types";
import { isFile, parentRow, treeOf, visibleRows } from "./tree";

const file = (path: string): DirEntry => ({ path, is_dir: false, size: 1 });
const dir = (path: string): DirEntry => ({ path, is_dir: true, size: 0 });

const listing = [
  file("README.md"),
  dir("src"),
  file("src/parser.py"),
  dir("src/util"),
  file("src/util/dates.py"),
  file("tests/test_parser.py"),
  file("build.py"),
];
const names = (open: string[]) =>
  visibleRows(treeOf(listing), new Set(open)).map((row) => row.path);

describe("the workspace as a tree", () => {
  it("lists the workspace's own entries, folders first, when no folder is open", () => {
    expect(names([])).toEqual(["src", "tests", "build.py", "README.md"]);
  });

  it("puts a folder's entries under it when it is open, and only then", () => {
    expect(names(["src"])).toEqual([
      "src",
      "src/util",
      "src/parser.py",
      "tests",
      "build.py",
      "README.md",
    ]);
    expect(names(["src/util"])).toEqual(["src", "tests", "build.py", "README.md"]);
    expect(names(["src", "src/util"])).toContain("src/util/dates.py");
  });

  it("makes the folders a listing leaves out", () => {
    const rows = visibleRows(treeOf([file("a/b/c.txt")]), new Set(["a", "a/b"]));
    expect(rows).toEqual([
      { path: "a", name: "a", isDir: true, level: 1 },
      { path: "a/b", name: "b", isDir: true, level: 2 },
      { path: "a/b/c.txt", name: "c.txt", isDir: false, level: 3 },
    ]);
  });

  it("keeps a folder with nothing in it", () => {
    expect(visibleRows(treeOf([dir("empty")]), new Set(["empty"]))).toEqual([
      { path: "empty", name: "empty", isDir: true, level: 1 },
    ]);
  });

  it("orders names as a person would: case ignored, numbers by value", () => {
    const rows = visibleRows(treeOf(["b10.txt", "B2.txt", "a.txt"].map(file)), new Set());
    expect(rows.map((row) => row.name)).toEqual(["a.txt", "B2.txt", "b10.txt"]);
  });

  it("is empty for an empty workspace", () => {
    expect(visibleRows(treeOf([]), new Set())).toEqual([]);
  });

  it("tells a file from a folder and from a path that is not there", () => {
    const tree = treeOf(listing);
    expect(isFile(tree, "src/parser.py")).toBe(true);
    expect(isFile(tree, "README.md")).toBe(true);
    expect(isFile(tree, "src")).toBe(false);
    expect(isFile(tree, "src/gone.py")).toBe(false);
  });

  it("finds the row of the folder an entry is in", () => {
    const rows = visibleRows(treeOf(listing), new Set(["src"]));
    expect(parentRow(rows, "src/parser.py")).toBe(0);
    expect(parentRow(rows, "README.md")).toBe(-1);
  });
});
