// Points in a session's log: what the log recorded of the workspace there, what had changed by
// then, and which event a step or a message ends at. All of it is read from the log alone.

import type { SessionEvent } from "../api/types";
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

export type Recorded = { state: "recorded"; snapshot: RecordedSnapshot } | NotRecorded;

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
 * What the session has changed by event `at`, or by its end when `at` is null: the workspace
 * there against the one the session began with. A fork began with the files of its fork point;
 * any other session began with an empty workspace.
 */
export function changesAt(transcript: Transcript, at: number | null): Changes {
  const start =
    transcript.forkedAtSeq === null
      ? null
      : snapshotAt(transcript.snapshots, transcript.forkedAtSeq);
  return between(start, recordAt(transcript, at ?? transcript.lastSeq));
}

/** What the events from `first` to `last` changed, for one answer of the agent. */
export function changesIn(transcript: Transcript, first: number, last: number): Changes {
  return between(snapshotAt(transcript.snapshots, first - 1), recordAt(transcript, last));
}

/**
 * The event a tool call ends at, or null while it has not ended. Files "at this step" and a
 * fork "from this step" are taken there: the tool row's own seq is where the call was asked for.
 */
export function endOfCall(events: readonly SessionEvent[], callId: string): number | null {
  for (let at = events.length - 1; at >= 0; at -= 1) {
    const event = events[at];
    if (event?.data.type === "tool.completed" && event.data.call_id === callId) return event.seq;
  }
  return null;
}

/**
 * The event before the one that brought in the user's message, or null when the log does not
 * have the message. A fork that sends the message again in other words ends there. The
 * message's seq in the transcript is not that point: it is where the message was delivered,
 * inside the run it started.
 */
export function beforeMessage(events: readonly SessionEvent[], messageId: string): number | null {
  const sent = events.find(
    (event) => event.data.type === "user.message" && event.data.message_id === messageId,
  );
  return sent ? sent.seq - 1 : null;
}
