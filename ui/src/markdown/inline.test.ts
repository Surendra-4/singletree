import { describe, expect, it } from "vitest";
import { type InlineNode, parseInline, safeHref } from "./inline";

const text = (value: string): InlineNode => ({ kind: "text", text: value });
const link = (href: string, label = href): InlineNode => ({
  kind: "link",
  href,
  children: [text(label)],
});

/** The visible text of a node list, used where only "nothing became a link" matters. */
function plain(nodes: InlineNode[]): string {
  return nodes
    .map((node) => {
      if (node.kind === "text" || node.kind === "code") return node.text;
      if (node.kind === "br") return "\n";
      return plain(node.children);
    })
    .join("");
}

function kinds(nodes: InlineNode[]): string[] {
  return nodes.flatMap((node) =>
    "children" in node ? [node.kind, ...kinds(node.children)] : [node.kind],
  );
}

describe("parseInline formatting", () => {
  it("returns plain text unchanged", () => {
    expect(parseInline("just words")).toEqual([text("just words")]);
    expect(parseInline("")).toEqual([]);
  });

  it("reads code spans, including ones that contain backticks and markers", () => {
    expect(parseInline("use `a*b*c` and `` x`y ``")).toEqual([
      text("use "),
      { kind: "code", text: "a*b*c" },
      text(" and "),
      { kind: "code", text: "x`y" },
    ]);
  });

  it("reads strong, emphasis, both and strike", () => {
    expect(parseInline("**b** *e* _u_ __s__ ***be*** ~~gone~~")).toEqual([
      { kind: "strong", children: [text("b")] },
      text(" "),
      { kind: "em", children: [text("e")] },
      text(" "),
      { kind: "em", children: [text("u")] },
      text(" "),
      { kind: "strong", children: [text("s")] },
      text(" "),
      { kind: "strong", children: [{ kind: "em", children: [text("be")] }] },
      text(" "),
      { kind: "strike", children: [text("gone")] },
    ]);
  });

  it("nests emphasis inside strong and the other way round", () => {
    expect(parseInline("**a *b* c**")).toEqual([
      { kind: "strong", children: [text("a "), { kind: "em", children: [text("b")] }, text(" c")] },
    ]);
    expect(parseInline("*a **b** c*")).toEqual([
      { kind: "em", children: [text("a "), { kind: "strong", children: [text("b")] }, text(" c")] },
    ]);
  });

  it("leaves underscores inside words and spaced asterisks alone", () => {
    expect(parseInline("snake_case_name and 2 * 3 * 4")).toEqual([
      text("snake_case_name and 2 * 3 * 4"),
    ]);
  });

  it("keeps unclosed markers as literal text", () => {
    for (const source of ["**bold", "*em", "`code", "~~gone", "[label", "[label](x", "a ** b"]) {
      expect(parseInline(source)).toEqual([text(source)]);
    }
    expect(parseInline("**a*")).toEqual([text("*"), { kind: "em", children: [text("a")] }]);
    expect(parseInline("[label](http://x")).toEqual([text("[label]("), link("http://x")]);
  });

  it("honours backslash escapes", () => {
    expect(parseInline("\\*not em\\* and \\[x\\](y) \\n")).toEqual([
      text("*not em* and [x](y) \\n"),
    ]);
  });

  it("turns every newline into a line break", () => {
    expect(parseInline("one  \ntwo\\\nthree\nfour")).toEqual([
      text("one"),
      { kind: "br" },
      text("two"),
      { kind: "br" },
      text("three"),
      { kind: "br" },
      text("four"),
    ]);
  });

  it("keeps raw HTML as text", () => {
    const source = '<b>bold</b> <img src=x onerror="alert(1)"> <script>x</script>';
    expect(parseInline(source)).toEqual([text(source)]);
  });
});

