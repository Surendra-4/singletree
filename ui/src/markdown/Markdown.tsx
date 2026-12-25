import {
  createElement,
  type HTMLAttributes,
  memo,
  type ReactElement,
  type ReactNode,
  useRef,
} from "react";
import { CopyButton } from "../components/thread/CopyButton";
import { type Block, type ListBlock, type ParsedMarkdown, parseMarkdown } from "./blocks";
import { type InlineNode, parseInline } from "./inline";

type Props =
  | (HTMLAttributes<HTMLElement> & { href?: string; target?: string; rel?: string; start?: number })
  | null;

// Children are passed as arguments, not as an array, because their order is fixed by the
// text: React then needs no keys for them.
function el(tag: string, props: Props, children: ReactNode[]): ReactElement {
  return createElement(tag, props, ...children);
}

function inlineNode(node: InlineNode): ReactNode {
  switch (node.kind) {
    case "text":
      return node.text;
    case "code":
      return el("code", null, [node.text]);
    case "strong":
      return el("strong", null, inline(node.children));
    case "em":
      return el("em", null, inline(node.children));
    case "strike":
      return el("del", null, inline(node.children));
    case "link":
      return el(
        "a",
        { href: node.href, target: "_blank", rel: "noreferrer noopener" },
        inline(node.children),
      );
    case "br":
      return el("br", null, []);
  }
}

function inline(nodes: InlineNode[]): ReactNode[] {
  return nodes.map(inlineNode);
}

function text(source: string): ReactNode[] {
  return inline(parseInline(source));
}

function list(block: ListBlock): ReactElement {
  const items = block.items.map((item) =>
    el("li", null, [...text(item.text), ...item.children.map(list)]),
  );
  if (!block.ordered) return el("ul", null, items);
  return el("ol", block.start === 1 ? null : { start: block.start }, items);
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  return (
    <figure className="code">
      <figcaption className="code-head">
        <span>{lang === "" ? "text" : lang}</span>
        <CopyButton text={code} label="Copy code" />
      </figcaption>
      <pre>
        <code>{code}</code>
      </pre>
    </figure>
  );
}

const HEADING_TAG = { 1: "h3", 2: "h4", 3: "h5", 4: "h6", 5: "h6", 6: "h6" } as const;

function render(block: Block): ReactElement {
  switch (block.kind) {
    case "paragraph":
      return el("p", null, text(block.text));
    case "heading":
      return el(HEADING_TAG[block.level], null, text(block.text));
    case "code":
      return <CodeBlock lang={block.lang} code={block.text} />;
    case "list":
      return list(block);
    case "quote":
      return el(
        "blockquote",
        null,
        block.text.split(/\n\s*\n/).map((part) => el("p", null, text(part))),
      );
    case "rule":
      return <hr />;
    case "table": {
      const cell = (tag: "th" | "td", source: string, column: number): ReactElement => {
        const align = block.align[column] ?? null;
        return el(tag, align === null ? null : { style: { textAlign: align } }, text(source));
      };
      const head = el(
        "tr",
        null,
        block.header.map((source, column) => cell("th", source, column)),
      );
      const rows = block.rows.map((row) =>
        el(
          "tr",
          null,
          row.map((source, column) => cell("td", source, column)),
        ),
      );
      return (
        <div className="md-table">
          <table>
            <thead>{head}</thead>
            {el("tbody", null, rows)}
          </table>
        </div>
      );
    }
  }
}

// A span that did not change between two parses is the same object, so this memo is what
// keeps finished blocks out of the render while the last one streams.
const BlockView = memo(function BlockView({ block }: { block: Block }) {
  return render(block);
});

export const Markdown = memo(function Markdown({ source }: { source: string }) {
  // The previous parse is only a cache: `parseMarkdown` is correct for any `previous`, so a
  // render React throws away cannot leave this in a wrong state.
  const cache = useRef<ParsedMarkdown | undefined>(undefined);
  const parsed = parseMarkdown(source, cache.current);
  cache.current = parsed;
  return (
    <div className="md">
      {parsed.spans.map((span) => (
        <BlockView key={span.key} block={span.block} />
      ))}
    </div>
  );
});
