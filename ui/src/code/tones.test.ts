import { describe, expect, it } from "vitest";
import { languageOf, type Span, toneLines, toneText } from "./tones";

/** Spans as text, each toned one marked: {comment}, "value" as <value>, keyword as [keyword]. */
const marked = (spans: readonly Span[]): string =>
  spans
    .map(({ text, tone }) =>
      tone === "comment"
        ? `{${text}}`
        : tone === "value"
          ? `<${text}>`
          : tone === "keyword"
            ? `[${text}]`
            : text,
    )
    .join("");

const tone = (name: string, code: string): string[] =>
  toneLines(code.split("\n"), languageOf(name)).map(marked);

const joined = (lines: readonly Span[][]): string[] =>
  lines.map((spans) => spans.map((span) => span.text).join(""));

describe("languageOf", () => {
  it("knows a language by the name a fence gives it and by a file's ending", () => {
    expect(languageOf("python")).not.toBeNull();
    expect(languageOf("src/dates.py")).toBe(languageOf("python"));
    expect(languageOf("web/App.TSX")).toBe(languageOf("js"));
    expect(languageOf("pyproject.toml")).toBe(languageOf("toml"));
    expect(languageOf(".github/workflows/ci.yml")).toBe(languageOf("yaml"));
  });

  it("has none for a name it does not know, and for no name", () => {
    expect(languageOf("")).toBeNull();
    expect(languageOf("text")).toBeNull();
    expect(languageOf("Makefile")).toBeNull();
    expect(languageOf("notes/")).toBeNull();
  });
});

describe("toneLines", () => {
  it("leaves a text plain when its language is not known", () => {
    expect(toneLines(["if x: # 1", ""], null)).toEqual([
      [{ text: "if x: # 1", tone: null }],
      [{ text: "", tone: null }],
    ]);
  });

  it("tones Python: keywords, strings with their prefix, numbers and comments", () => {
    expect(
      tone(
        "py",
        [
          "def parse(text: str) -> date:  # day first",
          '    raise ValueError(f"not a date: {text!r}") from None',
          "    return date(2024, 12, 25) if text else x.is_valid",
        ].join("\n"),
      ),
    ).toEqual([
      "[def] parse(text: str) -> date:  {# day first}",
      '    [raise] ValueError(<f"not a date: {text!r}">) [from] [None]',
      "    [return] date(<2024>, <12>, <25>) [if] text [else] x.is_valid",
    ]);
  });

  it("keeps the tone of a string that runs over several lines", () => {
    expect(tone("py", 'x = """one\n# not a comment\ntwo""" + 1  # end')).toEqual([
      'x = <"""one>',
      "<# not a comment>",
      '<two"""> + <1>  {# end}',
    ]);
  });

  it("takes a word as a keyword only where the language reads it as one", () => {
    expect(tone("py", "match = re.match(p, s)\nmatch point:\n    case 1: pass")).toEqual([
      "match = re.match(p, s)",
      "[match] point:",
      "    [case] <1>: [pass]",
    ]);
    expect(tone("ts", 'import type { A } from "./a";\nconst type = a.default ?? of;')).toEqual([
      '[import] [type] { A } [from] <"./a">;',
      "[const] type = a.default ?? of;",
    ]);
  });

  it("tones JavaScript and TypeScript: both comments, strings and templates", () => {
    expect(
      tone("js", "const a = `x {b}\n  y`; /* one\n two */ let c = 'it\\'s'; // done\nreturn 0x1F;"),
    ).toEqual([
      "[const] a = <`x {b}>",
      "<  y`>; {/* one}",
      "{ two */} [let] c = <'it\\'s'>; {// done}",
      "[return] <0x1F>;",
    ]);
  });

  it("tones JSON: values, not keys", () => {
    expect(tone("json", '{ "name": "tree", "n": [1, true, null] } // note')).toEqual([
      '{ "name": <"tree">, "n": [<1>, [true], [null]] } {// note}',
    ]);
  });

  it("tones shell: a comment only at the start of a word, quotes over lines", () => {
    expect(
      tone("sh", 'for f in *.txt; do echo "$f #1\n$#" it\'s; done # all\nrm --for x-in-y'),
    ).toEqual([
      '[for] f [in] *.txt; [do] echo <"$f #1>',
      "<$#\"> it's; [done] {# all}",
      "rm --for x-in-y",
    ]);
  });

  it("tones TOML and YAML: table heads, strings, numbers and what is true or false", () => {
    expect(
      tone("toml", "[tool.ruff]  # lint\nline-length = 100\nfix = true\nname = 'a#b'"),
    ).toEqual(["[[tool.ruff]  # lint]", "line-length = <100>", "fix = [true]", "name = <'a#b'>"]);
    expect(
      tone("yaml", 'on: push # when\nname: Don\'t stop\nport: 8080\nok: true\ns: "a: b"'),
    ).toEqual([
      "on: push {# when}",
      "name: Don't stop",
      "port: <8080>",
      "ok: [true]",
      's: <"a: b">',
    ]);
  });

  it("tones Markdown: headings, code and comments, and nothing in its prose", () => {
    expect(
      tone(
        "md",
        "# Changelog 2\n\nFixed `parse_date` in 0.3.2.\n```py\nif x: pass\n```\n<!-- to\ndo --> end",
      ),
    ).toEqual([
      "[# Changelog 2]",
      "",
      "Fixed <`parse_date`> in 0.3.2.",
      "<```py>",
      "<if x: pass>",
      "<```>",
      "{<!-- to}",
      "{do -->} end",
    ]);
  });
});

