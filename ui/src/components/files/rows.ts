// A file's diff as the flat list of rows the panel draws: hunk headers and numbered lines.

import type { Language, Span } from "../../code/tones";
import { type DiffLine, diffLines, diffStats, diffTones, toHunks } from "../../diff/lines";

export type DiffRow =
  { kind: "hunk"; text: string } | { kind: "line"; line: DiffLine; spans: Span[] };

interface FileDiff {
  rows: DiffRow[];
  added: number;
  removed: number;
  /** The longest line in character cells, for the width of the scrolling area. */
  columns: number;
  /** The highest line number shown, for the width of the number columns. */
  lastLine: number;
}

/** How many cells a tab takes; the stylesheet sets the same `tab-size`. */
const TAB = 4;

/** The width of the longest of `texts` in character cells, with every tab at its widest. */
export function columnsOf(texts: Iterable<string>): number {
  let widest = 0;
  for (const text of texts) {
    let cells = text.length;
    for (let at = text.indexOf("\t"); at !== -1; at = text.indexOf("\t", at + 1)) cells += TAB - 1;
    if (cells > widest) widest = cells;
  }
  return widest;
}

/** `@@ -18,5 +18,8 @@`: where the hunk starts in each text and how many lines it spans there. */
export function hunkHeader(lines: readonly DiffLine[]): string {
  let before = 0;
  let after = 0;
  for (const line of lines) {
    if (line.kind !== "add") before += 1;
    if (line.kind !== "del") after += 1;
  }
  // A side with no line in the hunk is an empty file: every hunk carries context otherwise.
  const beforeStart = lines.find((line) => line.before !== null)?.before ?? 0;
  const afterStart = lines.find((line) => line.after !== null)?.after ?? 0;
  return `@@ -${beforeStart},${before} +${afterStart},${after} @@`;
}

/**
 * The diff of two texts. `whole` is the one line said above a file that is all new or all
 * gone, where a hunk header would say nothing. `language` is what the lines are toned as.
 */
export function fileDiff(
  before: string,
  after: string,
  whole: string | null,
  language: Language | null,
): FileDiff {
  const lines = diffLines(before, after);
  const tones = diffTones(lines, language);
  const spans = new Map(lines.map((line, at) => [line, tones[at] ?? []]));
  const hunks =
    whole === null
      ? toHunks(lines).map((hunk) => ({ text: hunkHeader(hunk), lines: hunk }))
      : [{ text: whole, lines }];
  const rows: DiffRow[] = [];
  let lastLine = 0;
  for (const hunk of hunks) {
    rows.push({ kind: "hunk", text: hunk.text });
    for (const line of hunk.lines) {
      rows.push({ kind: "line", line, spans: spans.get(line) ?? [] });
      lastLine = Math.max(lastLine, line.before ?? 0, line.after ?? 0);
    }
  }
  return {
    rows,
    ...diffStats(lines),
    columns: columnsOf(hunks.flatMap((hunk) => hunk.lines.map((line) => line.text))),
    lastLine,
  };
}

/** The lines of a text file as they are numbered: a final newline ends the last line. */
export function textLines(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n");
  if (lines.at(-1) === "") lines.pop();
  return lines;
}
