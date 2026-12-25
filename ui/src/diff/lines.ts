// Line diff for the tool rows (edit_file) and the workspace panel (a file at two snapshots).

export interface DiffLine {
  kind: "same" | "add" | "del";
  text: string;
  /** 1-based line number in the old text, null for an added line. */
  before: number | null;
  /** 1-based line number in the new text, null for a deleted line. */
  after: number | null;
}

export interface DiffHunk {
  lines: DiffLine[];
  /** Unchanged lines left out between the previous hunk (or the start) and this one. */
  skippedBefore: number;
}

export interface DiffHunks {
  hunks: DiffHunk[];
  /** Unchanged lines left out after the last hunk. */
  skippedAfter: number;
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

/** Groups the changed lines with `context` unchanged lines around them. */
export function toHunks(lines: DiffLine[], context = 3): DiffHunks {
  const hunks: DiffHunk[] = [];
  let current: DiffHunk | null = null;
  // Index just past the last line already placed in a hunk.
  let shown = 0;
  // Index just past the last changed line seen.
  let lastChange = Number.NEGATIVE_INFINITY;

  lines.forEach((line, index) => {
    if (line.kind === "same") {
      if (current !== null && index < lastChange + context) {
        current.lines.push(line);
        shown = index + 1;
      }
      return;
    }
    if (current === null || index - context > shown) {
      const from = Math.max(shown, index - context);
      current = { lines: lines.slice(from, index), skippedBefore: from - shown };
      hunks.push(current);
    } else {
      for (let k = shown; k < index; k += 1) {
        const gap = lines[k];
        if (gap !== undefined) current.lines.push(gap);
      }
    }
    current.lines.push(line);
    shown = index + 1;
    lastChange = index + 1;
  });

  return { hunks, skippedAfter: lines.length - shown };
}
