import { describe, expect, it } from "vitest";
import { type Block, type ParsedMarkdown, parseMarkdown } from "./blocks";

function blocks(source: string): Block[] {
  return parseMarkdown(source).spans.map((span) => span.block);
}

/**
 * Feeds `source` one character at a time and checks, at every step, that the incremental
 * parse equals a parse from scratch and that every span but the last was reused as is.
 */
function streamAndCheck(source: string): ParsedMarkdown {
  let previous = parseMarkdown("");
  for (let length = 1; length <= source.length; length += 1) {
    const prefix = source.slice(0, length);
    const next = parseMarkdown(prefix, previous);
    const scratch = parseMarkdown(prefix);
    if (JSON.stringify(next.spans) !== JSON.stringify(scratch.spans)) {
      expect(next.spans, `after ${JSON.stringify(prefix)}`).toEqual(scratch.spans);
    }
    for (let i = 0; i < previous.spans.length - 1; i += 1) {
      if (next.spans[i] !== previous.spans[i]) {
        expect.fail(`span ${i} was rebuilt after ${JSON.stringify(prefix)}`);
      }
    }
    previous = next;
  }
  return previous;
}

const DOCUMENT = `# Fixing the date parser

The test fails because \`parse_date\` reads the month first.
It should read the day first for this locale.

## What I changed

1. Read the failing test
2. Edit \`dates.py\`
   - swap the two groups
   - keep the fallback
3. Run the tests again

- [x] done
- [ ] left

\`\`\`python
def parse_date(text):
    # not a heading
    - not a list
    return text.split("/")
\`\`\`

> The harness restarted while this ran.
> Its effect is unknown.

Results:
| test | before | after |
|:-----|:------:|------:|
| test_iso | pass | pass |
| test_local | fail | pass |

---

~~~
still open`;

describe("parseMarkdown block kinds", () => {
  it("reads paragraphs separated by blank lines", () => {
    expect(blocks("one\ntwo\n\nthree")).toEqual([
      { kind: "paragraph", text: "one\ntwo" },
      { kind: "paragraph", text: "three" },
    ]);
  });

  it("reads headings of every level and drops closing hashes", () => {
    expect(blocks("# a\n###### f ##\n####### seven")).toEqual([
      { kind: "heading", level: 1, text: "a" },
      { kind: "heading", level: 6, text: "f" },
      { kind: "paragraph", text: "####### seven" },
    ]);
    expect(blocks("#hashtag")).toEqual([{ kind: "paragraph", text: "#hashtag" }]);
  });

  it("reads a closed fence with its language", () => {
    expect(blocks("```ts title=x\nconst a = 1;\n\nconst b = 2;\n```\nafter")).toEqual([
      { kind: "code", lang: "ts", text: "const a = 1;\n\nconst b = 2;", closed: true },
      { kind: "paragraph", text: "after" },
    ]);
  });

  it("keeps an unterminated fence open to the end", () => {
    expect(blocks("```\n# not a heading\n- not a list")).toEqual([
      { kind: "code", lang: "", text: "# not a heading\n- not a list", closed: false },
    ]);
  });

  it("does not close a fence on a shorter or different marker", () => {
    expect(blocks("````md\n```js\nx\n```\n~~~~\n````")).toEqual([
      { kind: "code", lang: "md", text: "```js\nx\n```\n~~~~", closed: true },
    ]);
  });

  it("removes the fence's own indentation from the code", () => {
    expect(blocks("  ```\n  a\n    b\n  ```")).toEqual([
      { kind: "code", lang: "", text: "a\n  b", closed: true },
    ]);
  });

  it("reads unordered and ordered lists", () => {
    expect(blocks("- a\n- b\n\n3. c\n4) d")).toEqual([
      {
        kind: "list",
        ordered: false,
        start: 1,
        items: [
          { text: "a", children: [] },
          { text: "b", children: [] },
        ],
      },
      {
        kind: "list",
        ordered: true,
        start: 3,
        items: [
          { text: "c", children: [] },
          { text: "d", children: [] },
        ],
      },
    ]);
  });

  it("nests lists by indentation and joins continuation lines", () => {
    expect(blocks("1. first\n   - inner\n     more\n   - other\n2. second")).toEqual([
      {
        kind: "list",
        ordered: true,
        start: 1,
        items: [
          {
            text: "first",
            children: [
              {
                kind: "list",
                ordered: false,
                start: 1,
                items: [
                  { text: "inner\nmore", children: [] },
                  { text: "other", children: [] },
                ],
              },
            ],
          },
          { text: "second", children: [] },
        ],
      },
    ]);
  });

  it("starts a new list when the marker kind changes at the top level", () => {
    const result = blocks("- a\n1. b");
    expect(result.map((block) => block.kind)).toEqual(["list", "list"]);
  });

  it("lets a list interrupt a paragraph", () => {
    expect(blocks("Steps:\n- one")).toEqual([
      { kind: "paragraph", text: "Steps:" },
      { kind: "list", ordered: false, start: 1, items: [{ text: "one", children: [] }] },
    ]);
  });

  it("reads a quote and strips its markers", () => {
    expect(blocks("> a\n>b\n>\n> c\nd")).toEqual([
      { kind: "quote", text: "a\nb\n\nc" },
      { kind: "paragraph", text: "d" },
    ]);
  });

  it("reads rules only at the start of a block", () => {
    expect(blocks("---\n\n* * *\n\n___")).toEqual([
      { kind: "rule" },
      { kind: "rule" },
      { kind: "rule" },
    ]);
    expect(blocks("text\n---")).toEqual([{ kind: "paragraph", text: "text\n---" }]);
  });

  it("reads a table with alignment, escaped pipes and ragged rows", () => {
    expect(blocks("| a | b | c |\n|:--|:-:|--:|\n| 1 | x \\| y |\n| 1 | 2 | 3 | 4 |")).toEqual([
      {
        kind: "table",
        header: ["a", "b", "c"],
        align: ["left", "center", "right"],
        rows: [
          ["1", "x | y", ""],
          ["1", "2", "3"],
        ],
      },
    ]);
  });

  it("splits a table off the paragraph above it", () => {
    expect(blocks("Results:\na | b\n---|---\n1 | 2\n")).toEqual([
      { kind: "paragraph", text: "Results:" },
      { kind: "table", header: ["a", "b"], align: [null, null], rows: [["1", "2"]] },
    ]);
  });

  it("leaves pipes alone when the delimiter row does not match", () => {
    expect(blocks("a | b\n---\nc")).toEqual([{ kind: "paragraph", text: "a | b\n---\nc" }]);
  });

  it("gives every span its offsets and a key that is its start", () => {
    const source = "one\n\n\n## two\n";
    const { spans } = parseMarkdown(source);
    expect(spans.map((span) => source.slice(span.start, span.end))).toEqual(["one", "## two"]);
    expect(spans.map((span) => span.key)).toEqual(["0", "6"]);
  });
});

