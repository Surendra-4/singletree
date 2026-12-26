// The family of the open session: the session it all began with and every session forked from it.
// Two things are read from it: the attempts at a message, which are the ways the conversation went
// on from the point before it, and the tree of the forks. What either says about an ending is how
// the message beside it was answered, and not how the session has fared since.

import type {
  FamilyMember,
  RunEnding,
  RunStatus,
  SessionFamily,
  SessionRecord,
  SessionStatus,
} from "../api/types";
import type { OpenSession } from "./app";
import { type RunItem, shownStatusOf, type Transcript, type UserItem } from "./transcript";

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

const byAge = (one: FamilyMember, other: FamilyMember) =>
  one.created_at.localeCompare(other.created_at) || one.id.localeCompare(other.id);

// ---------------------------------------------------------------------------- how it ended

/**
 * How a message was answered, or what the session is doing about it. `none`: nothing yet. `ended`:
 * the session went on from there, and nothing says how.
 */
export type Outcome =
  Exclude<SessionStatus, "idle"> | RunStatus | "verified" | "check_failed" | "none" | "ended";

function verdict({ status, verified }: RunEnding): Outcome {
  if (status !== "completed" || verified === null) return status;
  return verified ? "verified" : "check_failed";
}

const outcome = (run: RunEnding | null, status: SessionStatus): Outcome =>
  run ? verdict(run) : status === "idle" ? "none" : status;

/**
 * The end of the run that answered the message sent as event `sentSeq`, once there is one: the
 * first run that ended after the message was delivered, which is where it stands among the items.
 */
function answerTo({ items }: Transcript, sentSeq: number): RunItem | null {
  const at = items.findIndex((item) => item.kind === "user" && item.sentSeq === sentSeq);
  return (at === -1 ? undefined : items.slice(at).find((item) => item.kind === "run")) ?? null;
}

/**
 * How the message after event `seq` was answered in the conversation on screen, by its own log.
 * `itself`: the attempt is the open session, and not one that the open session was forked from
 * later. What the open one shares with such a session is the same in both; the rest is not, and
 * then this is null.
 */
export function shownOutcome(transcript: Transcript, seq: number, itself: boolean): Outcome | null {
  const run = answerTo(transcript, seq + 1);
  if (itself) return outcome(run, shownStatusOf(transcript));
  return run && run.seq <= (transcript.forkedAtSeq ?? 0) ? verdict(run) : null;
}

// ---------------------------------------------------------------------------- attempts

/** A point where the conversation went on in more than one session, each with its own message. */
interface Point {
  /** The event before the messages, and the session whose log it is in. */
  seq: number;
  owner: FamilyMember;
  /** The forks made there in which something was said. */
  forks: FamilyMember[];
}

/** The point before the first message of a session. Null when nothing was said in it. */
function startOf(members: Members, session: FamilyMember) {
  if (session.first_message_seq === null) return null;
  const seq = session.first_message_seq - 1;
  const owner = ownerOf(members, session, seq);
  return { seq, owner, key: `${owner.id}:${seq}` };
}

/** Where the family's sessions were forked right before a message and went on with another. */
function pointsOf(members: Members): ReadonlyMap<string, Point> {
  const points = new Map<string, Point>();
  for (const session of members.values()) {
    const start = startOf(members, session);
    // A fork from the middle of a run starts at a point of its own, after that run was closed.
    if (!start || start.owner === session) continue;
    const point = points.get(start.key) ?? { ...start, forks: [] };
    point.forks.push(session);
    points.set(start.key, point);
  }
  return points;
}

/** The session the forks left counts too, if it went on, and is the first of the attempts. */
const sessionsAt = ({ seq, owner, forks }: Point): FamilyMember[] => [
  ...(owner.head_seq > seq ? [owner] : []),
  ...forks.sort(byAge),
];

function outcomeAt({ owner, forks }: Point, session: FamilyMember): Outcome {
  if (session !== owner) return outcome(session.first_run, session.status);
  // How the owner went on is told by a fork made of it there. A fork of a fork tells of that one.
  const made = forks.filter((fork) => fork.parent_id === owner.id);
  if (made.length === 0) return "ended";
  return outcome(made.find((fork) => fork.left_run)?.left_run ?? null, owner.status);
}

/** The attempts at one message, the first one first. */
export interface Attempts {
  /** The event before the message. */
  seq: number;
  attempts: { session: FamilyMember; outcome: Outcome }[];
  /** Which of them the open session is, or was forked from later on. */
  current: number;
}

/** The messages in the log of session `id` that have more than one attempt, by the event before. */
export function attemptsIn(
  family: SessionFamily | null,
  id: string,
): ReadonlyMap<number, Attempts> {
  const found = new Map<number, Attempts>();
  const members = family ? membersOf(family) : new Map<string, FamilyMember>();
  const open = members.get(id);
  if (!open) return found;
  for (const point of pointsOf(members).values()) {
    const { seq, owner } = point;
    if (ownerOf(members, open, seq) !== owner) continue;
    const sessions = sessionsAt(point);
    // The way to the open session goes through one of the forks, or on through the owner.
    let taken: FamilyMember | undefined = open;
    while (taken && !sessions.includes(taken)) taken = parentOf(members, taken);
    if (!taken || sessions.length < 2) continue;
    const attempts = sessions.map((session) => ({ session, outcome: outcomeAt(point, session) }));
    found.set(seq, { seq, attempts, current: sessions.indexOf(taken) });
  }
  return found;
}

