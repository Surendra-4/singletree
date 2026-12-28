// What the server sends, shaped into what the page draws.

import type { AdminApi } from "./client";
import type { Counts, UserRow, UsersPage, UsersQuery } from "./types";

/** The ways a run ends, in the order they are stacked from the baseline, and how each is drawn. */
export const OUTCOMES = [
  { key: "completed", label: "Completed", tone: "main" },
  { key: "cancelled", label: "Cancelled", tone: "main-hatch" },
  { key: "stalled", label: "Stalled", tone: "warn" },
  { key: "budget_exhausted", label: "Out of budget", tone: "warn-hatch" },
  { key: "failed", label: "Failed", tone: "bad" },
] as const;

export const sum = <T>(items: T[], pick: (item: T) => number): number =>
  items.reduce((total, item) => total + pick(item), 0);

/** How many of the runs that ended in these days completed. One that goes on counts in neither. */
export function completion(days: Counts[]): { completed: number; ended: number } {
  return {
    completed: sum(days, (day) => day.completed),
    ended: sum(days, (day) => sum([...OUTCOMES], ({ key }) => day[key])),
  };
}

/** A count axis: from zero to a round number at or above `max`, in at most `steps` round steps. */
export function niceScale(max: number, steps = 4): { top: number; ticks: number[] } {
  const rough = Math.max(max, 1) / steps;
  const power = 10 ** Math.floor(Math.log10(rough));
  const unit = [1, 2, 5, 10].find((n) => n * power >= rough) ?? 10;
  // Counts have no halves.
  const step = Math.max(1, unit * power);
  const count = Math.max(1, Math.ceil(max / step));
  return { top: count * step, ticks: Array.from({ length: count + 1 }, (_, i) => i * step) };
}

/** Which days get a date under them: the last one, and every few before it, so far as they fit. */
export function labelled(count: number, width: number, room = 72): number[] {
  const every = Math.max(1, Math.ceil(count / Math.max(1, Math.floor(width / room))));
  const found: number[] = [];
  for (let i = count - 1; i >= 0; i -= every) found.unshift(i);
  return found;
}

/** A piece of a stacked column, in pixels from the baseline. */
export interface Segment {
  series: number;
  bottom: number;
  height: number;
}

/**
 * The column of one day: a segment for each series that has something, one on top of the other,
 * with a pixel of the page's ground between them. What is there is never too small to be seen.
 */
export function stack(values: number[], scale: number): Segment[] {
  const segments: Segment[] = [];
  let bottom = 0;
  values.forEach((value, series) => {
    if (value <= 0) return;
    const gap = segments.length > 0 ? 1 : 0;
    const height = Math.max(1.5, value * scale - gap);
    segments.push({ series, bottom: bottom + gap, height });
    bottom += gap + height;
  });
  return segments;
}

/** The rows of the users' list, and what was asked for when they were read. */
export interface Rows extends UsersPage {
  asked: string;
}

/** How many users a page of the list has, and the most that one request may ask for. */
export const PAGE = 25;
const MOST = 200;

type ReadUsers = AdminApi["users"];

const askedOf = ({ q, sort, order }: UsersQuery) => JSON.stringify([q, sort, order]);

export const answers = (rows: Rows, query: UsersQuery) => rows.asked === askedOf(query);

/**
 * The list from its start, as long as it is on screen, so that reading it again keeps every row
 * that "Load more" has added. A new search or order begins with one page.
 */
export async function readUsers(
  read: ReadUsers,
  query: UsersQuery,
  last: Rows | null,
  signal: AbortSignal,
): Promise<Rows> {
  const shown = last && answers(last, query) ? last.users.length : 0;
  const want = Math.max(PAGE, shown);
  let users: UserRow[] = [];
  let page: UsersPage;
  let cursor: string | undefined;
  do {
    page = await read({ ...query, limit: Math.min(want - users.length, MOST), cursor }, signal);
    users = append(users, page);
    cursor = page.next_cursor ?? undefined;
  } while (cursor !== undefined && users.length < want);
  return { ...page, users, asked: askedOf(query) };
}

/** The next page after the rows that are there. */
export async function moreUsers(
  read: ReadUsers,
  query: UsersQuery,
  last: Rows | null,
  signal: AbortSignal,
): Promise<Rows> {
  if (!last?.next_cursor || !answers(last, query)) return readUsers(read, query, last, signal);
  const page = await read({ ...query, limit: PAGE, cursor: last.next_cursor }, signal);
  return { ...page, users: append(last.users, page), asked: last.asked };
}

/** A page's users after those that are there already, each of them once. */
function append(shown: UserRow[], page: UsersPage): UserRow[] {
  const have = new Set(shown.map((user) => user.id));
  return [...shown, ...page.users.filter((user) => !have.has(user.id))];
}
