// The family of the open session: the session it all began with and every session forked from it.
// Two things are read from it: the attempts at a message, which are the ways the conversation went
// on from the point before it, and the tree of the forks.

import type {
  FamilyMember,
  RunStatus,
  SessionFamily,
  SessionRecord,
  SessionStatus,
} from "../api/types";
import { type Item, shownStatusOf, type Transcript } from "./transcript";

type Members = ReadonlyMap<string, FamilyMember>;

const membersOf = (family: SessionFamily): Members =>
  new Map(family.sessions.map((member) => [member.id, member]));

/** The session it was forked from. None for the first one, and for a fork whose parent is gone. */
const parentOf = (members: Members, { parent_id }: FamilyMember): FamilyMember | undefined =>
  parent_id === null ? undefined : members.get(parent_id);

/**
 * The session that event `seq` of `member` is from. A fork starts with a copy of its parent's log,
 * so everything up to the fork point, and the point itself, is the parent's.
 */
function ownerOf(members: Members, member: FamilyMember, seq: number): FamilyMember {
  let owner = member;
  let parent = parentOf(members, owner);
  while (parent && owner.forked_at_seq !== null && owner.forked_at_seq >= seq) {
    owner = parent;
    parent = parentOf(members, owner);
  }
  return owner;
}

/**
 * The point where a fork left the session it came from. A fork made at the very point its parent
 * began at, as when an attempt is tried again, left the session its parent had left.
 */
function leftAt(members: Members, member: FamilyMember) {
  const parent = parentOf(members, member);
  if (!parent || member.forked_at_seq === null) return null;
  const seq = member.forked_at_seq;
  return { owner: ownerOf(members, parent, seq), seq };
}

const byAge = (one: FamilyMember, other: FamilyMember) =>
  one.created_at.localeCompare(other.created_at) || one.id.localeCompare(other.id);

// ---------------------------------------------------------------------------- attempts

/** The attempts at one message, the first one first. */
export interface Attempts {
  /** The event before the message. */
  seq: number;
  sessions: FamilyMember[];
  /** Which of them the open session is, or was forked from later on. */
  current: number;
}

/**
 * The messages in the log of session `id` that have more than one attempt, by the event before
 * each. An attempt is a session that went on from there with a message of its own: the one whose log
 * it is, and every fork made at that point.
 */
export function attemptsIn(
  family: SessionFamily | null,
  id: string,
): ReadonlyMap<number, Attempts> {
  const found = new Map<number, Attempts>();
  const members = family ? membersOf(family) : new Map<string, FamilyMember>();
  const open = members.get(id);
  if (!open) return found;

  /** The open session and the ones its log came from, the nearest first. */
  const path: FamilyMember[] = [];
  for (let at: FamilyMember | undefined = open; at; at = parentOf(members, at)) path.push(at);

  const points = new Map<number, { owner: FamilyMember; forks: FamilyMember[] }>();
  for (const member of members.values()) {
    const left = leftAt(members, member);
    if (!left || ownerOf(members, open, left.seq) !== left.owner) continue;
    const point = points.get(left.seq) ?? { owner: left.owner, forks: [] };
    point.forks.push(member);
    points.set(left.seq, point);
  }

  for (const [seq, { owner, forks }] of points) {
    // The way to the open session goes through one of the forks, or on through the owner.
    const taken = path.find((session) => forks.includes(session)) ?? owner;
    const sessions = [
      ...(owner === taken || owner.head_seq > seq ? [owner] : []),
      ...forks.filter((fork) => fork === taken || fork.first_message !== null).sort(byAge),
    ];
    if (sessions.length > 1) found.set(seq, { seq, sessions, current: sessions.indexOf(taken) });
  }
  return found;
}

// ---------------------------------------------------------------------------- the tree

export interface TreeRow {
  session: FamilyMember;
  /** How many forks lie between it and the first session. */
  depth: number;
  /** The row of the session it left. Null for the first one, and for a fork whose parent is gone. */
  parent: number | null;
  /** The depths whose line goes on past this row, to a later fork of the same session. */
  passing: number[];
  /** Forks of its own follow. */
  forks: boolean;
}

