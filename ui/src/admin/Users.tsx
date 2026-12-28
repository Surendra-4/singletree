// The users, by name and email: searched, sorted and read a page at a time. A row opens the user.
// A table where there is room for one, a list on a phone.

import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "../components/Icon";
import { Ring } from "../components/Ring";
import { formatTokens } from "../format";
import { useMedia } from "../useMedia";
import type { AdminApi } from "./client";
import { createFeed, useFeed } from "./feed";
import { answers, moreUsers, type Rows, readUsers } from "./shape";
import type { SortKey, SortOrder, UserRow, UsersQuery } from "./types";
import { formatCount, formatDate, formatLastActive, plural, utcDay } from "./words";

const FIRST: UsersQuery = { q: "", sort: "last_active", order: "desc" };

/** The orders of the list, each with the direction it starts in. */
const ORDERS: { sort: SortKey; order: SortOrder; label: string }[] = [
  { sort: "last_active", order: "desc", label: "Last active" },
  { sort: "name", order: "asc", label: "Name" },
  { sort: "created", order: "desc", label: "Newest" },
  { sort: "runs", order: "desc", label: "Most runs" },
  { sort: "tokens", order: "desc", label: "Most tokens" },
];

/** What the list on a phone says under an email. */
const monthSaid = (user: UserRow): string => {
  const use = `${plural(user.runs_30d, "run")}, ${formatTokens(user.tokens_30d)} tokens`;
  return `${use} in 30 days · joined ${formatDate(user.created_at)}`;
};

export function LastActive({ user, today }: { user: UserRow; today: string }) {
  if (!user.active_now) return formatLastActive(user.last_active_day, today);
  return (
    <span className="state">
      <Ring state="live" />
      Now
    </span>
  );
}

function Head({
  label,
  sort,
  query,
  num,
  onSort,
}: {
  label: string;
  sort?: SortKey;
  query: UsersQuery;
  num?: boolean;
  onSort: (sort: SortKey) => void;
}) {
  const sorted = sort !== undefined && query.sort === sort;
  return (
    <th
      scope="col"
      className={num ? "num" : undefined}
      aria-sort={sorted ? (query.order === "asc" ? "ascending" : "descending") : undefined}
    >
      {sort === undefined ? (
        label
      ) : (
        <button type="button" className="sort" onClick={() => onSort(sort)}>
          {label}
          <span className="arrow" data-order={sorted ? query.order : undefined}>
            <Icon name="chevronDown" size={14} />
          </span>
        </button>
      )}
    </th>
  );
}

