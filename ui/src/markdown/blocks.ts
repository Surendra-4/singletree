// Block-level markdown for model output, built for streaming.
//
// The parser reads lines left to right and every decision that ends a block depends only on
// how the next line begins (or on lines that are already terminated by a newline). So once a
// second block has started, the first can never change again, and a message that grows by one
// chunk only needs its last block parsed again. `parseMarkdown` relies on that to reuse spans.
//
// Deliberate differences from CommonMark, each one made to keep that property or because
// models do not write the construct: no setext headings, no indented code, a blank line ends a
// list (a loose list becomes several lists, which is why a list carries `start`), a thematic
// break needs a blank line before it, and `#` needs a space after it.

export type Align = "left" | "center" | "right" | null;
export type HeadingLevel = 1 | 2 | 3 | 4 | 5 | 6;

export interface ListItem {
  text: string;
  children: ListBlock[];
}

export interface ListBlock {
  kind: "list";
  ordered: boolean;
  start: number;
  items: ListItem[];
}

export type Block =
  | { kind: "paragraph"; text: string }
  | { kind: "heading"; level: HeadingLevel; text: string }
  | { kind: "code"; lang: string; text: string; closed: boolean }
  | ListBlock
  | { kind: "quote"; text: string }
  | { kind: "rule" }
  | { kind: "table"; header: string[]; align: Align[]; rows: string[][] };

export interface BlockSpan {
  start: number;
  end: number;
  /** Stable for a block while the source only grows: its start offset. */
  key: string;
  block: Block;
}

export interface ParsedMarkdown {
  source: string;
  spans: BlockSpan[];
}

interface Line {
  start: number;
  end: number;
  text: string;
  /** `text` without its leading whitespace. Empty for a blank line. */
  body: string;
  indent: number;
  /** False only for the last line of a source that does not end in a newline. */
  terminated: boolean;
}

interface Read {
  block: Block;
  /** Index of the first line after the block. */
  next: number;
}

