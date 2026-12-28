// Columns, one for each day, stacked where a day has more than one kind of thing to count. The
// value of a day is read under the pointer or with the arrow keys, and all of them are in a table
// for a screen reader. Stacked kinds differ in pattern as well as in colour.

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useMedia } from "../useMedia";
import { labelled, niceScale, stack, sum } from "./shape";
import { formatCount, formatDay, formatTick, formatWeekday } from "./words";

export type Tone = "main" | "main-hatch" | "strong" | "warn" | "warn-hatch" | "bad";

export interface Kind {
  key: string;
  label: string;
  tone: Tone;
  values: number[];
}

/** The tones that are hatched, by the pattern they are filled with. */
const HATCHED: Partial<Record<Tone, string>> = {
  "main-hatch": "viz-hatch",
  "warn-hatch": "viz-hatch-warn",
};
/** In the user's own colours all inks are one, so these are told apart by patterns as well. */
const HATCHED_IN_OWN_COLORS: Partial<Record<Tone, string>> = {
  strong: "viz-hatch-strong",
  warn: "viz-dots",
  bad: "viz-grid",
};

function useFill(): (tone: Tone) => { fill: string } {
  const ownColors = useMedia("(forced-colors: active)");
  return (tone) => {
    const pattern = HATCHED[tone] ?? (ownColors ? HATCHED_IN_OWN_COLORS[tone] : undefined);
    return { fill: pattern ? `url(#${pattern})` : `var(--viz-${tone})` };
  };
}

/** Lines at a slant, two pixels of every four. */
function Hatch({ id, ink, turn }: { id: string; ink: string; turn: number }) {
  return (
    <pattern
      id={id}
      width="4"
      height="4"
      patternUnits="userSpaceOnUse"
      patternTransform={`rotate(${turn})`}
    >
      <rect width="2" height="4" style={{ fill: `var(--viz-${ink})` }} />
    </pattern>
  );
}

/** The patterns the columns are filled with. Drawn once on the page, for all the charts. */
export function Patterns() {
  return (
    <svg width="0" height="0" aria-hidden="true" className="patterns">
      <defs>
        <Hatch id="viz-hatch" ink="main" turn={45} />
        <Hatch id="viz-hatch-warn" ink="warn" turn={-45} />
        <Hatch id="viz-hatch-strong" ink="strong" turn={45} />
        <pattern id="viz-dots" width="4" height="4" patternUnits="userSpaceOnUse">
          <circle cx="2" cy="2" r="1.4" style={{ fill: "var(--viz-warn)" }} />
        </pattern>
        <pattern id="viz-grid" width="4" height="4" patternUnits="userSpaceOnUse">
          <path d="M0 1h4M1 0v4" strokeWidth="1.4" style={{ stroke: "var(--viz-bad)" }} />
        </pattern>
      </defs>
    </svg>
  );
}

function Swatch({ tone }: { tone: Tone }) {
  const fill = useFill();
  return (
    <svg className="swatch" width="10" height="10" aria-hidden="true">
      <rect width="10" height="10" rx="2" style={fill(tone)} />
    </svg>
  );
}

const TOP = 8;
const AXIS = 22;

/** The path of a column's top piece: square below, rounded above. */
function rounded(x: number, y: number, width: number, height: number): string {
  const r = Math.min(4, width / 2, height);
  return `M${x} ${y + height}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + width - r}Q${x + width} ${y} ${x + width} ${y + r}V${y + height}Z`;
}

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    setWidth(element.clientWidth);
    const watch = new ResizeObserver(() => setWidth(element.clientWidth));
    watch.observe(element);
    return () => watch.disconnect();
  }, []);
  return [ref, width] as const;
}

