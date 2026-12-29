// What the command bar offers: the actions that make sense for the open session as it stands, the
// general ones, and the sessions whose titles match what is typed.

import type { Check, SessionRecord } from "../api/types";
import type { OpenSession } from "./app";
import { faceOf, type SessionGroup } from "./groups";
import { buildThread } from "./thread";
import { statusOf } from "./transcript";

export type Command =
  | { id: "retry"; seq: number; text: string; checks: Check[] }
  | { id: "rewind" | "fork" | "fork_here"; seq: number }
  | { id: "now" | "show_files" | "hide_files" | "stop" | "rename" }
  | { id: "delete"; sessions: number | null }
  | { id: "new" | "memory" | "dark" | "light" | "shortcuts" | "connection" };

const WORDS: Record<Exclude<Command["id"], "delete">, string> = {
  retry: "Try the last message again",
  rewind: "Rewind to before the last message",
  now: "Go back to now",
  show_files: "Show the files",
  hide_files: "Hide the files",
  fork: "Fork this session",
  fork_here: "Fork from this point",
  stop: "Stop the run",
  rename: "Rename this session",
  new: "New session",
  memory: "Memory",
  dark: "Use the dark theme",
  light: "Use the light theme",
  shortcuts: "Keyboard shortcuts",
  connection: "Connection",
};

/**
 * What deleting takes: a session goes with its forks and with what it was forked from. Null is more
 * than one session, without knowing how many.
 */
export function deleteWords(sessions: number | null): string {
  if (sessions === null) return "Delete all its sessions";
  if (sessions === 1) return "Delete this session";
  return sessions === 2 ? "Delete both sessions" : `Delete all ${sessions} sessions`;
}

export const commandWords = (command: Command): string =>
  command.id === "delete" ? deleteWords(command.sessions) : WORDS[command.id];

/**
 * What can be done with the open session, first what only changes the view: the first one is marked
 * when the command bar opens. `at` is the event the view is rewound to, or null for now. `sessions`
 * is how many go when it is deleted: see `deleteWords`.
 */
export function sessionCommands(
  open: OpenSession,
  at: number | null,
  filesOpen: boolean,
  sessions: number | null,
): Command[] {
  const { transcript } = open;
  const idle = statusOf(transcript) === "idle";
  const blocks = buildThread(transcript, open.outbox);
  // The last message, if there is a point in the log before it: not one that was sent into a run,
  // nor one that has not reached the server.
  const last = blocks.findLast((block) => block.kind === "user");
  const before = last?.editSeq ?? null;
  const ended = blocks.findLast((block) => block.kind === "agent")?.forkSeq ?? null;

  const commands: Command[] = [];
  if (at !== null) commands.push({ id: "now" });
  if (before !== null && before !== at) commands.push({ id: "rewind", seq: before });
  commands.push({ id: filesOpen ? "hide_files" : "show_files" });
  if (!idle && !transcript.cancelRequested) commands.push({ id: "stop" });
  if (idle && last && before !== null) {
    commands.push({ id: "retry", seq: before, text: last.text, checks: last.checks });
  }
  if (at !== null) commands.push({ id: "fork_here", seq: at });
  else if (idle && ended !== null) commands.push({ id: "fork", seq: ended });
  if (open.record !== null) commands.push({ id: "rename" }, { id: "delete", sessions });
  return commands;
}

/** `dark`: the dark theme is the one that is on. `memory`: there are notes to see or to add. */
export const generalCommands = (dark: boolean, memory: boolean): Command[] => [
  { id: "new" },
  ...(memory ? [{ id: "memory" } as const] : []),
  { id: dark ? "light" : "dark" },
  { id: "shortcuts" },
  { id: "connection" },
];

const wordsOf = (text: string): string[] => text.toLowerCase().split(/\s+/).filter(Boolean);

/** The commands of which every word that is typed begins a word. */
export function matchingCommands(commands: readonly Command[], query: string): Command[] {
  const typed = wordsOf(query);
  return commands.filter((command) => {
    const words = wordsOf(commandWords(command));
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
 * nothing typed they are the latest ones to go to, without the one that is open.
 */
export function matchingSessions(
  groups: readonly SessionGroup[],
  visited: readonly string[],
  query: string,
  openId: string | null,
): SessionMatch[] {
  const needle = query.trim().toLowerCase();
  return groups
    .flatMap((group) => {
      if (needle === "" && group.sessions.some((one) => one.id === openId)) return [];
      const session = [faceOf(group, visited), ...group.sessions].find((one) =>
        one.title.toLowerCase().includes(needle),
      );
      return session ? [{ group, session }] : [];
    })
    .sort((one, other) => other.group.latest.updated_at.localeCompare(one.group.latest.updated_at))
    .slice(0, needle === "" ? RECENT : MOST);
}
