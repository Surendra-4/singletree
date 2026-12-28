// One user, one press away from their row: today against the daily limits, 30 days of runs, and
// the keys that work. A panel at the side of the page, a sheet at its foot on a phone.

import { useRef, useState } from "react";
import { ApiError } from "../api/client";
import { useModal } from "../components/Dialog";
import { Icon } from "../components/Icon";
import { formatTokens } from "../format";
import type { AdminApi } from "./client";
import { DayChart } from "./DayChart";
import { createFeed, useFeed } from "./feed";
import { Meter } from "./Meter";
import { OUTCOMES, sum } from "./shape";
import type { DailyLimits, UserDetail } from "./types";
import { LastActive } from "./Users";
import { formatCount, formatDate, formatKeyUse, plural, utcDay } from "./words";

/** Today's use of one thing, against the day's limit where there is one. */
function Quota({
  label,
  used,
  limit,
  words,
}: {
  label: string;
  used: number;
  limit: number | null;
  words: (count: number) => string;
}) {
  const level =
    limit === null ? undefined : used >= limit ? "full" : used >= limit * 0.8 ? "near" : undefined;
  return (
    <div className="quota">
      <p>
        <span>{label}</span>
        <span>
          {limit === null ? `${words(used)}, no daily limit` : `${words(used)} of ${words(limit)}`}
          {level === "full" && ", at the limit"}
          {level === "near" && ", near the limit"}
        </span>
      </p>
      {limit !== null && limit > 0 && <Meter value={used} max={limit} level={level} />}
    </div>
  );
}

function Detail({ detail, limits, now }: { detail: UserDetail; limits: DailyLimits; now: number }) {
  const { user, keys, days, today } = detail;
  const started = sum(days, (day) => day.sessions);
  const tokens = sum(days, (day) => day.prompt_tokens + day.completion_tokens);
  return (
    <>
      <dl className="admin-facts">
        <div>
          <dt>Joined</dt>
          <dd>{formatDate(user.created_at)}</dd>
        </div>
        <div>
          <dt>Last active</dt>
          <dd>
            <LastActive user={user} today={utcDay(now)} />
          </dd>
        </div>
        <div>
          <dt>Sessions kept</dt>
          <dd>{formatCount(user.sessions)}</dd>
        </div>
        <div>
          <dt>Keys that work</dt>
          <dd>{formatCount(user.keys)}</dd>
        </div>
      </dl>

      <h3>Today</h3>
      <Quota
        label="Tokens"
        used={today.tokens}
        limit={limits.tokens_per_user}
        words={formatTokens}
      />
      <Quota label="Runs" used={today.runs} limit={limits.runs_per_user} words={formatCount} />

      <DayChart
        title="Runs per day, last 30 days"
        days={days.map((day) => day.day)}
        kinds={OUTCOMES.map(({ key, label, tone }) => ({
          key,
          label,
          tone,
          values: days.map((day) => day[key]),
        }))}
        empty="No runs in these 30 days."
        height={96}
      />
      <p className="section-note">
        In these 30 days: {plural(started, "session")} started, {formatTokens(tokens)} tokens used.
      </p>

      <h3>API keys</h3>
      {keys.length === 0 ? (
        <p className="nothing">No key works.</p>
      ) : (
        <ul className="keys">
          {keys.map((key) => (
            <li key={key.prefix}>
              <p>
                <strong>{key.label || "No label"}</strong>
                <code>{key.prefix}…</code>
              </p>
              <p>
                Made {formatDate(key.created_at)}, {formatKeyUse(key.last_used_on)}
              </p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export function UserPanel({
  api,
  id,
  now,
  limits,
  onError,
  onClose,
}: {
  api: AdminApi;
  id: string;
  now: number;
  limits: DailyLimits;
  onError: (error: unknown) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useModal(dialog);
  const [feed] = useState(() =>
    createFeed(
      (signal) => api.user(id, signal),
      60_000,
      // A 404 here names no user: only a sign-in that ended is the page's business.
      (error) => {
        if (error instanceof ApiError && error.status === 401) onError(error);
      },
    ),
  );
  const { data, error } = useFeed(feed);
  const gone = error instanceof ApiError && error.status === 404;
  // Closed by the dialog itself, so that the focus goes back to where it was.
  const close = () => dialog.current?.close();

  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: the click closes on the backdrop only; Escape is the dialog's own key
    <dialog
      ref={dialog}
      className="user-panel"
      aria-labelledby="user-panel-name"
      onClose={() => {
        // In development the dialog is opened, closed and opened again.
        if (!dialog.current?.open) onClose();
      }}
      onClick={(event) => {
        if (event.target === dialog.current) close();
      }}
    >
      <div className="user-panel-in">
        <header>
          <div>
            <h2 id="user-panel-name">{data?.user.name ?? "User"}</h2>
            {data && <p>{data.user.email ?? "No email"}</p>}
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label="Close"
            data-autofocus
            onClick={close}
          >
            <Icon name="close" />
          </button>
        </header>
        {data ? (
          <>
            {error !== null && (
              <p className="section-note" role="status">
                Not updating
              </p>
            )}
            <Detail detail={data} limits={limits} now={now} />
          </>
        ) : (
          <p className="section-note" role="status">
            {gone
              ? "This user no longer exists."
              : error === null
                ? "Reading…"
                : "This could not be read. The page goes on trying."}
          </p>
        )}
      </div>
    </dialog>
  );
}