/** The family as a tree in rows: under each session its forks, by where they left it. */
export function treeRows(family: SessionFamily): TreeRow[] {
  const members = membersOf(family);
  const roots: FamilyMember[] = [];
  const forksOf = new Map<FamilyMember, { fork: FamilyMember; seq: number }[]>();
  for (const member of members.values()) {
    const left = leftAt(members, member);
    if (left) {
      const forks = forksOf.get(left.owner) ?? [];
      forks.push({ fork: member, seq: left.seq });
      forksOf.set(left.owner, forks);
    } else roots.push(member);
  }

  const rows: TreeRow[] = [];
  const place = (session: FamilyMember, parent: number | null, passing: number[]) => {
    const forks = (forksOf.get(session) ?? []).sort(
      (one, other) => one.seq - other.seq || byAge(one.fork, other.fork),
    );
    const depth = parent === null ? 0 : (rows[parent]?.depth ?? 0) + 1;
    const at = rows.length;
    rows.push({ session, depth, parent, passing, forks: forks.length > 0 });
    for (const [index, { fork }] of forks.entries()) {
      place(fork, at, index < forks.length - 1 ? [...passing, depth] : passing);
    }
  };
  for (const root of roots) place(root, null, []);
  return rows;
}

// ---------------------------------------------------------------------------- how they stand

/** How a session stands: what it is doing now, or how its last run ended. */
export type Outcome =
  Exclude<SessionStatus, "idle"> | RunStatus | "verified" | "check_failed" | "none";

/** `said`: a message was sent in the session itself. */
function outcome(status: SessionStatus, said: boolean, run: FamilyMember["last_run"]): Outcome {
  if (status !== "idle") return status;
  // A fork from the middle of a run has that run closed as cancelled, which is not its own doing.
  if (!said || run === null) return "none";
  if (run.status !== "completed" || run.verified === null) return run.status;
  return run.verified ? "verified" : "check_failed";
}

export const outcomeOf = ({ status, first_message, last_run }: FamilyMember): Outcome =>
  outcome(status, first_message !== null, last_run);

/** The same from the open session's own log, which is ahead of what was read of the family. */
export function ownOutcome(transcript: Transcript): Outcome {
  const { items, forkedAtSeq } = transcript;
  const own = (item: Item | undefined) => item !== undefined && item.seq > (forkedAtSeq ?? 0);
  const run = items.findLast((item) => item.kind === "run");
  const said = own(items.findLast((item) => item.kind === "user"));
  return outcome(shownStatusOf(transcript), said, run && own(run) ? run : null);
}

// ---------------------------------------------------------------------------- keeping it true

/** The family with a fork that was just made, and the message that is on its way to it. */
export function withFork(
  family: SessionFamily,
  record: SessionRecord,
  message: string | null,
): SessionFamily {
  const { tenant_id: _tenant, config: _config, ...session } = record;
  const fork: FamilyMember = { ...session, first_message: message, last_run: null };
  return { ...family, sessions: [...family.sessions, fork] };
}

/**
 * What the server says now. A first message that is still on its way to it is not forgotten, and a
 * run that ended before it was not that message's.
 */
export function reread(known: SessionFamily | null, read: SessionFamily): SessionFamily {
  const before = known ? membersOf(known) : new Map<string, FamilyMember>();
  return {
    ...read,
    sessions: read.sessions.map((member) => {
      if (member.first_message !== null) return member;
      return {
        ...member,
        first_message: before.get(member.id)?.first_message ?? null,
        last_run: null,
      };
    }),
  };
}

/**
 * Brings the family up to date with the session list, which is read all the time. `outdated` says
 * that the list shows something of which the family has to be asked again: a run of another session
 * has ended, or a fork was made somewhere else.
 */
export function withList(
  family: SessionFamily,
  listed: readonly SessionRecord[],
  openId: string | null,
): { family: SessionFamily; outdated: boolean } {
  const members = membersOf(family);
  let outdated = false;
  const status = new Map<string, SessionStatus>();
  for (const record of listed) {
    const member = members.get(record.id);
    if (member) {
      if (member.status !== record.status) status.set(record.id, record.status);
      outdated ||= member.status !== "idle" && record.status === "idle" && record.id !== openId;
    } else outdated ||= !family.truncated && members.has(record.parent_id ?? "");
  }
  if (status.size === 0) return { family, outdated };
  const sessions = family.sessions.map((member) => ({
    ...member,
    status: status.get(member.id) ?? member.status,
  }));
  return { family: { ...family, sessions }, outdated };
}
