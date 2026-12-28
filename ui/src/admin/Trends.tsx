// What happened over time, for the range the admin picks.

import { formatTokens } from "../format";
import { DayChart } from "./DayChart";
import { OUTCOMES, sum } from "./shape";
import type { Series } from "./types";
import { formatCount, formatDay } from "./words";
import "../components/popup.css";

const RANGES = [7, 30, 90];

export function Trends({
  series,
  failed,
  days,
  onDays,
}: {
  series: Series | null;
  failed: boolean;
  days: number;
  onDays: (days: number) => void;
}) {
  return (
    <section aria-labelledby="trends-title">
      <div className="section-head">
        <h2 id="trends-title">Over time</h2>
        <fieldset className="segmented">
          <legend className="sr-only">Range</legend>
          {RANGES.map((range) => (
            <label key={range}>
              <input
                type="radio"
                name="range"
                checked={days === range}
                onChange={() => onDays(range)}
              />
              <span>{range} days</span>
            </label>
          ))}
        </fieldset>
        {failed && series !== null && (
          <p className="section-note" role="status">
            Not updating
          </p>
        )}
      </div>
      {series === null ? (
        <p className="section-note" role="status">
          {failed ? "These could not be read. The page goes on trying." : "Reading…"}
        </p>
      ) : (
        <Charts series={series} />
      )}
    </section>
  );
}

function Charts({ series }: { series: Series }) {
  const dates = series.days.map((day) => day.day);
  const range = series.days.length;
  const most = series.days.reduce(
    (best, day) => (day.active_users > (best?.active_users ?? 0) ? day : best),
    series.days[0],
  );
  const joined = sum(series.days, (day) => day.new_users);
  const tokens = sum(series.days, (day) => day.prompt_tokens + day.completion_tokens);
  return (
    <div className="charts">
      <DayChart
        title="Active users per day"
        days={dates}
        kinds={[
          {
            key: "active_users",
            label: "Active users",
            tone: "main",
            values: series.days.map((day) => day.active_users),
          },
        ]}
        note={
          most && most.active_users > 0
            ? `At most ${formatCount(most.active_users)}, on ${formatDay(most.day)}`
            : ""
        }
        empty={`No active users in these ${range} days.`}
      />
      <DayChart
        title="New users per day"
        days={dates}
        kinds={[
          {
            key: "new_users",
            label: "New users",
            tone: "main",
            values: series.days.map((day) => day.new_users),
          },
        ]}
        note={joined > 0 ? `${formatCount(joined)} in these ${range} days` : ""}
        empty={`No new users in these ${range} days.`}
      />
      <DayChart
        title="Runs per day, by how they ended"
        days={dates}
        kinds={OUTCOMES.map(({ key, label, tone }) => ({
          key,
          label,
          tone,
          values: series.days.map((day) => day[key]),
        }))}
        empty={`No runs in these ${range} days.`}
      />
      <DayChart
        title={tokens > 0 ? `Tokens per day, ${formatTokens(tokens)} in all` : "Tokens per day"}
        days={dates}
        kinds={[
          {
            key: "prompt_tokens",
            label: "Read",
            tone: "main",
            values: series.days.map((day) => day.prompt_tokens),
          },
          {
            key: "completion_tokens",
            label: "Written",
            tone: "strong",
            values: series.days.map((day) => day.completion_tokens),
          },
        ]}
        empty={`No tokens in these ${range} days.`}
      />
    </div>
  );
}