const FENCE_START = /^(?:`{3}|~{3})/;
const FENCE_OPEN = /^(`{3,}|~{3,})(.*)$/;
const HEADING = /^(#{1,6})[ \t]+(.*)$/;
const RULE = /^([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const LIST = /^(?:[-*+]|(\d{1,9})[.)])[ \t]+(.*)$/;
const DELIMITER_CELL = /^:?-+:?$/;
const LEVELS = [1, 2, 3, 4, 5, 6] as const;

export function parseMarkdown(source: string, previous?: ParsedMarkdown): ParsedMarkdown {
  if (previous !== undefined) {
    if (previous.source === source) return previous;
    const last = previous.spans.at(-1);
    if (last !== undefined && source.startsWith(previous.source)) {
      const spans = previous.spans.slice(0, -1);
      for (const span of parseFrom(source, last.start)) spans.push(span);
      return { source, spans };
    }
  }
  return { source, spans: parseFrom(source, 0) };
}

function parseFrom(source: string, from: number): BlockSpan[] {
  const lines = readLines(source, from);
  const spans: BlockSpan[] = [];
  let i = 0;
  while (i < lines.length) {
    const first = lines[i];
    if (first === undefined) break;
    if (first.body === "") {
      i += 1;
      continue;
    }
    const { block, next } = readBlock(lines, i, first);
    const last = lines[next - 1] ?? first;
    spans.push({ start: first.start, end: last.end, key: String(first.start), block });
    i = next;
  }
  return spans;
}

function readLines(source: string, from: number): Line[] {
  const lines: Line[] = [];
  let pos = from;
  while (pos < source.length) {
    const newline = source.indexOf("\n", pos);
    const terminated = newline !== -1;
    const end = terminated ? newline : source.length;
    let text = source.slice(pos, end);
    if (text.endsWith("\r")) text = text.slice(0, -1);
    const body = text.trimStart();
    lines.push({ start: pos, end, text, body, indent: indentOf(text), terminated });
    pos = end + 1;
  }
  return lines;
}

function indentOf(text: string): number {
  let width = 0;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text.charAt(i);
    if (ch === " ") width += 1;
    else if (ch === "\t") width += 4;
    else break;
  }
  return width;
}

function readBlock(lines: Line[], i: number, first: Line): Read {
  const fence = FENCE_OPEN.exec(first.body);
  if (fence !== null) return readCode(lines, i, first, fence[1] ?? "```", fence[2] ?? "");

  const heading = HEADING.exec(first.body);
  if (heading !== null) {
    const level = LEVELS[(heading[1] ?? "#").length - 1] ?? 6;
    const text = (heading[2] ?? "").replace(/[ \t]+#+[ \t]*$/, "").trim();
    return { block: { kind: "heading", level, text }, next: i + 1 };
  }

  if (RULE.test(first.body)) return { block: { kind: "rule" }, next: i + 1 };
  if (first.body.startsWith(">")) return readQuote(lines, i);

  const item = LIST.exec(first.body);
  if (item !== null) return readList(lines, i, first);

  const align = tableAt(lines, i, false);
  if (align !== null) return readTable(lines, i, first, align);

  return readParagraph(lines, i, first);
}

function readCode(lines: Line[], i: number, open: Line, marker: string, info: string): Read {
  const ch = marker.charAt(0);
  const content: string[] = [];
  let closed = false;
  let j = i + 1;
  while (j < lines.length) {
    const line = lines[j];
    if (line === undefined) break;
    j += 1;
    if (closesFence(line.body, ch, marker.length)) {
      closed = true;
      break;
    }
    content.push(dropIndent(line.text, open.indent));
  }
  const lang = info.trim().split(/\s+/)[0] ?? "";
  return { block: { kind: "code", lang, text: content.join("\n"), closed }, next: j };
}

function closesFence(body: string, ch: string, length: number): boolean {
  let run = 0;
  while (body.charAt(run) === ch) run += 1;
  return run >= length && body.slice(run).trim() === "";
}

function dropIndent(text: string, width: number): string {
  let i = 0;
  while (i < width && text.charAt(i) === " ") i += 1;
  return text.slice(i);
}

function readQuote(lines: Line[], i: number): Read {
  const content: string[] = [];
  let j = i;
  while (j < lines.length) {
    const line = lines[j];
    if (line === undefined || !line.body.startsWith(">")) break;
    content.push(line.body.slice(1).replace(/^ /, "").trimEnd());
    j += 1;
  }
  return { block: { kind: "quote", text: content.join("\n") }, next: j };
}

interface Entry {
  indent: number;
  ordered: boolean;
  start: number;
  text: string;
}

function entryOf(line: Line, match: RegExpExecArray): Entry {
  const number = match[1];
  return {
    indent: line.indent,
    ordered: number !== undefined,
    start: number === undefined ? 1 : Number(number),
    text: (match[2] ?? "").trimEnd(),
  };
}

/** True when a line can never be part of the list, list item or table row above it. */
function startsOtherBlock(body: string): boolean {
  return FENCE_START.test(body) || HEADING.test(body) || body.startsWith(">");
}

function readList(lines: Line[], i: number, first: Line): Read {
  const entries: Entry[] = [];
  let ordered = false;
  let j = i;
  while (j < lines.length) {
    const line = lines[j];
    if (line === undefined || line.body === "" || startsOtherBlock(line.body)) break;
    const match = LIST.exec(line.body);
    if (match !== null) {
      const entry = entryOf(line, match);
      if (entries.length === 0) ordered = entry.ordered;
      // A top-level item of the other kind starts a new list.
      else if (entry.indent < first.indent + 2 && entry.ordered !== ordered) break;
      entries.push(entry);
    } else {
      const last = entries.at(-1);
      if (last !== undefined) last.text += `\n${line.body.trimEnd()}`;
    }
    j += 1;
  }
  return { block: nest(entries, first.indent), next: j };
}

interface Level {
  indent: number;
  list: ListBlock;
}

function listFor(entry: Entry): ListBlock {
  return { kind: "list", ordered: entry.ordered, start: entry.start, items: [] };
}

function nest(entries: Entry[], baseIndent: number): ListBlock {
  const head = entries[0];
  const root: Level = {
    indent: baseIndent,
    list:
      head === undefined ? { kind: "list", ordered: false, start: 1, items: [] } : listFor(head),
  };
  const stack: Level[] = [root];
  const top = (): Level => stack.at(-1) ?? root;

  for (const entry of entries) {
    while (stack.length > 1 && entry.indent < top().indent) stack.pop();
    const level = top();
    const parent = level.list.items.at(-1);
    if (parent !== undefined && entry.indent >= level.indent + 2) {
      const child = listFor(entry);
      parent.children.push(child);
      stack.push({ indent: entry.indent, list: child });
    } else if (stack.length > 1 && level.list.ordered !== entry.ordered) {
      stack.pop();
      const owner = top().list.items.at(-1);
      if (owner !== undefined) {
        const sibling = listFor(entry);
        owner.children.push(sibling);
        stack.push({ indent: level.indent, list: sibling });
      }
    }
    top().list.items.push({ text: entry.text, children: [] });
  }
  return root.list;
}

function splitRow(body: string): string[] {
  let row = body.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
  const cells: string[] = [];
  let cell = "";
  for (let i = 0; i < row.length; i += 1) {
    const ch = row.charAt(i);
    if (ch === "\\" && row.charAt(i + 1) === "|") {
      cell += "|";
      i += 1;
    } else if (ch === "|") {
      cells.push(cell.trim());
      cell = "";
    } else {
      cell += ch;
    }
  }
  cells.push(cell.trim());
  return cells;
}

function alignOf(cell: string): Align {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (left) return "left";
  if (right) return "right";
  return null;
}

/**
 * The column alignments when lines `i` and `i + 1` are a table's header and delimiter row.
 * Inside a paragraph (`settled`) the delimiter row must already end in a newline: splitting a
 * paragraph is a decision about an earlier block, so it may only be made on finished text.
 */
function tableAt(lines: Line[], i: number, settled: boolean): Align[] | null {
  const header = lines[i];
  const delimiter = lines[i + 1];
  if (header === undefined || delimiter === undefined) return null;
  if (!header.body.includes("|") || !delimiter.body.includes("-")) return null;
  if (settled && !delimiter.terminated) return null;
  if (LIST.test(delimiter.body)) return null;
  const cells = splitRow(delimiter.body);
  if (!cells.every((cell) => DELIMITER_CELL.test(cell))) return null;
  if (cells.length !== splitRow(header.body).length) return null;
  return cells.map(alignOf);
}

function readTable(lines: Line[], i: number, first: Line, align: Align[]): Read {
  const header = splitRow(first.body);
  const rows: string[][] = [];
  let j = i + 2;
  while (j < lines.length) {
    const line = lines[j];
    if (line === undefined || line.body === "") break;
    if (startsOtherBlock(line.body) || LIST.test(line.body)) break;
    const cells = splitRow(line.body).slice(0, header.length);
    while (cells.length < header.length) cells.push("");
    rows.push(cells);
    j += 1;
  }
  return { block: { kind: "table", header, align, rows }, next: j };
}

function readParagraph(lines: Line[], i: number, first: Line): Read {
  const content: string[] = [first.text.trim()];
  let j = i + 1;
  while (j < lines.length) {
    const line = lines[j];
    if (line === undefined || line.body === "") break;
    if (startsOtherBlock(line.body) || LIST.test(line.body)) break;
    if (tableAt(lines, j, true) !== null) break;
    content.push(line.text.trim());
    j += 1;
  }
  return { block: { kind: "paragraph", text: content.join("\n") }, next: j };
}
