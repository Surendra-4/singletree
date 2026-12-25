// Inline markdown for model output. The text is untrusted: nothing here produces HTML, raw
// tags stay text, and only http, https and mailto links become links.

export type InlineNode =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "strong"; children: InlineNode[] }
  | { kind: "em"; children: InlineNode[] }
  | { kind: "strike"; children: InlineNode[] }
  | { kind: "link"; href: string; children: InlineNode[] }
  | { kind: "br" };

// Deeper nesting than this is not something a person writes; it is left as plain text so a
// hostile or broken output cannot recurse without bound.
const MAX_DEPTH = 6;
const BARE_URL = /https?:\/\/[^\s<>`]+/y;
const ANGLE_URL = /<((?:https?:\/\/|mailto:)[^\s<>]+)>/y;
const ESCAPABLE = /[!-/:-@[-`{-~]/;
const WORD = /[\p{L}\p{N}]/u;

/** The href when it is one this client will link to, else null. */
export function safeHref(href: string): string | null {
  const value = href.trim();
  if (!/^(?:https?:\/\/|mailto:)\S+$/i.test(value)) return null;
  for (let i = 0; i < value.length; i += 1) {
    if (value.charCodeAt(i) < 0x20) return null;
  }
  return value;
}

export function parseInline(text: string): InlineNode[] {
  return parse(text, 0);
}

function parse(s: string, depth: number): InlineNode[] {
  if (depth >= MAX_DEPTH) return s === "" ? [] : [{ kind: "text", text: s }];

  const out: InlineNode[] = [];
  // Markers already searched for without finding a closer. A later opener of the same marker
  // cannot find one either, which keeps a run of unclosed markers linear.
  const dead = new Set<string>();
  let buffer = "";
  const flush = (): void => {
    if (buffer !== "") out.push({ kind: "text", text: buffer });
    buffer = "";
  };
  const nested = (inner: string): InlineNode[] => parse(inner, depth + 1);

  let i = 0;
  while (i < s.length) {
    const ch = s.charAt(i);

    if (ch === "\\") {
      const next = s.charAt(i + 1);
      if (next === "\n") {
        flush();
        out.push({ kind: "br" });
        i += 2;
      } else if (ESCAPABLE.test(next)) {
        buffer += next;
        i += 2;
      } else {
        buffer += ch;
        i += 1;
      }
      continue;
    }

    if (ch === "\n") {
      buffer = buffer.trimEnd();
      flush();
      out.push({ kind: "br" });
      i += 1;
      continue;
    }

    if (ch === "`") {
      const run = runLength(s, i, "`");
      const marker = "`".repeat(run);
      const close = dead.has(marker) ? -1 : findBackticks(s, i + run, run);
      if (close === -1) {
        dead.add(marker);
        buffer += marker;
      } else {
        flush();
        out.push({ kind: "code", text: codeText(s.slice(i + run, close)) });
      }
      i = close === -1 ? i + run : close + run;
      continue;
    }

    if (ch === "*" || ch === "_" || ch === "~") {
      const run = Math.min(runLength(s, i, ch), ch === "~" ? 2 : 3);
      const usable = ch === "~" ? run === 2 : ch === "*" || !isWord(s.charAt(i - 1));
      const marker = ch.repeat(run);
      const opens = usable && !dead.has(marker) && !isSpace(s.charAt(i + run));
      const close = opens ? findClose(s, i + run, ch, run) : -1;
      if (close !== -1) {
        flush();
        out.push(emphasis(ch, run, nested(s.slice(i + run, close))));
        i = close + run;
      } else {
        if (opens) dead.add(marker);
        // Give up one character only, so `**a*` can still read as `*` followed by emphasis.
        buffer += ch;
        i += 1;
      }
      continue;
    }

    if (ch === "[" || (ch === "!" && s.charAt(i + 1) === "[")) {
      const open = ch === "!" ? i + 1 : i;
      const link = dead.has("[") ? null : readLink(s, open);
      if (link === "unclosed") dead.add("[");
      if (link !== null && link !== "unclosed") {
        const href = safeHref(link.href);
        const label = s.slice(open + 1, link.labelEnd);
        const children = nested(label);
        flush();
        if (href === null) out.push(...children);
        else if (children.length === 0) out.push(linkTo(href, [{ kind: "text", text: href }]));
        else out.push(linkTo(href, children));
        i = link.end;
      } else {
        buffer += ch;
        i += 1;
      }
      continue;
    }

    if (ch === "<") {
      ANGLE_URL.lastIndex = i;
      const match = ANGLE_URL.exec(s);
      const href = match === null ? null : safeHref(match[1] ?? "");
      if (match !== null && href !== null) {
        flush();
        out.push(linkTo(href, [{ kind: "text", text: href }]));
        i += match[0].length;
      } else {
        buffer += ch;
        i += 1;
      }
      continue;
    }

    if (ch === "h" && s.startsWith("http", i) && !isWord(s.charAt(i - 1))) {
      BARE_URL.lastIndex = i;
      const match = BARE_URL.exec(s);
      const url = match === null ? "" : trimUrl(match[0]);
      const href = /^https?:\/\/[^/]/.test(url) ? safeHref(url) : null;
      if (href !== null) {
        flush();
        out.push(linkTo(href, [{ kind: "text", text: url }]));
        i += url.length;
        continue;
      }
    }

    buffer += ch;
    i += 1;
  }
  flush();
  return mergeText(out);
}

/** Joins neighbouring text nodes, which appear where a refused link was replaced by its label. */
function mergeText(nodes: InlineNode[]): InlineNode[] {
  const out: InlineNode[] = [];
  for (const node of nodes) {
    const last = out.at(-1);
    if (node.kind === "text" && last?.kind === "text") {
      out[out.length - 1] = { kind: "text", text: last.text + node.text };
    } else {
      out.push(node);
    }
  }
  return out;
}

function linkTo(href: string, children: InlineNode[]): InlineNode {
  return { kind: "link", href, children };
}

function emphasis(ch: string, run: number, children: InlineNode[]): InlineNode {
  if (ch === "~") return { kind: "strike", children };
  if (run === 1) return { kind: "em", children };
  if (run === 2) return { kind: "strong", children };
  return { kind: "strong", children: [{ kind: "em", children }] };
}

function isSpace(ch: string): boolean {
  return ch === "" || ch === " " || ch === "\t" || ch === "\n";
}

function isWord(ch: string): boolean {
  return ch !== "" && WORD.test(ch);
}

function runLength(s: string, from: number, ch: string): number {
  let n = 0;
  while (s.charAt(from + n) === ch) n += 1;
  return n;
}

/** Index of the next run of exactly `length` backticks at or after `from`, or -1. */
function findBackticks(s: string, from: number, length: number): number {
  let i = from;
  while (i < s.length) {
    if (s.charAt(i) !== "`") {
      i += 1;
      continue;
    }
    const run = runLength(s, i, "`");
    if (run === length) return i;
    i += run;
  }
  return -1;
}

function codeText(raw: string): string {
  const text = raw.replace(/\n/g, " ");
  const padded = text.startsWith(" ") && text.endsWith(" ") && text.trim() !== "";
  return padded ? text.slice(1, -1) : text;
}

/** Index where code spans and escapes starting at `i` end, or `i` when there is none. */
function skipLiteral(s: string, i: number): number {
  const ch = s.charAt(i);
  if (ch === "\\") return i + 2;
  if (ch === "`") {
    const run = runLength(s, i, "`");
    const close = findBackticks(s, i + run, run);
    return close === -1 ? i + run : close + run;
  }
  return i;
}

/** Index of the run of `ch` that closes emphasis opened just before `from`, or -1. */
function findClose(s: string, from: number, ch: string, length: number): number {
  let i = from;
  while (i < s.length) {
    const skipped = skipLiteral(s, i);
    if (skipped !== i) {
      i = skipped;
      continue;
    }
    if (s.charAt(i) !== ch) {
      i += 1;
      continue;
    }
    const run = runLength(s, i, ch);
    const closes = run === length && i > from && !isSpace(s.charAt(i - 1));
    if (closes && (ch !== "_" || !isWord(s.charAt(i + run)))) return i;
    i += run;
  }
  return -1;
}

interface LinkParts {
  labelEnd: number;
  href: string;
  end: number;
}

// A destination longer than this is not a link a person meant to write, and the limit keeps
// a run of `[a](` openers from each scanning the rest of the text.
const MAX_DESTINATION = 2000;

/**
 * Reads `[label](destination)` with its `[` at `open`. The label may hold one level of
 * brackets. "unclosed" means the rest of the text has no bracket at all, so no later `[` can
 * open a link either.
 */
function readLink(s: string, open: number): LinkParts | "unclosed" | null {
  let depth = 1;
  let labelEnd = -1;
  let sawBracket = false;
  let i = open + 1;
  while (i < s.length) {
    const skipped = skipLiteral(s, i);
    if (skipped !== i) {
      i = skipped;
      continue;
    }
    const ch = s.charAt(i);
    if (ch === "[") {
      sawBracket = true;
      depth += 1;
      if (depth > 2) return null;
    } else if (ch === "]") {
      sawBracket = true;
      depth -= 1;
      if (depth === 0) {
        labelEnd = i;
        break;
      }
    }
    i += 1;
  }
  if (labelEnd === -1) return sawBracket ? null : "unclosed";
  if (s.charAt(labelEnd + 1) !== "(") return null;

  let parens = 1;
  let j = labelEnd + 2;
  const limit = Math.min(s.length, j + MAX_DESTINATION);
  while (j < limit) {
    const ch = s.charAt(j);
    if (ch === "\n") return null;
    if (ch === "(") parens += 1;
    else if (ch === ")") {
      parens -= 1;
      if (parens === 0) break;
    }
    j += 1;
  }
  if (j >= limit) return null;

  let href = s.slice(labelEnd + 2, j).trim();
  if (href.startsWith("<") && href.endsWith(">")) href = href.slice(1, -1);
  else href = href.split(/\s/)[0] ?? "";
  return { labelEnd, href, end: j + 1 };
}

/** Drops sentence punctuation and an unbalanced closing bracket from the end of a bare URL. */
function trimUrl(raw: string): string {
  let url = raw;
  for (;;) {
    const last = url.charAt(url.length - 1);
    if (".,;:!?'\"*_~".includes(last) && last !== "") {
      url = url.slice(0, -1);
    } else if (last === ")" && count(url, ")") > count(url, "(")) {
      url = url.slice(0, -1);
    } else {
      return url;
    }
  }
}

function count(s: string, ch: string): number {
  let n = 0;
  for (let i = 0; i < s.length; i += 1) if (s.charAt(i) === ch) n += 1;
  return n;
}
