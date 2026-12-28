// The dashboard: the headline numbers, what happened over time, what runs right now, the users
// and the server. Each part is read again while the tab is visible.

import { useEffect, useRef, useState } from "react";
import { Icon } from "../components/Icon";
import { adminApi, Unreachable } from "./client";
import { Patterns } from "./DayChart";
import { createFeed, useFeed } from "./feed";
import { type AdminSession, useGate } from "./gate";
import { RightNow } from "./RightNow";
import { ServerFacts } from "./ServerFacts";
import { Tiles } from "./Tiles";
import { Trends } from "./Trends";
import { UserPanel } from "./UserPanel";
import { Users } from "./Users";
import { formatAge } from "./words";

/** The places of the headline numbers, held while the first ones are read. */
const TILES = [1, 2, 3, 4, 5, 6, 7, 8];

/** The time, by the second. */
function useNow(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, []);
  return now;
}

export function Dashboard({ session }: { session: AdminSession }) {
  const fail = useGate((s) => s.fail);
  const signOut = useGate((s) => s.signOut);
  const [api] = useState(() => adminApi(session.token));
  const range = useRef(30);
  const [days, setDays] = useState(range.current);
  const [overviewFeed] = useState(() => createFeed((signal) => api.overview(signal), 5000, fail));
  const [seriesFeed] = useState(() =>
    createFeed((signal) => api.series(range.current, signal), 60_000, fail),
  );
  const overview = useFeed(overviewFeed);
  const series = useFeed(seriesFeed);
  const [open, setOpen] = useState<string | null>(null);
  const now = useNow();

  const age = overview.at === null ? null : formatAge(now - overview.at);
  const { data } = overview;

  return (
    <div className="admin">
      <Patterns />
      <header className="admin-bar">
        <div className="admin-bar-in">
          <h1 className="brand">
            <Icon name="harness" size={18} />
            Singletree <span>Admin</span>
          </h1>
          <div className="admin-account">
            <p className="admin-who">{session.email}</p>
            {age !== null && <p className="admin-fresh">Updated {age}</p>}
          </div>
          <button type="button" className="btn ghost" onClick={() => void signOut()}>
            Sign out
          </button>
        </div>
      </header>

      <main className="admin-main">
        {data !== null && overview.error !== null && (
          <p className="stale" role="status">
            <Icon name="alert" />
            <span>
              Not updating: the latest numbers could not be read from the server. Last read {age}.
            </span>
            <button type="button" className="btn ghost" onClick={() => overviewFeed.refresh()}>
              Try now
            </button>
          </p>
        )}
        {data === null ? (
          overview.error === null ? (
            <div className="loading" role="status">
              <span className="sr-only">Reading the numbers</span>
              {TILES.map((tile) => (
                <span key={tile} aria-hidden="true" />
              ))}
            </div>
          ) : (
            <div className="unread" role="alert">
              <h2>The numbers cannot be read</h2>
              <p>
                {overview.error instanceof Unreachable
                  ? "The server cannot be reached."
                  : "The server could not answer."}{" "}
                The page goes on trying.
              </p>
              <button type="button" className="btn ghost" onClick={() => overviewFeed.refresh()}>
                Try now
              </button>
            </div>
          )
        ) : (
          <>
            <Tiles overview={data} series={series.data} />
            <Trends
              series={series.data}
              failed={series.error !== null}
              days={days}
              onDays={(next) => {
                range.current = next;
                setDays(next);
                seriesFeed.refresh();
              }}
            />
            <RightNow overview={data} receivedAt={overview.at ?? now} now={now} onOpen={setOpen} />
            <Users api={api} now={now} onError={fail} onOpen={setOpen} />
            <ServerFacts overview={data} />
          </>
        )}
      </main>

      {open !== null && data !== null && (
        <UserPanel
          key={open}
          api={api}
          id={open}
          now={now}
          limits={data.server.daily_limits}
          onError={fail}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}
