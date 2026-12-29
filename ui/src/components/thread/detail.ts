// What an opened tool call shows: what the call was about, the change it made as a diff, and
// the output there is to read. Read from the call's arguments and result, never shown as JSON.

import type { JsonValue } from "../../api/types";
import { type DiffLine, diffLines } from "../../diff/lines";
import { summarizeTool } from "../../format";
import { safeHref } from "../../markdown/inline";
import type { ChangedFile, Changes } from "../../state/thread";
import type { ToolItem } from "../../state/transcript";
import type { FileStat } from "../../state/workspace";

export interface CallDetail {
  /** What the call is about: the command, the path, the pattern. */
  head: string;
  /** What narrows it: a range of lines, where a search looked. */
  aside: string;
  /** The change a write or an edit makes. Null for a call that changes nothing. */
  lines: DiffLine[] | null;
  /** How many lines of a long change are left out of `lines`. */
  cut: number;
  output: string;
  /** Where `head` leads when it is a web address that can be a link. */
  href?: string;
  /** It is prose, a page or a note, whose lines are broken to fit. */
  wrap?: boolean;
}

/** How many lines of a change an opened call shows. The files panel has the whole file. */
const MAX_LINES = 200;

const text = (value: JsonValue | undefined): string => (typeof value === "string" ? value : "");

/** The arguments of a call whose tool the interface does not know, one to a line. */
export const argumentLines = (args: Record<string, JsonValue>): string[] =>
  Object.entries(args).map(
    ([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`,
  );

function change(before: string, after: string): Pick<CallDetail, "lines" | "cut"> {
  const lines = diffLines(before, after);
  return { lines: lines.slice(0, MAX_LINES), cut: Math.max(0, lines.length - MAX_LINES) };
}

export function callDetail(item: ToolItem): CallDetail {
  const { name, args } = item;
  const { target, detail } = summarizeTool(name, args);
  // A failed call's output often is its error message, which the entry says in words already.
  const output = item.output === item.error?.message ? "" : item.output;
  const written = item.state === "ok" ? "" : output;
  const given = [...argumentLines(args), ...(output ? ["", output] : [])].join("\n");
  if (item.source) {
    const { server, tool } = item.source;
    const head = `${tool} on ${server}`;
    return { head, aside: "", lines: null, cut: 0, output: given, wrap: true };
  }
  switch (name) {
    case "run": {
      const head = `$ ${text(args.command)}`;
      // Some shells echo the command as the first line of what they print.
      const printed = output.startsWith(`${head}\n`) ? output.slice(head.length + 1) : output;
      return { head, aside: "", lines: null, cut: 0, output: printed };
    }
    case "search":
      return { head: text(args.pattern), aside: detail, lines: null, cut: 0, output };
    case "web_fetch": {
      const head = text(args.url);
      // Only http and https: a model wrote this address, and it may be anything.
      const href = /^https?:/i.test(head) ? (safeHref(head) ?? undefined) : undefined;
      return { head, aside: "", lines: null, cut: 0, output, href, wrap: true };
    }
    case "web_search": {
      // The results start by repeating the query, which is the head already.
      const found = output.replace(/^Web search results for: .*\n/, "");
      return { head: text(args.query), aside: "", lines: null, cut: 0, output: found, wrap: true };
    }
    case "remember":
      return { head: text(args.text), aside: "", lines: null, cut: 0, output, wrap: true };
    case "recall":
      return { head: text(args.query), aside: "", lines: null, cut: 0, output, wrap: true };
    case "forget": {
      const head = item.noteText ?? text(args.id);
      return { head, aside: "", lines: null, cut: 0, output, wrap: true };
    }
    case "read_file":
    case "list_files":
      return { head: target, aside: detail, lines: null, cut: 0, output };
    case "write_file":
      return { head: target, aside: "", ...change("", text(args.content)), output: written };
    case "edit_file": {
      const edit = change(text(args.old_text), text(args.new_text));
      return { head: target, aside: detail, ...edit, output: written };
    }
    default:
      return { head: name, aside: "", lines: null, cut: 0, output: given };
  }
}

export interface ShownChanges {
  /** How many files changed, as far as is known. */
  count: number;
  /** The first files to name, with their line counts once the diff has them. */
  named: { path: string; added: number | null; removed: number | null }[];
}

const NAMED = 2;

/**
 * What the "files changed" row says. `stats` is the diff of the block's two snapshots when it
 * has loaded: it knows every changed file, also those a command changed. Until then, and where
 * the workspace was not recorded, the row has the files the log names. The files the log names
 * come first either way, in the order the agent touched them. Null when there is nothing to say.
 */
export function shownChanges(
  changes: Changes,
  stats: readonly FileStat[] | null,
): ShownChanges | null {
  const order = new Map(changes.files.map((file: ChangedFile, at) => [file.path, at]));
  const rank = (path: string) => order.get(path) ?? order.size;
  const files =
    stats === null
      ? changes.files.map((file) => ({ path: file.path, added: null, removed: null }))
      : stats
          .map(({ path, added, removed }) => ({ path, added, removed }))
          .sort((a, b) => rank(a.path) - rank(b.path));
  return files.length === 0 ? null : { count: files.length, named: files.slice(0, NAMED) };
}
