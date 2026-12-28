// The headline numbers: who uses the server, and what happens on it today.

import type { ReactNode } from "react";
import { Ring } from "../components/Ring";
import { formatTokens } from "../format";
import { completion } from "./shape";
import type { Overview, Series } from "./types";
import { formatCount, formatShare, formatUserShare, plural } from "./words";

function Tile({
  label,
  value,
  exact,
  live,
  children,
}: {
  label: string;
  value: string;
  /** The number in full, where the value is shortened. */
  exact?: number;
  live?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="tile">
      <dt>{label}</dt>
      <dd className="value" title={exact === undefined ? undefined : exact.toLocaleString("en-US")}>
        {live && <Ring state="live" />}
        {value}
      </dd>
      <dd className="sub">{children}</dd>
    </div>
  );
}

export function Tiles({ overview, series }: { overview: Overview; series: Series | null }) {
  const { users, sessions, today } = overview;
  const ofUsers = (active: number) =>
    users.total > 0 ? `${formatUserShare(active, users.total)} of users` : "No users yet";
  const tokens = today.prompt_tokens + today.completion_tokens;
  // The range that was asked for is the one the days came for, until the next ones arrive.
  const done = series && completion(series.days);
  const ofEnded =
    done && (done.ended > 0 ? `of ${plural(done.ended, "run")} that ended` : "No run yet");
  return (
    <section aria-label="Headline numbers">
      <dl className="tiles">
        <Tile label="Users" value={formatCount(users.total)} exact={users.total}>
          {users.new_7d > 0 ? `+${formatCount(users.new_7d)}` : "No new ones"} in 7 days
        </Tile>
        <Tile label="Active today" value={formatCount(users.active_today)}>
          {ofUsers(users.active_today)}
        </Tile>
        <Tile label="Active in 7 days" value={formatCount(users.active_7d)}>
          {ofUsers(users.active_7d)}
        </Tile>
        <Tile label="Active in 30 days" value={formatCount(users.active_30d)}>
          {ofUsers(users.active_30d)}
        </Tile>
        <Tile label="Active now" value={formatCount(users.active_now)} live={users.active_now > 0}>
          {plural(sessions.running, "session")} running, {formatCount(sessions.queued)} queued
        </Tile>
        <Tile label="Runs today" value={formatCount(today.runs)} exact={today.runs}>
          {plural(today.sessions, "new session")}
        </Tile>
        <Tile label="Tokens today" value={formatTokens(tokens)} exact={tokens}>
          {formatTokens(today.prompt_tokens)} read, {formatTokens(today.completion_tokens)} written
        </Tile>
        <Tile
          label={series ? `Completed, ${series.days.length} days` : "Completed"}
          value={done ? formatShare(done.completed, done.ended) : "–"}
        >
          {ofEnded ?? " "}
        </Tile>
      </dl>
      <p className="about">
        A user is active on a day when they started a session or a run that day. Active now means
        they have a session that is queued or running. Days are in UTC.
      </p>
    </section>
  );
}
