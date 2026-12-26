// What the command bar offers: the actions that make sense for the open session as it stands, the
// general ones, and the sessions whose titles match what is typed.

import type { Check, SessionRecord } from "../api/types";
import type { OpenSession } from "./app";
import { faceOf, type SessionGroup } from "./groups";
import { buildThread, type UserBlock } from "./thread";
import { statusOf } from "./transcript";

export type Command =
  | { id: "retry"; seq: number; text: string; checks: Check[] }
  | { id: "rewind" | "fork"; seq: number }
  | { id: "now" | "show_files" | "hide_files" | "stop" | "rename" | "delete" }
  | { id: "new" | "dark" | "light" | "shortcuts" | "connection" };

export const COMMAND_WORDS: Record<Command["id"], string> = {
  retry: "Try the last message again",
  rewind: "Rewind to the start of the last run",
  now: "Go back to now",
  show_files: "Show the files",
  hide_files: "Hide the files",
  fork: "Fork from here",
  stop: "Stop the run",
  rename: "Rename this session",
  delete: "Delete this session",
  new: "New session",
  dark: "Use the dark theme",
  light: "Use the light theme",
  shortcuts: "Keyboard shortcuts",
  connection: "Connection",
};

/** `at` is the event the view is rewound to, or null for now. */
export function sessionCommands(
  open: OpenSession,
  at: number | null,
  filesOpen: boolean,
): Command[] {
  const { transcript } = open;
  const idle = statusOf(transcript) === "idle";
  const blocks = buildThread(transcript, open.outbox);
  const message = blocks.findLast(
    (block): block is UserBlock => block.kind === "user" && block.editSeq !== null,
  );
  const start = message?.editSeq ?? null;
  // "Here" is where the view is. At now it is the end of the last run, once that is over.
  const newest = blocks.findLast((block) => block.kind === "agent");
  const here = at ?? (idle ? (newest?.forkSeq ?? null) : null);

  const commands: Command[] = [];
  if (!idle && !transcript.cancelRequested) commands.push({ id: "stop" });
  if (at !== null) commands.push({ id: "now" });
  if (message && start !== null) {
    const { text, checks } = message;
    if (idle) commands.push({ id: "retry", seq: start, text, checks });
    if (at !== start) commands.push({ id: "rewind", seq: start });
  }
  if (here !== null) commands.push({ id: "fork", seq: here });
  commands.push({ id: filesOpen ? "hide_files" : "show_files" });
  if (open.record !== null) commands.push({ id: "rename" }, { id: "delete" });
  return commands;
}

/** `dark`: the dark theme is the one that is on. */
export const generalCommands = (dark: boolean): Command[] => [
  { id: "new" },
  { id: dark ? "light" : "dark" },
  { id: "shortcuts" },
  { id: "connection" },
];

const wordsOf = (text: string): string[] => text.toLowerCase().split(/\s+/).filter(Boolean);

/** The commands of which every word that is typed begins a word. */
export function matchingCommands(commands: readonly Command[], query: string): Command[] {
  const typed = wordsOf(query);
  return commands.filter(({ id }) => {
    const words = wordsOf(COMMAND_WORDS[id]);
    return typed.every((start) => words.some((word) => word.startsWith(start)));
  });
}

/** How many groups of sessions are offered before anything is typed, and at most. */
const RECENT = 5;
const MOST = 50;

/** A session and its forks as one result, and the session of them that it names and opens. */
export interface SessionMatch {
  group: SessionGroup;
  session: SessionRecord;
}

/**
 * The groups with a session whose title contains what is typed, the most recent one first. Each
 * names the session its row in the rail does, unless only another one's title matches. With
 * nothing typed they are the latest ones to go back to, when `recent` asks for them.
 */
export function matchingSessions(
  groups: readonly SessionGroup[],
  visited: readonly string[],
  query: string,
  recent: boolean,
): SessionMatch[] {
  const needle = query.trim().toLowerCase();
  if (needle === "" && !recent) return [];
  return groups
    .flatMap((group) => {
      const session = [faceOf(group, visited), ...group.sessions].find((one) =>
        one.title.toLowerCase().includes(needle),
      );
      return session ? [{ group, session }] : [];
    })
    .sort((one, other) => other.group.latest.updated_at.localeCompare(one.group.latest.updated_at))
    .slice(0, needle === "" ? RECENT : MOST);
}
