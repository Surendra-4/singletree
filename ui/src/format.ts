// How raw values from the log are worded on screen.

import type { JsonValue } from "./api/types";

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes} min ${String(Math.round(seconds - minutes * 60)).padStart(2, "0")} s`;
}

/** Time that is still passing, in whole seconds so that it ticks evenly. */
export function formatElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds} s`;
  return `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, "0")} s`;
}

export function formatTokens(count: number): string {
  if (count < 1000) return String(count);
  if (count < 100_000) return `${(count / 1000).toFixed(1)}k`;
  if (count < 1_000_000) return `${Math.round(count / 1000)}k`;
  if (count < 1_000_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  return `${(count / 1_000_000_000).toFixed(1)}B`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

const ORDINALS = [
  "first",
  "second",
  "third",
  "fourth",
  "fifth",
  "sixth",
  "seventh",
  "eighth",
  "ninth",
  "tenth",
];

/** "first", "second" and so on for a place counted from one. Null past the tenth. */
export const ordinal = (place: number): string | null => ORDINALS[place - 1] ?? null;

/** A run by its number: "the second run". */
export function runWords(runNo: number): string {
  const nth = ordinal(runNo);
  return nth ? `the ${nth} run` : `run ${runNo}`;
}

export type Day = "today" | "yesterday" | "earlier";

/** Which day `iso` falls on as seen from `now`, by the calendar of the place the user is in. */
export function dayOf(iso: string, now: number): Day {
  const midnight = new Date(now);
  midnight.setHours(0, 0, 0, 0);
  const yesterday = new Date(midnight);
  yesterday.setDate(yesterday.getDate() - 1);
  const at = new Date(iso).getTime();
  if (at >= midnight.getTime()) return "today";
  return at >= yesterday.getTime() ? "yesterday" : "earlier";
}

/** How long ago `iso` was, as seen from `now`: "12 min ago", in the largest unit that fits. */
export function formatAgo(iso: string, now: number): string {
  const minutes = Math.floor((now - Date.parse(iso)) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  return `${days} ${days === 1 ? "day" : "days"} ago`;
}

/** Share of prompt tokens the server did not have to process again, as a whole percentage. */
export function cachedShare(cached: number, prompt: number): string | null {
  return prompt > 0 ? `${Math.round((cached / prompt) * 100)}%` : null;
}

interface ToolSummary {
  target: string;
  detail: string;
}

const text = (value: JsonValue | undefined): string =>
  typeof value === "string"
    ? value
    : value === undefined || value === null
      ? ""
      : JSON.stringify(value);

/** The start of a text, to tell it from others in a line that has no room for all of it. */
export function firstWords(text: string): string {
  const line = text.trim().replace(/\s+/g, " ");
  if (line.length <= 48) return line;
  const cut = line.slice(0, 48);
  const end = cut.lastIndexOf(" ");
  return `${(end > 24 ? cut.slice(0, end) : cut).trimEnd()}…`;
}

/** Words that a person or a model wrote, quoted and short enough for a line. */
const quoted = (value: string): string => `“${firstWords(value)}”`;

const firstLine = (value: string): string => {
  const line = value.split("\n", 1)[0] ?? "";
  return value.includes("\n") ? `${line} …` : line;
};

/** What a tool call acts on, and what narrows it. */
export function summarizeTool(name: string, args: Record<string, JsonValue>): ToolSummary {
  switch (name) {
    case "list_files":
      return {
        target: text(args.path) || ".",
        detail: !args.path || args.path === "." ? "the whole workspace" : "",
      };
    case "read_file": {
      const start = typeof args.start_line === "number" ? args.start_line : null;
      const count = typeof args.max_lines === "number" ? args.max_lines : null;
      const detail =
        start !== null && count !== null
          ? `lines ${start}–${start + count - 1}`
          : start !== null && start > 1
            ? `from line ${start}`
            : "";
      return { target: text(args.path), detail };
    }
    case "search": {
      const where = text(args.glob) || text(args.path);
      return {
        target: `“${text(args.pattern)}”`,
        detail: where ? `in ${where}` : "",
      };
    }
    case "write_file": {
      const lines = typeof args.content === "string" ? args.content.split("\n").length : 0;
      return {
        target: text(args.path),
        detail: lines ? `${lines} line${lines === 1 ? "" : "s"}` : "",
      };
    }
    case "edit_file":
      return {
        target: text(args.path),
        detail: args.replace_all === true ? "every match" : "",
      };
    case "run":
      return { target: firstLine(text(args.command)), detail: "" };
    case "web_search":
    case "recall":
      return { target: args.query ? quoted(text(args.query)) : "", detail: "" };
    case "web_fetch":
      return { target: firstWords(text(args.url)), detail: "" };
    case "remember":
      return { target: args.text ? quoted(text(args.text)) : "", detail: "" };
    case "forget":
      return { target: text(args.id), detail: "" };
    case "delegate":
      return { target: firstLine(text(args.task).trim()), detail: "" };
    default:
      return { target: firstLine(JSON.stringify(args)), detail: "" };
  }
}

/** End a message from the server like a sentence, whether or not it came as one. */
export const sentence = (text: string): string =>
  /[.!?]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`;

/** Why a workspace snapshot is missing, from the event's `reason`. */
export function notRecordedWhy(reason: string): string {
  if (reason === "too_large") return "it is over the snapshot size limit";
  if (reason === "failed") return "recording it failed";
  return reason || "no reason given";
}
