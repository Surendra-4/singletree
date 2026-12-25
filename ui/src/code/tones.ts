// The tones of code: which stretches of a line are a comment, a string or a number, or a keyword,
// so that code reads in three greys and two weights. The scanner knows the languages an agent's
// work shows most and leaves any other text plain. It passes over each character once, takes
// text that is not valid code as it comes, and gives back every character it was given.

type Tone = "comment" | "value" | "keyword";

/** A stretch of a line. Without a tone it is set like the text around it. */
export interface Span {
  text: string;
  tone: Tone | null;
}

/** A string or a comment with an end of its own. */
interface Quote {
  open: string;
  close: string;
  tone: Tone;
  /** A backslash takes the next character with it. */
  escapes: boolean;
  /** It goes on over line ends until it closes. One that does not ends with its line. */
  lines: boolean;
}

/** What the scanner knows about a language. `languageOf` finds the one for a name or a path. */
export interface Language {
  /** What starts a comment that runs to the end of the line. */
  comments: readonly string[];
  /** Strings and block comments. An opener that begins like another comes before it. */
  quotes: readonly Quote[];
  keywords: ReadonlySet<string>;
  /** Words that are keywords only where another word or a bracket follows them. */
  soft: ReadonlySet<string>;
  numbers: boolean;
  /** Text stands unquoted, so a quote or a comment sign opens only at the start of a word. */
  bare: boolean;
  /** Letters that may stand right before a string's quote. */
  prefixes: RegExp | null;
  /** A string that a colon follows is a key, which is plain. */
  keys: boolean;
  /** A line in square brackets heads a table. */
  tables: boolean;
}

const quote = (
  open: string,
  tone: Tone,
  escapes: boolean,
  lines: boolean,
  close = open,
): Quote => ({
  open,
  close,
  tone,
  escapes,
  lines,
});

const words = (list: string): ReadonlySet<string> => new Set(list.split(" "));
const NONE: ReadonlySet<string> = new Set();

const BASE: Language = {
  comments: [],
  quotes: [],
  keywords: NONE,
  soft: NONE,
  numbers: true,
  bare: false,
  prefixes: null,
  keys: false,
  tables: false,
};

const BLOCK_COMMENT = quote("/*", "comment", false, true, "*/");
const DOUBLE = quote('"', "value", true, false);
const SINGLE = quote("'", "value", true, false);

const PYTHON: Language = {
  ...BASE,
  comments: ["#"],
  quotes: [quote('"""', "value", true, true), quote("'''", "value", true, true), DOUBLE, SINGLE],
  keywords: words(
    "False None True and as assert async await break class continue def del elif else except " +
      "finally for from global if import in is lambda nonlocal not or pass raise return try " +
      "while with yield",
  ),
  soft: words("match case type"),
  prefixes: /^[bfru]{1,2}$/i,
};

const SCRIPT: Language = {
  ...BASE,
  comments: ["//"],
  quotes: [BLOCK_COMMENT, DOUBLE, SINGLE, quote("`", "value", true, true)],
  keywords: words(
    "await break case catch class const continue debugger default delete do else enum export " +
      "extends false finally for function if implements import in instanceof interface let new " +
      "null private protected public return super switch this throw true try typeof undefined " +
      "var void while with yield",
  ),
  soft: words(
    "abstract as async declare from get infer is keyof namespace of override readonly satisfies " +
      "set static type",
  ),
};

const JSON_TEXT: Language = {
  ...BASE,
  comments: ["//"],
  quotes: [BLOCK_COMMENT, DOUBLE],
  keywords: words("true false null"),
  keys: true,
};

const SHELL: Language = {
  ...BASE,
  comments: ["#"],
  quotes: [quote('"', "value", true, true), quote("'", "value", false, true)],
  keywords: words("case do done elif else esac fi for function if in then until while"),
  bare: true,
};

const TOML: Language = {
  ...BASE,
  comments: ["#"],
  quotes: [
    quote('"""', "value", true, true),
    quote("'''", "value", false, true),
    DOUBLE,
    quote("'", "value", false, false),
  ],
  keywords: words("true false"),
  tables: true,
};

const YAML: Language = {
  ...BASE,
  comments: ["#"],
  quotes: [DOUBLE, quote("'", "value", false, false)],
  keywords: words("true false null"),
  bare: true,
};

const CODE_SPAN = quote("`", "value", false, false);
const MARKDOWN: Language = {
  ...BASE,
  quotes: [quote("<!--", "comment", false, true, "-->"), CODE_SPAN],
  numbers: false,
};

const LANGUAGES = new Map<string, Language>();
for (const [language, names] of [
  [PYTHON, "py pyi python python3"],
  [SCRIPT, "js jsx mjs cjs javascript ts tsx mts cts typescript"],
  [JSON_TEXT, "json jsonc"],
  [SHELL, "sh bash zsh shell"],
  [TOML, "toml"],
  [YAML, "yaml yml"],
  [MARKDOWN, "md markdown"],
] as const) {
  for (const name of names.split(" ")) LANGUAGES.set(name, language);
}

/**
 * The language of a block of code, from the name its fence gives or from the path of its file.
 * Null for one the scanner does not know: that text stays plain.
 */
export function languageOf(nameOrPath: string): Language | null {
  const name = nameOrPath.slice(nameOrPath.lastIndexOf("/") + 1).toLowerCase();
  return LANGUAGES.get(name.slice(name.lastIndexOf(".") + 1)) ?? null;
}

/** A line longer than this stays plain: it is data, and thousands of spans would only cost. */
const MAX_LINE = 2000;
/** A text longer than this stays plain where all of it is drawn at once. */
const MAX_TEXT = 60_000;