// ---------------------------------------------------------------------------- the tree

export interface TreeRow {
  session: FamilyMember;
  /** What the session is doing, or how its first message was answered: the row is named by that. */
  outcome: Outcome;
  /** Which attempt at that message it is, if there are more. */
  attempt: number | null;
  /** How many forks lie between it and the first session. */
  depth: number;
  /** The row of the session it left. Null for the first one. */
  parent: number | null;
  /** The depths whose line goes on past this row, to a later fork of the same session. */
  passing: number[];
  /** Forks of its own follow. */
  forks: boolean;
}

/**
 * The family as a tree in rows: under each session its forks, by where they left it. A fork made at
 * the very point its parent began at, as when an attempt is tried again, left the same session.
 */
export function treeRows(family: SessionFamily): TreeRow[] {
  const members = membersOf(family);
  const points = pointsOf(members);
  const roots: FamilyMember[] = [];
  const forksOf = new Map<FamilyMember, FamilyMember[]>();
  for (const member of members.values()) {
    const parent = parentOf(members, member);
    if (!parent) {
      roots.push(member);
      continue;
    }
    const left = ownerOf(members, parent, member.forked_at_seq ?? 0);
    forksOf.set(left, [...(forksOf.get(left) ?? []), member]);
  }

  const attemptOf = (session: FamilyMember): number | null => {
    const point = points.get(startOf(members, session)?.key ?? "");
    const sessions = point ? sessionsAt(point) : [];
    return sessions.length < 2 ? null : sessions.indexOf(session) + 1;
  };

  const rows: TreeRow[] = [];
  const place = (session: FamilyMember, parent: number | null, passing: number[]) => {
    const forks = (forksOf.get(session) ?? []).sort(
      (one, other) => (one.forked_at_seq ?? 0) - (other.forked_at_seq ?? 0) || byAge(one, other),
    );
    const depth = parent === null ? 0 : (rows[parent]?.depth ?? 0) + 1;
    const at = rows.length;
    rows.push({
      session,
      outcome: session.status === "idle" ? outcome(session.first_run, "idle") : session.status,
      attempt: attemptOf(session),
      depth,
      parent,
      passing,
      forks: forks.length > 0,
    });
    for (const [index, fork] of forks.entries()) {
      place(fork, at, index < forks.length - 1 ? [...passing, depth] : passing);
    }
  };
  for (const root of roots) place(root, null, []);
  return rows;
}

// ---------------------------------------------------------------------------- keeping it true

/** What the open session's own log says of it, which is ahead of what was read of the family. */
export type OwnPart = Pick<
  FamilyMember,
  "id" | "status" | "head_seq" | "first_message" | "first_message_seq" | "first_run"
>;

const endingOf = (run: RunItem | null): RunEnding | null =>
  run && { status: run.status, verified: run.verified };

export function ownPart({
  id,
  transcript,
  outbox,
}: Pick<OpenSession, "id" | "transcript" | "outbox">): OwnPart {
  const { items, queued, run, lastSeq, forkedAtSeq } = transcript;
  const sent = [...items.filter((item): item is UserItem => item.kind === "user"), ...queued];
  const first = sent.find((message) => message.sentSeq > (forkedAtSeq ?? 0));
  // A message on its way to a session at rest is going to be the next event.
  const [coming] = run === null ? outbox : [];
  return {
    id,
    status: shownStatusOf(transcript),
    // As far as it matters here, a session has gone on for as long as something was said in it.
    head_seq: coming ? lastSeq + 1 : (sent.at(-1)?.sentSeq ?? 0),
    first_message: first?.text ?? coming?.text ?? null,
    first_message_seq: first?.sentSeq ?? (coming ? lastSeq + 1 : null),
    first_run: endingOf(first ? answerTo(transcript, first.sentSeq) : null),
  };
}

/** The family with the open session as its own log has it. */
export const withOwn = (family: SessionFamily, own: OwnPart): SessionFamily => ({
  ...family,
  sessions: family.sessions.map((member) =>
    member.id === own.id
      ? { ...member, ...own, head_seq: Math.max(member.head_seq, own.head_seq) }
      : member,
  ),
});

/** The family with a fork that was just made of the session whose log is `from`. */
export function withFork(
  family: SessionFamily,
  record: SessionRecord,
  message: string | null,
  from: Transcript,
): SessionFamily {
  const { tenant_id: _tenant, config: _config, ...session } = record;
  const fork: FamilyMember = {
    ...session,
    first_message: message,
    first_message_seq: message === null ? null : record.head_seq + 1,
    first_run: null,
    left_run: endingOf(answerTo(from, (record.forked_at_seq ?? 0) + 1)),
  };
  return { ...family, sessions: [...family.sessions, fork] };
}

/** What the server says now. A first message that is still on its way to it is not forgotten. */
export function reread(known: SessionFamily | null, read: SessionFamily): SessionFamily {
  const before = known ? membersOf(known) : new Map<string, FamilyMember>();
  return {
    ...read,
    sessions: read.sessions.map((member) => {
      const { first_message = null, first_message_seq = null } = before.get(member.id) ?? {};
      return member.first_message === null
        ? { ...member, first_message, first_message_seq }
        : member;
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
