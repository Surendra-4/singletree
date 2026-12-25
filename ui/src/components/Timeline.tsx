// The scrubber: one tick per event of the session. Moving the handle shows the transcript and
// the workspace as they were at that event; "Fork from here" starts a new session from it.

import { useEffect, useMemo, useRef, useState } from "react";
import { formatClock, sectionWords, type Tick, type TickKind } from "../format";
import { useApp } from "../state/app";
import { Icon } from "./Icon";

/** Half the width of the range input's thumb, so ticks sit exactly where the thumb's centre goes. */
const PAD = 8;
const BASE = 34;
const HEIGHT: Record<TickKind, number> = {
  run: 22,
  step: 13,
  user: 13,
  tool: 8,
  harness: 13,
  wait: 13,
  fail: 13,
  snapshot: 0,
  unrecorded: 0,
  minor: 4,
};
/** Where event `seq` of `head` sits along a track `width` px wide. */
const position = (seq: number, head: number, width: number) =>
  PAD + (head <= 1 ? 0 : ((seq - 1) / (head - 1)) * Math.max(0, width - 2 * PAD));

const DRAWN: TickKind[] = ["minor", "tool", "step", "user", "run", "harness", "wait", "fail"];

export function Timeline({
  ticks,
  scrubSeq,
  showWorkspaceButton,
  onWorkspace,
  forkBlocked,
}: {
  /** Why the position cannot be forked (its workspace was not recorded), or null when it can. */
  forkBlocked: string | null;
  /** One per event of the session, in order. */
  ticks: Tick[];
  scrubSeq: number | null;
  /** The workspace panel is a sheet at this width and needs a button to open it. */
  showWorkspaceButton: boolean;
  onWorkspace: () => void;
}) {
  const scrubTo = useApp((s) => s.scrubTo);
  const forkAt = useApp((s) => s.forkAt);
  const track = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [forking, setForking] = useState(false);
  const [refused, setRefused] = useState<{ at: number; why: string } | null>(null);
  const head = ticks.length;
  const at = scrubSeq ?? head;
  const current: Tick | undefined = ticks[at - 1];

  useEffect(() => {
    const element = track.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry?.contentRect.width ?? 0));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const x = (seq: number) => position(seq, head, width);

  const drawing = useMemo(() => {
    // Half a pixel past a whole one, so a 1 px stroke lands on one row of pixels.
    const place = (seq: number) => Math.round(position(seq, head, width)) + 0.5;
    const paths = new Map<TickKind, string>();
    const snapshots: { x: number; recorded: boolean }[] = [];
    const runs: { x: number; label: string }[] = [];
    let lastLabel = -100;
    for (const tick of ticks) {
      const px = place(tick.seq);
      if (tick.kind === "snapshot" || tick.kind === "unrecorded")
        snapshots.push({ x: px, recorded: tick.kind === "snapshot" });
      else
        paths.set(tick.kind, `${paths.get(tick.kind) ?? ""}M${px} ${BASE}v${-HEIGHT[tick.kind]}`);
      if (tick.runNo !== null && px - lastLabel > 22) {
        runs.push({ x: px, label: String(tick.runNo) });
        lastLabel = px;
      }
    }
    return { paths, snapshots, runs };
  }, [ticks, head, width]);

  const fork = () => {
    setForking(true);
    void forkAt(at)
      .then((why) => setRefused(why === null ? null : { at, why }))
      .finally(() => setForking(false));
  };
  // What the server said when it refused a fork, shown while the handle is still on that event.
  const forkRefused = refused?.at === at ? refused.why : null;

  if (head < 2) {
    return (
      <section className="timeline" aria-label="Timeline">
        <p className="timeline-empty">
          The timeline fills in as the session runs: one tick per event, so you can go back to any
          of them.
        </p>
      </section>
    );
  }

  return (
    <section className={`timeline${scrubSeq === null ? "" : " is-scrubbed"}`} aria-label="Timeline">
      <div className="timeline-track" ref={track}>
        {width > 0 && (
          <svg className="timeline-ticks" width={width} height="44" aria-hidden="true">
            {scrubSeq !== null && (
              <rect className="tl-past" x="0" y="0" width={x(at)} height="44" />
            )}
            <path className="tl-base" d={`M${PAD} ${BASE + 0.5}H${width - PAD}`} />
            {DRAWN.map((kind) => {
              const d = drawing.paths.get(kind);
              return d ? <path key={kind} className={`tl-${kind}`} d={d} /> : null;
            })}
            {drawing.snapshots.map((mark) => (
              <rect
                key={mark.x}
                className={mark.recorded ? "tl-snapshot" : "tl-unrecorded"}
                x={mark.x - 2.5}
                y={BASE + 4}
                width="5"
                height="5"
              />
            ))}
            {drawing.runs.map((run) => (
              <text key={run.x} className="tl-label" x={run.x + 4} y="10">
                {run.label}
              </text>
            ))}
          </svg>
        )}
        <span
          className="timeline-handle"
          style={{ transform: `translateX(${Math.round(x(at))}px)` }}
        />
        <input
          type="range"
          className="timeline-range"
          aria-label="Session timeline"
          aria-valuetext={`Event ${at} of ${head}${current ? `: ${current.label}` : ""}`}
          min={1}
          max={head}
          step={1}
          value={at}
          onChange={(event) => scrubTo(Number(event.target.value))}
        />
      </div>
      <div className="timeline-bar">
        <button
          type="button"
          className="icon-btn"
          aria-label="Previous event"
          title="Previous event"
          disabled={at <= 1}
          onClick={() => scrubTo(at - 1)}
        >
          <span className="flip">
            <Icon name="chevron" size={14} />
          </span>
        </button>
        <button
          type="button"
          className="icon-btn"
          aria-label="Next event"
          title="Next event"
          disabled={at >= head}
          onClick={() => scrubTo(at + 1)}
        >
          <Icon name="chevron" size={14} />
        </button>
        <p className="timeline-readout">
          {current?.section && (
            <span className="num timeline-section">{sectionWords(current.section)}</span>
          )}
          <span className="num timeline-count">
            event {at} of {head}
          </span>
          {current && (
            <>
              <span className="timeline-label">{current.label}</span>
              <time className="num timeline-clock" dateTime={current.ts}>
                {formatClock(current.ts)}
              </time>
            </>
          )}
        </p>
        {showWorkspaceButton && (
          <button type="button" className="btn" onClick={onWorkspace}>
            <Icon name="layers" size={14} />
            Workspace
          </button>
        )}
        <button
          type="button"
          className="btn"
          disabled={forking || forkBlocked !== null}
          onClick={fork}
          aria-label={`Fork from here${current?.section ? `, ${sectionWords(current.section)}` : ""}`}
          title="Start a new session from this point"
        >
          <Icon name="fork" size={14} />
          {forking
            ? "Forking…"
            : current?.section
              ? `Fork from ${current.section}`
              : "Fork from here"}
        </button>
        {(forkBlocked ?? forkRefused) && (
          <p className="timeline-note" role="status">
            {forkBlocked ?? forkRefused}
          </p>
        )}
        <ul className="timeline-key" aria-label="Key to the marks">
          <li>
            <span className="key-tick key-harness" />
            Harness note
          </li>
          <li>
            <span className="key-tick key-wait" />
            Needs you
          </li>
          <li>
            <span className="key-tick key-fail" />
            Failed
          </li>
          <li>
            <span className="key-square" />
            Snapshot
          </li>
          <li>
            <span className="key-square key-hollow" />
            Not recorded
          </li>
        </ul>
      </div>
    </section>
  );
}
