import { describe, expect, it } from "vitest";
import type { EventData } from "../../api/types";
import { call, ev, foldEvents, log } from "../../state/fixtures.test-util";
import { describePoint, noChanges, noFiles } from "./point";

/** A run of two steps: the first edits a file, the second answers. */
const run = (n: number): EventData[] => [
  ev.user(`m${n}`, "do it"),
  ev.runStarted(`r${n}`),
  ev.delivered(`m${n}`),
  ev.modelRequested(`c${n}a`, `r${n}`, 1),
  ev.modelCompleted(`c${n}a`, ""),
  ev.toolRequested(call(`t${n}`, "edit_file")),
  ev.toolStarted(`t${n}`),
  ev.toolCompleted(`t${n}`, true),
  ev.snapshot(`snap_${n}`, `t${n}`),
  ev.modelRequested(`c${n}b`, `r${n}`, 2),
  ev.modelCompleted(`c${n}b`, "Done."),
  ev.runCompleted(`r${n}`),
];

// Event 1 creates the session. Run 1 is events 2 to 13: step 1 is asked for at 5, its call
// starts at 8, ends at 9 and is recorded at 10; step 2 is asked for at 11; the run ends at 13.
// Run 2 is events 14 to 25, each twelve later.
const oneRun = foldEvents(log(ev.created(), ...run(1)));
const twoRuns = foldEvents(log(ev.created(), ...run(1), ...run(2)));

describe("where a point is, in words", () => {
  it("names the step, and the run when the session has more than one", () => {
    expect(describePoint(oneRun, 10)).toBe("after step 1");
    expect(describePoint(twoRuns, 10)).toBe("after step 1 of the first run");
    expect(describePoint(twoRuns, 22)).toBe("after step 1 of the second run");
  });

  it("says during for a step whose call has not ended there", () => {
    expect(describePoint(oneRun, 8)).toBe("during step 1");
    expect(describePoint(oneRun, 9)).toBe("after step 1");
  });

  it("says the end of the run from the event that ends it", () => {
    expect(describePoint(oneRun, 12)).toBe("after step 2");
    expect(describePoint(oneRun, 13)).toBe("at the end of the run");
    expect(describePoint(twoRuns, 13)).toBe("at the end of the first run");
    expect(describePoint(twoRuns, 15)).toBe("at the end of the first run");
    expect(describePoint(twoRuns, 25)).toBe("at the end of the second run");
  });

  it("says so when the agent had not taken a step", () => {
    expect(describePoint(oneRun, 3)).toBe("before the agent's first step");
  });

  it("counts in figures past the tenth run", () => {
    const eleven = foldEvents(
      log(ev.created(), ...Array.from({ length: 11 }, (_, at) => run(at + 1)).flat()),
    );
    expect(describePoint(eleven, 1 + 10 * 12 + 9)).toBe("after step 1 of run 11");
  });
});

describe("what is said when there are no files to list", () => {
  it("gives the reason and the way back for a point that was not recorded", () => {
    expect(noFiles("too_large", "step").text).toContain("too large to record");
    expect(noFiles("failed", "step").text).toContain("Recording the workspace failed");
    expect(noFiles("nothing_yet", "step").text).toContain("had not been recorded yet");
    for (const state of ["too_large", "failed", "nothing_yet"] as const) {
      expect(noFiles(state, "step").text).toContain("Go back to the latest files, or");
    }
    expect(noChanges("failed", "step", true)).toEqual(noFiles("failed", "step"));
  });

  it("calls the way back what the bar of a rewound view calls it", () => {
    for (const state of ["too_large", "failed", "nothing_yet"] as const) {
      expect(noFiles(state, "rewound").text).toContain("Go back to now, or");
    }
    expect(noChanges("failed", "rewound", true)).toEqual(noFiles("failed", "rewound"));
  });

  it("says that nothing changed where nothing is missing", () => {
    for (const shows of ["step", "rewound"] as const) {
      expect(noChanges("nothing_yet", shows, true).text).toBe("No file had changed at this point.");
      expect(noChanges("unchanged", shows, true).text).toBe("No file had changed at this point.");
    }
    expect(noChanges("unchanged", "latest", true).allFiles).toBe(false);
    expect(noChanges("nothing_yet", "latest", true).allFiles).toBe(false);
  });

  it("points to all files when the changes of the latest files cannot be listed", () => {
    expect(noChanges("too_large", "latest", true).allFiles).toBe(true);
    expect(noChanges("failed", "latest", true).allFiles).toBe(true);
    const unrecorded = noChanges("nothing_yet", "latest", false);
    expect(unrecorded.allFiles).toBe(true);
    expect(unrecorded.text).toContain("does not record the workspace");
  });
});
