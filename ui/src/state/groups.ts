// A session and every session forked from it, directly or through other forks, are one row of the
// session list. They are told by `parent_id` among the sessions that are loaded.

import type { SessionRecord, SessionStatus } from "../api/types";

export interface SessionGroup {
  /** The session the others go back to, as far as it is loaded. */
  id: string;
  /** In the order of the list, so a fork comes before the session it was forked from. */
  sessions: SessionRecord[];
  /** The one that was updated last. It dates the group. */
  latest: SessionRecord;
}

/**
 * The groups of `sessions`, each where the first of its sessions stands in the list. A session
 * whose parent is deleted or not loaded is the first one of a group of its own.
 */
export function groupSessions(sessions: readonly SessionRecord[]): SessionGroup[] {
  const loaded = new Map(sessions.map((session) => [session.id, session]));
  const firstOf = (session: SessionRecord): string => {
    const parent = loaded.get(session.parent_id ?? "");
    return parent ? firstOf(parent) : session.id;
  };
  const groups = new Map<string, SessionGroup>();
  for (const session of sessions) {
    const id = firstOf(session);
    const group = groups.get(id);
    if (!group) groups.set(id, { id, sessions: [session], latest: session });
    else {
      group.sessions.push(session);
      if (session.updated_at > group.latest.updated_at) group.latest = session;
    }
  }
  return [...groups.values()];
}

/**
 * The session that a group's row names and opens: the one that was open last, which is the open one
 * if it is in the group, or else the one that was updated last. `visited` has the sessions that
 * have been open since the page was loaded, the last one first.
 */
export function faceOf(
  { sessions, latest }: SessionGroup,
  visited: readonly string[],
): SessionRecord {
  for (const id of visited) {
    const session = sessions.find((one) => one.id === id);
    if (session) return session;
  }
  return latest;
}

const RANK: Record<SessionStatus, number> = { idle: 0, queued: 1, running: 2, waiting: 3 };

/** What a group is doing: a session that waits for the user comes before one that is at work. */
export const groupStatus = (statuses: readonly SessionStatus[]): SessionStatus =>
  statuses.reduce((most, status) => (RANK[status] > RANK[most] ? status : most), "idle");