export function DayChart({
  title,
  days,
  kinds,
  note,
  empty,
  height = 160,
}: {
  title: string;
  days: string[];
  /** From the baseline up. With more than one, the legend switches each of them off and on. */
  kinds: Kind[];
  /** A line under the title, where there is no legend to say what is drawn. */
  note?: string;
  empty: string;
  height?: number;
}) {
  const [plot, width] = useWidth();
  const fill = useFill();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [at, setAt] = useState<number | null>(null);

  // A finger leaves no pointer behind, so a press elsewhere is what puts the reading away.
  useEffect(() => {
    if (at === null) return;
    const away = (event: PointerEvent) => {
      if (!plot.current?.contains(event.target as Node)) setAt(null);
    };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [at, plot]);

  const shown = kinds.filter((kind) => !hidden.has(kind.key));
  const totals = days.map((_, i) => sum(shown, (kind) => kind.values[i] ?? 0));
  const most = Math.max(0, ...totals);
  const { top, ticks } = niceScale(most);
  const left = Math.max(...ticks.map((tick) => formatTick(tick).length)) * 8 + 12;
  const inner = Math.max(0, width - left);
  const slot = days.length > 0 ? inner / days.length : 0;
  const bar = Math.min(24, Math.max(1, slot - (slot >= 8 ? 2 : 1)));
  const x = (i: number) => left + i * slot + (slot - bar) / 2;
  const y = (value: number) => TOP + height - (value / top) * height;
  const day = at === null ? null : Math.min(at, days.length - 1);

  const read = (i: number) => {
    const values = shown.map((kind) => `${kind.label} ${formatCount(kind.values[i] ?? 0)}`);
    return `${formatWeekday(days[i] ?? "")}: ${values.join(", ")}`;
  };

  const point = (clientX: number) => {
    const box = plot.current?.getBoundingClientRect();
    if (!box || slot <= 0) return;
    const i = Math.floor((clientX - box.left - left) / slot);
    setAt(i < 0 ? 0 : Math.min(i, days.length - 1));
  };

  return (
    <figure className="chart">
      <figcaption>
        <h3>{title}</h3>
        {kinds.length > 1 ? (
          <ul className="legend">
            {kinds.map((kind) => (
              <li key={kind.key}>
                <button
                  type="button"
                  aria-pressed={!hidden.has(kind.key)}
                  onClick={() => {
                    const next = new Set(hidden);
                    if (!next.delete(kind.key)) next.add(kind.key);
                    setHidden(next);
                  }}
                >
                  <Swatch tone={kind.tone} />
                  <span>{kind.label}</span>
                  <span className="legend-total">{formatCount(sum(kind.values, (v) => v))}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="chart-note">{note}</p>
        )}
      </figcaption>
      <div className="plot" ref={plot} style={{ height: TOP + height + AXIS }}>
        {/* The keyboard's way to the values: the arrow keys go from day to day. It is as large as
            the plot, unseen, and leaves the pointer to the drawing. */}
        <input
          type="range"
          className="day-keys"
          aria-label={`${title}, day by day`}
          aria-valuetext={days.length > 0 ? read(day ?? days.length - 1) : empty}
          min={0}
          max={Math.max(0, days.length - 1)}
          value={day ?? Math.max(0, days.length - 1)}
          onChange={(event) => setAt(Number(event.target.value))}
          onFocus={(event) => {
            if (event.target.matches(":focus-visible")) setAt(Number(event.target.value));
          }}
          onBlur={() => setAt(null)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setAt(null);
          }}
        />
        {width > 0 && (
          <svg
            width={width}
            height={TOP + height + AXIS}
            aria-hidden="true"
            onPointerMove={(event) => point(event.clientX)}
            onPointerDown={(event) => point(event.clientX)}
            onPointerLeave={(event) => {
              if (event.pointerType === "mouse") setAt(null);
            }}
          >
            {ticks.map((tick) => (
              <g key={tick}>
                <line
                  className={tick === 0 ? "base" : "grid"}
                  x1={left}
                  x2={width}
                  y1={Math.round(y(tick)) + 0.5}
                  y2={Math.round(y(tick)) + 0.5}
                />
                <text x={left - 8} y={y(tick) + 4} textAnchor="end">
                  {formatTick(tick)}
                </text>
              </g>
            ))}
            {day !== null && (
              <rect className="hot" x={left + day * slot} y={TOP} width={slot} height={height} />
            )}
            {days.map((date, i) => {
              const values = shown.map((kind) => kind.values[i] ?? 0);
              const segments = stack(values, height / top);
              return (
                <g key={date}>
                  {segments.map((segment, n) => {
                    const kind = shown[segment.series];
                    if (!kind) return null;
                    const head = TOP + height - segment.bottom - segment.height;
                    return n === segments.length - 1 ? (
                      <path
                        key={kind.key}
                        data-kind={kind.key}
                        d={rounded(x(i), head, bar, segment.height)}
                        style={fill(kind.tone)}
                      />
                    ) : (
                      <rect
                        key={kind.key}
                        data-kind={kind.key}
                        x={x(i)}
                        y={head}
                        width={bar}
                        height={segment.height}
                        style={fill(kind.tone)}
                      />
                    );
                  })}
                </g>
              );
            })}
            {labelled(days.length, inner).map((i) => (
              <text
                key={days[i]}
                x={i === days.length - 1 ? width : x(i) + bar / 2}
                y={TOP + height + 16}
                textAnchor={i === days.length - 1 ? "end" : "middle"}
              >
                {formatDay(days[i] ?? "")}
              </text>
            ))}
          </svg>
        )}
        {most === 0 && <p className="plot-empty">{shown.length > 0 ? empty : "All are hidden."}</p>}
        {day !== null && (
          <div
            className="tip"
            data-side={x(day) > width / 2 ? "left" : "right"}
            style={{ left: x(day) + (x(day) > width / 2 ? -8 : bar + 8) }}
            aria-hidden="true"
          >
            <p>{formatWeekday(days[day] ?? "")}</p>
            <ul>
              {shown.map((kind) => (
                <li key={kind.key}>
                  {kinds.length > 1 && <Swatch tone={kind.tone} />}
                  <strong>{formatCount(kind.values[day] ?? 0)}</strong>
                  <span>{kind.label}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      {/* A table does not give up its width, so the box around it is what is hidden. */}
      <div className="sr-only">
        <table>
          <caption>{title}</caption>
          <thead>
            <tr>
              <th scope="col">Day</th>
              {kinds.map((kind) => (
                <th key={kind.key} scope="col">
                  {kind.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {days.map((date, i) => (
              <tr key={date}>
                <th scope="row">{formatDay(date)}</th>
                {kinds.map((kind) => (
                  <td key={kind.key}>{formatCount(kind.values[i] ?? 0)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
