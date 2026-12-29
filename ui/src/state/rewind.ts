// Rewinding the view of the open session to an earlier point of its log. Nothing in the session
// changes: the thread shows what had happened by then, the files panel shows the files as they
// were, and a message sent from there continues in a fork. The points one can go back to are
// read from the log alone: before each message, after each call the workspace was recorded
// after, and the end of each run.

import { create } from "zustand";
import { ordinal, runWords } from "../format";
import { paneBesideFiles } from "../layout";
import { useApp } from "./app";
import { loadRailOpen } from "./settings";
import type { Block, Entry } from "./thread";
import type { StepItem, Transcript } from "./transcript";

export interface Point {
  /** The event the view goes back to. The files are the ones the log holds there. */
  seq: number;
  /** Where that is, as the end of "Rewound to …". */
  where: string;
}

/** Of two points at one event, the one that says more about where it is names it. */
const RANK = { message: 0, call: 1, run: 2 } as const;

function listPoints(transcript: Transcript): Point[] {
  const { items, runCount, lastSeq } = transcript;
  const ofRun = (runNo: number) => (runCount > 1 ? ` of ${runWords(runNo)}` : "");

  // A step that proposed several calls is named together with the call.
  const proposed = new Map<StepItem, number>();
  let step: StepItem | null = null;
  for (const item of items) {
    if ((item.kind === "step" || item.kind === "tool") && item.delegation !== null) continue;
    if (item.kind === "step") step = item;
    else if (item.kind === "tool" && item.origin === "model" && step) {
      proposed.set(step, (proposed.get(step) ?? 0) + 1);
    }
  }

  const found = new Map<number, { where: string; rank: number }>();
  const put = (seq: number, rank: number, where: string) => {
    if ((found.get(seq)?.rank ?? -1) < rank) found.set(seq, { where, rank });
  };
  let messages = 0;
  let callNo = 0;
  step = null;
  for (const item of items) {
    // A sub-agent's work has no point of its own: the delegation it is part of has one.
    if ((item.kind === "step" || item.kind === "tool") && item.delegation !== null) continue;
    if (item.kind === "user") {
      messages += 1;
      // As for `editSeq` in thread.ts: a message sent into a run has no point before it.
      if (!item.sentDuringRun) {
        const nth = ordinal(messages);
        const which = nth ? `your ${nth} message` : `message ${messages}`;
        put(item.sentSeq - 1, RANK.message, messages === 1 ? "the start" : `before ${which}`);
      }
    } else if (item.kind === "step") {
      step = item;
      callNo = 0;
    } else if (item.kind === "tool") {
      const by = item.origin === "model" ? step : null;
      if (by) callNo += 1;
      if (item.snapshotId === null || item.endSeq === null) continue;
      const call = by && (proposed.get(by) ?? 1) > 1 ? `call ${callNo} of ` : "";
      put(
        item.endSeq,
        RANK.call,
        by ? `${call}step ${by.stepNo}${ofRun(by.runNo)}` : "a call the harness made",
      );
    } else if (item.kind === "run") {
      put(
        item.seq,
        RANK.run,
        runCount > 1 ? `the end of ${runWords(item.runNo)}` : "the end of the run",
      );
    }
  }

  // The end of the log is now, not a point to go back to.
  return [...found]
    .filter(([seq]) => seq < lastSeq)
    .sort(([a], [b]) => a - b)
    .map(([seq, { where }]) => ({ seq, where }));
}

const listed = new WeakMap<Transcript, Point[]>();

/** The earlier points of a session, oldest first. */
export function pointsOf(transcript: Transcript): Point[] {
  let points = listed.get(transcript);
  if (!points) {
    points = listPoints(transcript);
    listed.set(transcript, points);
  }
  return points;
}

/** Where event `seq` is, in words. */
export const whereOf = (points: readonly Point[], seq: number): string =>
  points.find((point) => point.seq === seq)?.where ?? "an earlier point";

/**
 * The point one step back or one step forward from `at`, where null is now. A step forward
 * from the newest point arrives at now. A step back from the oldest stays on it.
 */
export function stepFrom(points: readonly Point[], at: number | null, by: -1 | 1): number | null {
  if (by === 1) return at === null ? null : (points.find((point) => point.seq > at)?.seq ?? null);
  return points.findLast((point) => at === null || point.seq < at)?.seq ?? at;
}

/**
 * How a block of the thread lies to event `seq`: all of it had happened by then, none of it
 * had, or (`split`) the agent was in the middle of it.
 */