export function Users({
  api,
  now,
  onError,
  onOpen,
}: {
  api: AdminApi;
  now: number;
  onError: (error: unknown) => void;
  onOpen: (user: string) => void;
}) {
  const query = useRef(FIRST);
  const [view, setView] = useState(FIRST);
  const [text, setText] = useState("");
  const [feed] = useState(() =>
    createFeed<Rows>(
      (signal, last) => readUsers(api.users, query.current, last, signal),
      60_000,
      onError,
    ),
  );
  const { data, error } = useFeed(feed);
  const narrow = useMedia("(max-width: 760px)");
  const today = utcDay(now);

  const ask = useCallback(
    (next: UsersQuery) => {
      query.current = next;
      setView(next);
      feed.refresh();
    },
    [feed],
  );

  // The search waits for a pause in the typing.
  useEffect(() => {
    const q = text.trim();
    if (q === query.current.q) return;
    const pause = setTimeout(() => ask({ ...query.current, q }), 250);
    return () => clearTimeout(pause);
  }, [text, ask]);

  const sortBy = (sort: SortKey) => {
    const start = ORDERS.find((order) => order.sort === sort)?.order ?? "desc";
    const order = view.sort === sort ? (view.order === "asc" ? "desc" : "asc") : start;
    ask({ ...view, sort, order });
  };

  /** A press on a row, unless it ended a selection of text, as of an email to copy. */
  const openRow = (id: string) => {
    if (!window.getSelection()?.toString()) onOpen(id);
  };

  return (
    <section aria-labelledby="users-title">
      <div className="section-head">
        <h2 id="users-title">Users</h2>
        {data && (
          <p className="section-note" role="status">
            {data.matching === data.total
              ? formatCount(data.total)
              : `${formatCount(data.matching)} of ${formatCount(data.total)}`}
          </p>
        )}
        {error !== null && data !== null && (
          <p className="section-note" role="status">
            Not updating
          </p>
        )}
        <div className="users-tools">
          {narrow && (
            <select
              className="input"
              aria-label="Sort users by"
              value={view.sort}
              onChange={(event) => {
                const chosen = ORDERS.find((order) => order.sort === event.target.value);
                if (chosen) ask({ ...view, sort: chosen.sort, order: chosen.order });
              }}
            >
              {ORDERS.map((order) => (
                <option key={order.sort} value={order.sort}>
                  {order.label}
                </option>
              ))}
            </select>
          )}
          <input
            type="search"
            className="input"
            aria-label="Search users by name or email"
            placeholder="Search by name or email"
            maxLength={200}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
        </div>
      </div>

      {data === null ? (
        <p className="section-note" role="status">
          {error === null ? "Reading…" : "These could not be read. The page goes on trying."}
        </p>
      ) : data.total === 0 ? (
        <p className="nothing">
          No users yet. Make one on the server with{" "}
          <code>singletree tenants create NAME --email ADDRESS</code>.
        </p>
      ) : data.users.length === 0 ? (
        <p className="nothing">No user matches “{view.q}”.</p>
      ) : (
        <div className="users-rows" aria-busy={!answers(data, view)}>
          {narrow ? (
            <ul className="people">
              {data.users.map((user) => (
                <li key={user.id}>
                  <button type="button" className="person" onClick={() => onOpen(user.id)}>
                    <strong>{user.name}</strong>
                    <span className="when">
                      <LastActive user={user} today={today} />
                    </span>
                    <span className="email">{user.email ?? "No email"}</span>
                    <span className="use">{monthSaid(user)}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="table-frame">
              <table className="data">
                <thead>
                  <tr>
                    <Head label="Name" sort="name" query={view} onSort={sortBy} />
                    <Head label="Email" query={view} onSort={sortBy} />
                    <Head label="Joined" sort="created" query={view} onSort={sortBy} />
                    <Head label="Last active" sort="last_active" query={view} onSort={sortBy} />
                    <Head label="Sessions" query={view} onSort={sortBy} num />
                    <Head label="Keys" query={view} onSort={sortBy} num />
                    <Head label="Runs, 30 days" sort="runs" query={view} onSort={sortBy} num />
                    <Head label="Tokens, 30 days" sort="tokens" query={view} onSort={sortBy} num />
                  </tr>
                </thead>
                <tbody>
                  {data.users.map((user) => (
                    // The button with the name is the keyboard's way in.
                    <tr key={user.id} className="opens" onClick={() => openRow(user.id)}>
                      <td>
                        <button
                          type="button"
                          className="name"
                          aria-label={`Open ${user.name}`}
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpen(user.id);
                          }}
                        >
                          {user.name}
                        </button>
                      </td>
                      <td className="email">{user.email ?? "–"}</td>
                      <td>{formatDate(user.created_at)}</td>
                      <td>
                        <LastActive user={user} today={today} />
                      </td>
                      <td className="num">{formatCount(user.sessions)}</td>
                      <td className="num">{formatCount(user.keys)}</td>
                      <td className="num">{formatCount(user.runs_30d)}</td>
                      <td className="num">{formatTokens(user.tokens_30d)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {data.next_cursor !== null && (
            <div className="more">
              <button
                type="button"
                className="btn ghost"
                onClick={() =>
                  feed.refresh((signal, last) => moreUsers(api.users, query.current, last, signal))
                }
              >
                Load more
              </button>
              <span>
                {formatCount(data.users.length)} of {formatCount(data.matching)} shown
              </span>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