describe("parseInline links", () => {
  it("links http, https and mailto destinations", () => {
    expect(parseInline("[docs](https://example.com/a_b) [m](mailto:a@b.co)")).toEqual([
      link("https://example.com/a_b", "docs"),
      text(" "),
      link("mailto:a@b.co", "m"),
    ]);
    expect(parseInline('[t](http://example.com "title")')).toEqual([
      link("http://example.com", "t"),
    ]);
  });

  it("allows one level of brackets in a label and still links after a stray bracket", () => {
    expect(parseInline("[[1]](https://example.com/ref)")).toEqual([
      link("https://example.com/ref", "[1]"),
    ]);
    expect(parseInline("rows[0 then [docs](https://example.com)")).toEqual([
      text("rows[0 then "),
      link("https://example.com", "docs"),
    ]);
  });

  it("formats the label of a link", () => {
    expect(parseInline("[**bold** `x`](https://example.com)")).toEqual([
      {
        kind: "link",
        href: "https://example.com",
        children: [
          { kind: "strong", children: [text("bold")] },
          text(" "),
          { kind: "code", text: "x" },
        ],
      },
    ]);
  });

  it.each([
    "[x](javascript:alert(1))",
    "[x](JaVaScRiPt:alert(1))",
    "[x]( javascript:alert(1) )",
    "[x](data:text/html,<script>alert(1)</script>)",
    "[x](vbscript:msgbox)",
    "[x](file:///etc/passwd)",
    "[x](/relative/path)",
    "[x](./README.md)",
    "[x](#anchor)",
    "[x](//example.com)",
    "[x](http:example.com)",
    "[x](https://)",
    "[x]()",
    "![x](javascript:alert(1))",
    "<javascript:alert(1)>",
  ])("refuses to link %s", (source) => {
    const nodes = parseInline(source);
    expect(kinds(nodes)).not.toContain("link");
    expect(plain(nodes)).not.toBe("");
  });

  it("shows only the label of a refused link", () => {
    expect(parseInline("see [the file](./README.md) now")).toEqual([text("see the file now")]);
  });

  it("links an image to its source and never embeds it", () => {
    expect(parseInline("![diagram](https://example.com/d.png)")).toEqual([
      link("https://example.com/d.png", "diagram"),
    ]);
    expect(parseInline("![](https://example.com/d.png)")).toEqual([
      link("https://example.com/d.png"),
    ]);
  });

  it("autolinks bare and bracketed URLs without their trailing punctuation", () => {
    expect(parseInline("see https://example.com/a?b=1, then (http://x.org/y_(z)).")).toEqual([
      text("see "),
      link("https://example.com/a?b=1"),
      text(", then ("),
      link("http://x.org/y_(z)"),
      text(")."),
    ]);
    expect(parseInline("<https://example.com> <mailto:a@b.co>")).toEqual([
      link("https://example.com"),
      text(" "),
      link("mailto:a@b.co"),
    ]);
  });

  it("does not autolink inside a word or without a host", () => {
    expect(parseInline("xhttp://example.com http:// https://")).toEqual([
      text("xhttp://example.com http:// https://"),
    ]);
  });
});

describe("safeHref", () => {
  it("accepts only the three schemes and rejects control characters", () => {
    expect(safeHref(" https://example.com ")).toBe("https://example.com");
    expect(safeHref("HTTP://EXAMPLE.COM")).toBe("HTTP://EXAMPLE.COM");
    expect(safeHref("mailto:a@b.co")).toBe("mailto:a@b.co");
    expect(safeHref("java\u0001script:alert(1)")).toBeNull();
    expect(safeHref("https://exa\u0001mple.com")).toBeNull();
    expect(safeHref("https://example.com/a b")).toBeNull();
    expect(safeHref("ftp://example.com")).toBeNull();
    expect(safeHref("")).toBeNull();
  });
});

/**
 * The processor time this process has used, in ms. The clock would also count the time other
 * processes had the machine, which on a busy one is most of it.
 */
function cpuMs(): number {
  const { user, system } = process.cpuUsage();
  return (user + system) / 1000;
}

/**
 * What the passes below may cost. They take about two seconds. A parser that went back over
 * its input for every marker would take minutes, so the bound has room for a slow machine.
 */
const FAST_MS = 8000;
/** How long the clock may run meanwhile, where the test runner would stop at five seconds. */
const PATIENCE_MS = 120_000;

describe("parseInline on hostile input", () => {
  it(
    "stays fast on long runs of unclosed markers and leaves them as text",
    () => {
      const started = cpuMs();
      for (const piece of ["*a ", "**a ", "_a ", "[a ", "~~a ", "[a](", "![", "<h", "[[a ", "\\"]) {
        const source = piece.repeat(20000);
        expect(plain(parseInline(source))).toBe(source.replace(/\\\\/g, "\\"));
      }
      expect(cpuMs() - started).toBeLessThan(FAST_MS);
    },
    PATIENCE_MS,
  );

  it(
    "stays fast on long runs that mix openers with code spans and links",
    () => {
      const started = cpuMs();
      for (const piece of [
        "`a ",
        "[` ",
        "*a `b ",
        "[x] [",
        "[a](b ",
        "`` ` ",
        "http://",
        "*[_`~<",
      ]) {
        expect(() => parseInline(piece.repeat(20000))).not.toThrow();
      }
      expect(cpuMs() - started).toBeLessThan(FAST_MS);
    },
    PATIENCE_MS,
  );

  it("stops nesting at a fixed depth", () => {
    const depth = 500;
    const source = `${"*a **b ".repeat(depth)}x${" b** a*".repeat(depth)}`;
    expect(() => parseInline(source)).not.toThrow();
    expect(plain(parseInline(source))).toContain("x");
  });
});