const WORD = /[A-Za-z_$][\w$]*/y;
const NUMBER = /\d[\w.]*/y;
const KEY = /\s*:/y;
const OPERAND = /\s+[\w$"'`{([*]/y;
const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const HEADING = /^ {0,3}#{1,6}(?:\s|$)/;
const TABLE = /^\s*\[\[?[^[\]]*\]\]?\s*(?:#.*)?$/;
/** A word right after one of these is part of a name, a flag or a path. */
const JOINED_BEFORE = ".-/";
const SPACE = /\s/;
const WORD_CHAR = /\w/;

const matchEnd = (pattern: RegExp, line: string, at: number): number => {
  pattern.lastIndex = at;
  return pattern.test(line) ? pattern.lastIndex : -1;
};

/** Where the quote that is open at `from` ends, past its closing mark. -1 if not in this line. */
function closeOf(line: string, from: number, { close, escapes }: Quote): number {
  if (!escapes) {
    const found = line.indexOf(close, from);
    return found === -1 ? -1 : found + close.length;
  }
  for (let at = from; at < line.length; at += 1) {
    if (line[at] === "\\") at += 1;
    else if (line.startsWith(close, at)) return at + close.length;
  }
  return -1;
}

/**
 * Tone one line into `out`. `open` is the string or comment the line begins inside. Returns the
 * one it ends inside, or null.
 */
function scan(line: string, language: Language, open: Quote | null, out: Span[]): Quote | null {
  let done = 0;
  const put = (from: number, to: number, tone: Tone): void => {
    if (from > done) out.push({ text: line.slice(done, from), tone: null });
    out.push({ text: line.slice(from, to), tone });
    done = to;
  };

  let at = 0;
  if (open !== null) {
    at = closeOf(line, 0, open);
    if (at === -1) {
      put(0, line.length, open.tone);
      return open;
    }
    put(0, at, open.tone);
  }

  while (at < line.length) {
    const before = line.charAt(at - 1);
    if (line[at] === "\\") {
      at += 2;
      continue;
    }
    const comment = language.comments.some((sign) => line.startsWith(sign, at));
    if (comment && (!language.bare || before === "" || SPACE.test(before))) {
      put(at, line.length, "comment");
      return null;
    }

    // A word is a keyword, a name, or the letters before a string's quote.
    const from = at;
    const wordEnd = matchEnd(WORD, line, at);
    if (wordEnd !== -1) {
      const word = line.slice(at, wordEnd);
      at = wordEnd;
      const next = line.charAt(at);
      if (!language.prefixes?.test(word) || (next !== '"' && next !== "'")) {
        const hard = language.keywords.has(word);
        const soft = !hard && language.soft.has(word) && matchEnd(OPERAND, line, at) !== -1;
        const joined = (before !== "" && JOINED_BEFORE.includes(before)) || next === "-";
        if ((hard || soft) && !joined) put(from, at, "keyword");
        continue;
      }
    }

    const opens = !language.bare || !WORD_CHAR.test(before);
    const mark = opens ? language.quotes.find((each) => line.startsWith(each.open, at)) : undefined;
    if (mark !== undefined) {
      const end = closeOf(line, at + mark.open.length, mark);
      if (end === -1) {
        put(from, line.length, mark.tone);
        return mark.lines ? mark : null;
      }
      if (!language.keys || matchEnd(KEY, line, end) === -1) put(from, end, mark.tone);
      at = end;
      continue;
    }

    const numberEnd = language.numbers && before !== "." ? matchEnd(NUMBER, line, at) : -1;
    if (numberEnd !== -1) put(at, numberEnd, "value");
    at = numberEnd === -1 ? at + 1 : numberEnd;
  }
  if (done < line.length) out.push({ text: line.slice(done), tone: null });
  return null;
}

/** Markdown's own lines: a fence and what it holds, and a heading. Other lines are scanned. */
function scanMarkdown(line: string, open: Quote | null, out: Span[]): Quote | null {
  // Of Markdown's quotes only a fence holds a value over line ends.
  if (open !== null && open.tone === "value") {
    out.push({ text: line, tone: "value" });
    return line.trimStart().startsWith(open.close) ? null : open;
  }
  const fence = open === null ? FENCE.exec(line)?.[1] : undefined;
  if (fence !== undefined) {
    out.push({ text: line, tone: "value" });
    return quote(fence, "value", false, true);
  }
  if (open === null && HEADING.test(line)) {
    out.push({ text: line, tone: "keyword" });
    return null;
  }
  return scan(line, MARKDOWN, open, out);
}

/**
 * The spans of each line. Those of a line join back to the line. A string or a comment that
 * runs over several lines keeps its tone on each of them.
 */
export function toneLines(lines: readonly string[], language: Language | null): Span[][] {
  let open: Quote | null = null;
  return lines.map((line) => {
    const spans: Span[] = [];
    if (language === null || line.length > MAX_LINE) {
      spans.push({ text: line, tone: null });
    } else if (language === MARKDOWN) {
      open = scanMarkdown(line, open, spans);
    } else if (open === null && language.tables && TABLE.test(line)) {
      spans.push({ text: line, tone: "keyword" });
    } else {
      open = scan(line, language, open, spans);
    }
    return spans;
  });
}

/** A whole text as one run of spans, its line ends among them. They join back to the text. */
export function toneText(text: string, language: Language | null): Span[] {
  if (language === null || text.length > MAX_TEXT) return [{ text, tone: null }];
  const spans: Span[] = [];
  for (const [at, line] of toneLines(text.split("\n"), language).entries()) {
    if (at > 0) spans.push({ text: "\n", tone: null });
    spans.push(...line);
  }
  return spans;
}