export function relationOf(block: Block, seq: number): "past" | "future" | "split" {
  if (block.kind === "user") {
    // A message is said when it is sent. One sent into a run stands where it was delivered.
    const said = block.editSeq === null ? block.seq : block.editSeq + 1;
    return said !== null && said <= seq ? "past" : "future";
  }
  if (block.kind === "fork") return block.atSeq <= seq ? "past" : "future";
  if (block.kind === "notes") return block.seq <= seq ? "past" : "future";
  if (block.seqStart === null || block.seqStart > seq) return "future";
  // What a block at work is doing now comes after every point, though all it has logged may not.
  if (block.status !== null || block.seqEnd === null) return "split";
  return block.seqEnd <= seq ? "past" : "split";
}

/**
 * Whether a line of an agent's work had happened by event `seq`. A call has when it is over:
 * one step can propose several, and those after the point were asked for before it.
 */
export function happenedBy(entry: Entry, seq: number): boolean {
  if (entry.kind !== "tool") return entry.seq <= seq;
  return entry.item.endSeq !== null && entry.item.endSeq <= seq;
}

/** Rewinding opens the files only where the conversation keeps a pane at least this wide. */
const PANE_MIN = 540;

/** How long each point stays on screen while the session is played again. */
const REPLAY_MS = 1200;

interface RewindState {
  /** The event the view is rewound to. Null is now. */
  at: number | null;
  /** The view is walking forward to now by itself, a point at a time. */
  playing: boolean;
  /** Rewinding opened the files panel, so going back to now closes it again. */
  broughtFiles: boolean;
  /** Rewind to event `seq`. An event at the end of the log is now. */
  to: (seq: number) => void;
  /** One point back or forward. Forward from the newest point is now. */
  step: (by: -1 | 1) => void;
  now: () => void;
  /** Walk forward from here to now, one point at a time. */
  play: () => void;
  stop: () => void;
}

export const useRewind = create<RewindState>()((set, get) => {
  let timer: ReturnType<typeof setTimeout> | undefined;

  const points = (): Point[] => {
    const open = useApp.getState().open;
    return open ? pointsOf(open.transcript) : [];
  };

  const halt = () => {
    clearTimeout(timer);
    timer = undefined;
  };

  const move = (at: number | null) => {
    const before = get().at;
    if (at === before) return;
    const app = useApp.getState();
    if (at === null) {
      halt();
      const { broughtFiles } = get();
      set({ at: null, playing: false, broughtFiles: false });
      if (broughtFiles) app.closeFiles();
      app.followFiles(null);
      useApp.setState({ announcement: "Back to now." });
      return;
    }
    set({ at });
    // The files open beside the conversation at the point, if that leaves the conversation
    // enough room. If not, they wait at the point for when they are asked for.
    const room = paneBesideFiles(window.innerWidth, loadRailOpen());
    if (before === null && !app.files.open && room >= PANE_MIN) {
      set({ broughtFiles: true });
      app.showFiles(at);
    } else app.followFiles(at);
    useApp.setState({ announcement: `Rewound to ${whereOf(points(), at)}.` });
  };

  const advance = () => {
    const next = stepFrom(points(), get().at, 1);
    move(next);
    timer = next === null ? undefined : setTimeout(advance, REPLAY_MS);
  };

  useApp.subscribe((app, before) => {
    if (get().at === null) return;
    if (app.open?.id !== before.open?.id) {
      // Another session is open: its view starts at its own end.
      halt();
      set({ at: null, playing: false, broughtFiles: false });
    } else if (app.files.at === null && before.files.at !== null) {
      // The panel was asked for the latest files, and the conversation goes there with it.
      set({ broughtFiles: false });
      move(null);
    } else if (!app.files.open && get().broughtFiles) {
      // The user closed the panel. If it opens again, it is theirs and stays.
      set({ broughtFiles: false });
    }
  });

  return {
    at: null,
    playing: false,
    broughtFiles: false,

    to: (seq) => {
      const open = useApp.getState().open;
      if (open) move(seq < open.transcript.lastSeq ? seq : null);
    },

    step: (by) => move(stepFrom(points(), get().at, by)),

    now: () => move(null),

    play: () => {
      if (get().at === null || get().playing) return;
      set({ playing: true });
      timer = setTimeout(advance, REPLAY_MS);
    },

    stop: () => {
      halt();
      set({ playing: false });
    },
  };
});