describe("the scanner on text that is not valid code", () => {
  const hostile = [
    "",
    'x = "never closed',
    "y = 'nor this \\",
    '"""',
    "/* open",
    "`",
    "\\",
    "\\\\\\",
    "#",
    "'''''''",
    '"\\"\\"\\"',
    "[[[[",
    "```",
    "<!--",
    "\u0000\ud83d\ude00\ud83d ]]",
    "",
  ];
  const names = ["py", "ts", "json", "sh", "toml", "yaml", "md", "text"];

  it("gives back every character, whatever the language", () => {
    for (const name of names) {
      const language = languageOf(name);
      expect(joined(toneLines(hostile, language))).toEqual(hostile);
      const text = hostile.join("\n");
      expect(
        toneText(text, language)
          .map((span) => span.text)
          .join(""),
      ).toBe(text);
    }
  });

  it("ends a string that may not run over lines at the end of its line", () => {
    expect(tone("py", 'x = "never closed\ny = 1')).toEqual(['x = <"never closed>', "y = <1>"]);
    expect(tone("ts", "a = 'open\nb")).toEqual(["a = <'open>", "b"]);
  });

  it("leaves a very long line plain and goes on after it", () => {
    const long = `x = "${"a".repeat(5000)}`;
    const lines = toneLines(["# a", long, "y = 1"], languageOf("py"));
    expect(lines[1]).toEqual([{ text: long, tone: null }]);
    expect(marked(lines[2] ?? [])).toBe("y = <1>");
  });

  it("leaves a text plain that is too long to draw at once in tones", () => {
    const text = "x = 1\n".repeat(20_000);
    expect(toneText(text, languageOf("py"))).toEqual([{ text, tone: null }]);
  });
});

/** The processor time this process has used, in ms: the clock would count other processes too. */
function cpuMs(): number {
  const { user, system } = process.cpuUsage();
  return (user + system) / 1000;
}

describe("the scanner on long input", () => {
  // Each pass takes a few milliseconds. One that went back over its input would take seconds.
  const FAST_MS = 1500;

  it("tones a file of 5,000 lines in one pass", () => {
    const lines = Array.from({ length: 5000 }, (_, at) =>
      at % 50 === 0
        ? '    """A docstring that is opened and closed again.'
        : `    value_${at} = compute("item ${at}", ${at}) if ready else None  # step ${at}`,
    );
    const started = cpuMs();
    const toned = toneLines(lines, languageOf("py"));
    expect(cpuMs() - started).toBeLessThan(FAST_MS);
    expect(joined(toned)).toEqual(lines);
  }, 120_000);

  it("stays linear on lines made of nothing but openers", () => {
    const started = cpuMs();
    for (const piece of ['"', "'", "\\", "/*", "`", "#", "f", "1.", "[", '" :']) {
      const line = piece.repeat(1000).slice(0, 2000);
      for (const name of ["py", "ts", "json", "sh", "toml", "yaml", "md"]) {
        const lines = Array.from({ length: 10 }, () => line);
        expect(joined(toneLines(lines, languageOf(name)))).toEqual(lines);
      }
    }
    expect(cpuMs() - started).toBeLessThan(FAST_MS * 4);
  }, 120_000);
});
