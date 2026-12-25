// Points in a session's log: what the log recorded of the workspace there and what had changed
// by then. All of it is read from the log alone. Where a step or a message ends is in the
// thread's blocks (`thread.ts`: `afterSeq`, `editSeq`, `forkSeq`).

import {
  isRecorded,
  type RecordedSnapshot,
  type Snapshot,
  snapshotAt,
  type Transcript,
} from "./transcript";

/** Why there are no files to show for a point. */
export type NotRecorded =
  /** Recording was tried at event `seq`, and the workspace was over the size limit or it failed. */
  | { state: "too_large" | "failed"; seq: number }
  /** Nothing had changed the workspace by then, or the session does not record it. */
  | { state: "nothing_yet" };

type Recorded = { state: "recorded"; snapshot: RecordedSnapshot } | NotRecorded;

/** Where files are read from: a snapshot, or the workspace as it is now. */
export type Source =
  | { from: "snapshot"; id: string }
  /** `revision` changes when the files may have: it is what a cached listing is good for. */
  | { from: "live"; revision: string };

export type Files = { state: "readable"; source: Source } | NotRecorded;

export type Changes =
  /** Compare snapshot `from`, or the empty workspace when it is null, with snapshot `to`. */
  { state: "range"; from: string | null; to: string } | { state: "unchanged" } | NotRecorded;

const notRecorded = (snapshot: Snapshot): NotRecorded => ({
  state: snapshot.reason === "too_large" ? "too_large" : "failed",
  seq: snapshot.seq,
});

/**
 * The newest record of the workspace at event `seq`. The record of a call follows the call's
 * result as the next event, so the event after `seq` counts when it is a record: "after this
 * step" means the files that step left, which is also how the server reads a fork point.
 */
const recordAt = (transcript: Transcript, seq: number): Snapshot | null =>
  snapshotAt(transcript.snapshots, seq + 1);

/** What the log recorded of the workspace at event `at`, or at its end when `at` is null. */
export function recordedAt(transcript: Transcript, at: number | null): Recorded {
  const snapshot = recordAt(transcript, at ?? transcript.lastSeq);
  if (snapshot === null) return { state: "nothing_yet" };
  return isRecorded(snapshot) ? { state: "recorded", snapshot } : notRecorded(snapshot);
}

/**
 * Where the files of a point are read from. The end of the log is the workspace as it is now.
 * Its revision moves when the log records the workspace or a run ends, so a listing of it is
 * asked for again then and not at every event.
 */
export function filesAt(transcript: Transcript, at: number | null): Files {
  if (at === null) {
    const runsEnded = transcript.runCount - (transcript.run ? 1 : 0);
    const revision = `${transcript.snapshots.length}.${runsEnded}`;
    return { state: "readable", source: { from: "live", revision } };
  }
  const recorded = recordedAt(transcript, at);
  if (recorded.state !== "recorded") return recorded;
  return { state: "readable", source: { from: "snapshot", id: recorded.snapshot.id } };
}

function between(from: Snapshot | null, to: Snapshot | null): Changes {
  if (to === null) return { state: "nothing_yet" };
  if (!isRecorded(to)) return notRecorded(to);
  if (from === null) return { state: "range", from: null, to: to.id };
  if (!isRecorded(from)) return notRecorded(from);
  return from.id === to.id ? { state: "unchanged" } : { state: "range", from: from.id, to: to.id };
}

/**
 * The record of the files the session began with. A fork began with the files of its fork
 * point. Any other session began with what its log recorded before its first message, which on
 * the server is nothing: a workspace starts empty.
 */
function startOf(transcript: Transcript): Snapshot | null {
  const { snapshots, forkedAtSeq, items, queued, lastSeq } = transcript;
  if (forkedAtSeq !== null) return snapshotAt(snapshots, forkedAtSeq);
  const firstMessage = Math.min(items[0]?.seq ?? lastSeq + 1, queued[0]?.seq ?? lastSeq + 1);
  return snapshotAt(snapshots, firstMessage - 1);
}

/**
 * What the session has changed by event `at`, or by its end when `at` is null: the workspace
 * there against the one the session began with.
 */
export function changesAt(transcript: Transcript, at: number | null): Changes {
  return between(startOf(transcript), recordAt(transcript, at ?? transcript.lastSeq));
}