describe("parseMarkdown while streaming", () => {
  it("matches a parse from scratch at every character and reuses finished spans", () => {
    const final = streamAndCheck(DOCUMENT);
    expect(final.spans.map((span) => span.block.kind)).toEqual([
      "heading",
      "paragraph",
      "heading",
      "list",
      "list",
      "code",
      "quote",
      "paragraph",
      "table",
      "rule",
      "code",
    ]);
    expect(final.spans.at(-1)?.block).toEqual({
      kind: "code",
      lang: "",
      text: "still open",
      closed: false,
    });
  });

  it("holds for Windows line endings", () => {
    streamAndCheck(DOCUMENT.replace(/\n/g, "\r\n"));
  });

  it("holds for generated documents made of block openers", () => {
    const pieces = [
      "text",
      " ",
      "\n",
      "\n\n",
      "# ",
      "#",
      "- ",
      "-",
      "---",
      "* ",
      "1. ",
      "2) ",
      "> ",
      ">",
      "```",
      "~~~",
      "|",
      " | ",
      "|---|---|",
      "--|--",
      ":-:",
      "  ",
      "    ",
      "\t",
      "\r\n",
      "a | b",
      "_",
    ];
    // A small fixed generator, so a failure can be reproduced.
    let seed = 20261225;
    const random = (): number => {
      seed = (seed * 1664525 + 1013904223) % 4294967296;
      return seed / 4294967296;
    };
    for (let round = 0; round < 400; round += 1) {
      let source = "";
      const length = 5 + Math.floor(random() * 40);
      for (let k = 0; k < length; k += 1) {
        source += pieces[Math.floor(random() * pieces.length)] ?? "";
      }
      streamAndCheck(source);
    }
  });

  it("settles a half-written heading, list and table to the right block", () => {
    const steps = [
      "#",
      "# ",
      "# T",
      "# T\n-",
      "# T\n- ",
      "# T\n- x\n\na | b\n--",
      "# T\n- x\n\na | b\n--|--",
    ];
    let parsed = parseMarkdown("");
    const kinds: string[][] = [];
    for (const step of steps) {
      parsed = parseMarkdown(step, parsed);
      kinds.push(parsed.spans.map((span) => span.block.kind));
    }
    expect(kinds).toEqual([
      ["paragraph"],
      ["heading"],
      ["heading"],
      ["heading", "paragraph"],
      ["heading", "list"],
      ["heading", "list", "paragraph"],
      ["heading", "list", "table"],
    ]);
  });

  it("returns the same object for the same source and starts over for unrelated text", () => {
    const first = parseMarkdown("alpha\n\nbeta");
    expect(parseMarkdown("alpha\n\nbeta", first)).toBe(first);
    const other = parseMarkdown("gamma", first);
    expect(other.spans).toEqual(parseMarkdown("gamma").spans);
  });
});

describe("parseMarkdown on nasty input", () => {
  it.each([
    "",
    "\n\n\n",
    "   ",
    "\r",
    "|",
    "|\n|",
    "|-|\n|-|\n|-|",
    "- \n- \n-",
    "1.\n2.",
    ">",
    ">>>> deep",
    "```",
    "```\n```\n```",
    "#\n##\n###",
    "\t- tab\n\t\t- deeper",
    "- a\n          - far\n - back",
    "<script>alert(1)</script>",
    "\u0000\u0001\u2028",
  ])("does not throw on %j", (source) => {
    expect(() => streamAndCheck(source)).not.toThrow();
  });

  it("keeps raw HTML as paragraph text", () => {
    expect(blocks("<img src=x onerror=alert(1)>")).toEqual([
      { kind: "paragraph", text: "<img src=x onerror=alert(1)>" },
    ]);
  });

  it("parses a long document in time that grows with its length", () => {
    const source = `${"A paragraph of text.\n\n- item\n- item\n\n".repeat(5000)}tail`;
    const started = performance.now();
    const parsed = parseMarkdown(source);
    const grown = parseMarkdown(`${source} more`, parsed);
    expect(performance.now() - started).toBeLessThan(2000);
    expect(grown.spans.length).toBe(parsed.spans.length);
    expect(grown.spans[0]).toBe(parsed.spans[0]);
  });
});
