// The panel's sentences about a point of the session: where it is ("after step 3 of the second
// run", read from the folded log alone) and why there is nothing to list for it.

import { runWords } from "../../format";
import type { Changes, NotRecorded } from "../../state/points";
import type { RunItem, StepItem, ToolItem, Transcript } from "../../state/transcript";

/**
 * The call's result is in the log by event `at`. `endSeq` is one event later for a call whose
 * result was followed by a record of the workspace.
 */
function overBy(tool: ToolItem, at: number): boolean {
  if (tool.endSeq === null) return false;
  // A delegation's record came from its sub-agent's calls, before its own result.
  const followed =
    tool.name !== "delegate" && (tool.snapshotId !== null || tool.notRecorded !== null);
  return tool.endSeq - (followed ? 1 : 0) <= at;
}

/** When event `at` was, as the end of "Files as they were …". */
export function describePoint(transcript: Transcript, at: number): string {
  let step: StepItem | null = null;
  let ended: RunItem | null = null;
  let callsOver = true;
  for (const item of transcript.items) {
    // A sub-agent numbers its own steps: the point is named by the agent's.
    if ((item.kind === "step" || item.kind === "tool") && item.delegation !== null) continue;
    if (item.kind === "step") {
      if (item.seq > at) break;
      step = item;
      callsOver = true;
    } else if (item.kind === "run") {
      if (item.seq <= at) ended = item;
    } else if (item.kind === "tool" && step !== null && !overBy(item, at)) {
      callsOver = false;
    }
  }
  if (step === null) return "before the agent's first step";
  const many = transcript.runCount > 1;
  if (ended?.runNo === step.runNo) {
    return many ? `at the end of ${runWords(step.runNo)}` : "at the end of the run";
  }
  const when = callsOver ? "after" : "during";
  return `${when} step ${step.stepNo}${many ? ` of ${runWords(step.runNo)}` : ""}`;
}

/** What stands in place of a list of files. */
export interface Absence {
  text: string;
  /** The all-files tab has what this one cannot show, so a button to it comes with the text. */
  allFiles: boolean;
}

/**
 * What the panel shows: the files as they are now, the files of one step, or the files of the
 * point the whole view is rewound to.
 */
export type Shows = "latest" | "step" | "rewound";

/** What the all-files tab says for a point whose files were not recorded. */
export function noFiles(state: NotRecorded["state"], shows: Shows): Absence {
  const back = shows === "rewound" ? "Go back to now" : "Go back to the latest files";
  if (state === "nothing_yet") {
    return {
      text: `The workspace had not been recorded yet at this point: the agent had not changed a file. ${back}, or open the files of a later step.`,
      allFiles: false,
    };
  }
  const why =
    state === "too_large"
      ? "The workspace was too large to record at this point"
      : "Recording the workspace failed at this point";
  return {
    text: `${why}, so there are no files to show for it. ${back}, or open the files of another step.`,
    allFiles: false,
  };
}

/**
 * What the changes tab says when there is no list of changes. `records`: the session records its
 * workspace.
 */
export function noChanges(
  state: Exclude<Changes["state"], "range">,
  shows: Shows,
  records: boolean,
): Absence {
  if (shows !== "latest") {
    return state === "too_large" || state === "failed"
      ? noFiles(state, shows)
      : { text: "No file had changed at this point.", allFiles: false };
  }
  if (state === "unchanged") {
    return {
      text: "No changes. The files are as they were when the session began.",
      allFiles: false,
    };
  }
  if (state === "nothing_yet" && records) {
    return {
      text: "No changes yet. The files the agent changes are listed here.",
      allFiles: false,
    };
  }
  const why =
    state === "nothing_yet"
      ? "This session does not record the workspace, so its changes"
      : state === "too_large"
        ? "The workspace is too large to record, so its changes"
        : "Recording the workspace failed after the last change, so the changes";
  return {
    text: `${why} cannot be listed. All files shows the files as they are now.`,
    allFiles: true,
  };
}
