// How a session stands, as a small mark and in a word: verified, a check that failed, still
// running. The marks differ in shape, so that none of them depends on its colour.

import type { ReactNode } from "react";
import type { Outcome } from "../state/family";
import "./pip.css";

const WORDS: Record<Outcome, string> = {
  verified: "verified",
  completed: "completed",
  check_failed: "check failed",
  failed: "failed",
  stalled: "stalled",
  budget_exhausted: "out of budget",
  cancelled: "stopped",
  queued: "queued",
  running: "running",
  waiting: "waiting for you",
  none: "no run yet",
  ended: "ended",
};

export const outcomeWords = (outcome: Outcome): string => WORDS[outcome];

const RING = <circle cx="5" cy="5" r="3.5" />;

/** `ok` and `bad` are for what went well and what did not, `live` and `warn` are the ring's. */
const MARKS: Record<Outcome, { tone?: "ok" | "bad" | "live" | "warn"; shape: ReactNode }> = {
  verified: {
    tone: "ok",
    shape: (
      <>
        <circle className="fill" cx="5" cy="5" r="4.25" />
        <path className="sign" d="m3.1 5.15 1.35 1.35 2.45-2.75" />
      </>
    ),
  },
  completed: { shape: <circle className="fill" cx="5" cy="5" r="3.5" /> },
  check_failed: { tone: "bad", shape: <path className="cross" d="m2 2 6 6m0-6-6 6" /> },
  failed: { tone: "bad", shape: RING },
  stalled: { tone: "bad", shape: RING },
  budget_exhausted: { tone: "bad", shape: RING },
  cancelled: {
    shape: <rect className="fill" x="1.75" y="1.75" width="6.5" height="6.5" rx="1" />,
  },
  queued: {
    shape: (
      <g className="fill">
        <circle cx="1.5" cy="5" r="1.1" />
        <circle cx="5" cy="5" r="1.1" />
        <circle cx="8.5" cy="5" r="1.1" />
      </g>
    ),
  },
  running: { tone: "live", shape: <path d="M5 1.5A3.5 3.5 0 1 1 1.5 5" /> },
  waiting: {
    tone: "warn",
    shape: (
      <>
        {RING}
        <circle className="fill" cx="5" cy="5" r="1.5" />
      </>
    ),
  },
  none: { shape: <circle className="dashed" cx="5" cy="5" r="3.5" /> },
  ended: { shape: <path d="M2 5h6" /> },
};

/** Pass `label` unless words beside the mark say the same. */
export function Pip({
  outcome,
  label,
  current,
}: {
  outcome: Outcome;
  label?: string;
  /** It stands for the session that is open. */
  current?: boolean;
}) {
  const { tone, shape } = MARKS[outcome];
  const mark = (
    <svg width="10" height="10" viewBox="0 0 10 10" fill="none" aria-hidden="true">
      {shape}
    </svg>
  );
  const drawn = { className: "pip", "data-tone": tone, "data-current": current || undefined };
  if (label === undefined) return <span {...drawn}>{mark}</span>;
  return (
    <span
      {...drawn}
      role="img"
      aria-label={label}
      aria-current={current || undefined}
      title={label}
    >
      {mark}
    </span>
  );
}
