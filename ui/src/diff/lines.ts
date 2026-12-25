// Line diff for the tool rows (edit_file) and the workspace panel (a file at two snapshots).

import { type Language, type Span, toneLines } from "../code/tones";

export interface DiffLine {
  kind: "same" | "add" | "del";
  text: string;
  /** 1-based line number in the old text, null for an added line. */
  before: number | null;
  /** 1-based line number in the new text, null for a deleted line. */
  after: number | null;
}

// The table of the longest-common-subsequence pass has one cell per pair of lines. Past this
// size the changed region is shown as one replacement instead.
const MAX_CELLS = 4_000_000;

function splitLines(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n");
  if (lines.at(-1) === "") lines.pop();
  return lines;
}

export function diffLines(before: string, after: string): DiffLine[] {
  const a = splitLines(before);
  const b = splitLines(after);

  let prefix = 0;
  while (prefix < a.length && prefix < b.length && a[prefix] === b[prefix]) prefix += 1;
  let suffix = 0;
  while (
    suffix < a.length - prefix &&
    suffix < b.length - prefix &&
    a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
  ) {
    suffix += 1;
  }

  const out: DiffLine[] = [];
  const same = (i: number, j: number): void => {
    out.push({ kind: "same", text: a[i] ?? "", before: i + 1, after: j + 1 });
  };
  const del = (i: number): void => {
    out.push({ kind: "del", text: a[i] ?? "", before: i + 1, after: null });
  };
  const add = (j: number): void => {
    out.push({ kind: "add", text: b[j] ?? "", before: null, after: j + 1 });
  };

  for (let i = 0; i < prefix; i += 1) same(i, i);

  const aEnd = a.length - suffix;
  const bEnd = b.length - suffix;
  const n = aEnd - prefix;
  const m = bEnd - prefix;
  if (n === 0 || m === 0 || n * m > MAX_CELLS) {
    for (let i = prefix; i < aEnd; i += 1) del(i);
    for (let j = prefix; j < bEnd; j += 1) add(j);
  } else {
    const lcs = lcsTable(a, b, prefix, n, m);
    const width = m + 1;
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[prefix + i] === b[prefix + j]) {
        same(prefix + i, prefix + j);
        i += 1;
        j += 1;
      } else if ((lcs[(i + 1) * width + j] ?? 0) >= (lcs[i * width + j + 1] ?? 0)) {
        del(prefix + i);
        i += 1;
      } else {
        add(prefix + j);
        j += 1;
      }
    }
    for (; i < n; i += 1) del(prefix + i);
    for (; j < m; j += 1) add(prefix + j);
  }

  for (let k = 0; k < suffix; k += 1) same(aEnd + k, bEnd + k);
  return out;
}

/**
 * `table[i * (m + 1) + j]` is the length of the longest common subsequence of `a[i..]` and
 * `b[j..]` inside the changed region. A length never exceeds min(n, m), which MAX_CELLS keeps
 * under 2001, so 16 bits are enough.
 */
function lcsTable(a: string[], b: string[], offset: number, n: number, m: number): Uint16Array {
  const width = m + 1;
  const table = new Uint16Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i -= 1) {
    const line = a[offset + i];
    for (let j = m - 1; j >= 0; j -= 1) {
      const at = i * width + j;
      if (line === b[offset + j]) {
        table[at] = (table[at + width + 1] ?? 0) + 1;
      } else {
        table[at] = Math.max(table[at + width] ?? 0, table[at + 1] ?? 0);
      }
    }
  }
  return table;
}

export function diffStats(lines: DiffLine[]): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of lines) {
    if (line.kind === "add") added += 1;
    else if (line.kind === "del") removed += 1;
  }
  return { added, removed };
}

/** The changed lines in groups, each with up to `context` unchanged lines around it. */
export function toHunks(lines: DiffLine[], context = 3): DiffLine[][] {
  const hunks: DiffLine[][] = [];
  let current: DiffLine[] | null = null;
  // Index just past the last line already placed in a hunk.
  let shown = 0;
  // Index just past the last changed line seen.
  let lastChange = Number.NEGATIVE_INFINITY;

  lines.forEach((line, index) => {
    if (line.kind === "same") {
      if (current !== null && index < lastChange + context) {
        current.push(line);
        shown = index + 1;
      }
      return;
    }
    if (current === null || index - context > shown) {
      current = lines.slice(Math.max(shown, index - context), index);
      hunks.push(current);
    } else {
      current.push(...lines.slice(shown, index));
    }
    current.push(line);
    shown = index + 1;
    lastChange = index + 1;
  });

  return hunks;
}

/**
 * The tones of each line of a diff. A removed line is toned as it read in the old text and any
 * other line as it reads in the new one, so a string or a comment that runs over several lines
 * keeps its tone on each side.
 */
export function diffTones(lines: readonly DiffLine[], language: Language | null): Span[][] {
  const side = (left: DiffLine["kind"]): Span[][] =>
    toneLines(
      lines.filter((line) => line.kind !== left).map((line) => line.text),
      language,
    );
  const before = side("add");
  const after = side("del");
  let old = 0;
  let now = 0;
  return lines.map((line) => {
    const spans = line.kind === "del" ? before[old] : after[now];
    if (line.kind !== "add") old += 1;
    if (line.kind !== "del") now += 1;
    return spans ?? [];
  });
}
