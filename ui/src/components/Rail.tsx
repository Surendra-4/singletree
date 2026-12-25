// The session rail: every session of this tenant, newest first, with create, rename, delete
// and a filter. Below 860 px it is a drawer that the header's menu button opens.

import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import type { SessionRecord, SessionStatus } from "../api/types";
import { formatRelative } from "../format";
import { liveStatus, useApp } from "../state/app";
import { Icon } from "./Icon";

const STATUS_WORDS: Record<SessionStatus, string> = {
  idle: "Idle",
  queued: "Queued",
  running: "Running",
  waiting: "Waiting for you",
};

export function StatusMark({ status }: { status: SessionStatus }) {
  return (
    <span
      className={`mark mark-${status}`}
      role="img"
      aria-label={STATUS_WORDS[status]}
      title={STATUS_WORDS[status]}
    />
  );
}

function SessionRow({
  record,
  status,
  current,
  now,
  onOpen,
}: {
  record: SessionRecord;
  status: SessionStatus;
  current: boolean;
  now: number;
  onOpen: () => void;
}) {
  const renameSession = useApp((s) => s.renameSession);
  const deleteSession = useApp((s) => s.deleteSession);
  const [mode, setMode] = useState<"view" | "rename" | "delete">("view");
  const [draft, setDraft] = useState(record.title);
  const input = useRef<HTMLInputElement>(null);
  const title = record.title || "Untitled session";

  useEffect(() => {
    if (mode === "rename") input.current?.select();
  }, [mode]);

  const commit = (event: FormEvent) => {
    event.preventDefault();
    const next = draft.trim();
    if (next && next !== record.title) void renameSession(record.id, next);
    setMode("view");
  };

  const cancelOnEscape = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      setMode("view");
    }
  };

  if (mode === "rename") {
    return (
      <li className="session is-editing">
        <form onSubmit={commit}>
          <input
            ref={input}
            className="session-input"
            aria-label="Session title"
            value={draft}
            maxLength={200}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={commit}
            onKeyDown={cancelOnEscape}
          />
        </form>
      </li>
    );
  }

  if (mode === "delete") {
    return (
      <li className="session is-confirming" onKeyDown={cancelOnEscape}>
        <span className="session-confirm">Delete this session and its sandbox?</span>
        <span className="session-confirm-actions">
          <button
            type="button"
            className="rail-btn rail-btn-danger"
            onClick={() => void deleteSession(record.id)}
          >
            Delete
          </button>
          {/* biome-ignore lint/a11y/noAutofocus: the safe choice takes focus when the confirmation replaces the row */}
          <button type="button" className="rail-btn" autoFocus onClick={() => setMode("view")}>
            Keep
          </button>
        </span>
      </li>
    );
  }

  return (
    <li className={`session${current ? " is-current" : ""}`}>
      <button
        type="button"
        className="session-open"
        aria-current={current ? "page" : undefined}
        onClick={onOpen}
      >
        <StatusMark status={status} />
        <span className="session-title">{title}</span>
        {record.parent_id && (
          <span className="session-forked" title="Forked from another session">
            <Icon name="fork" size={12} />
          </span>
        )}
        <time className="session-time" dateTime={record.updated_at}>
          {formatRelative(record.updated_at, now)}
        </time>
      </button>
      <span className="session-actions">
        <button
          type="button"
          className="rail-icon"
          aria-label={`Rename ${title}`}
          title="Rename"
          onClick={() => {
            setDraft(record.title);
            setMode("rename");
          }}
        >
          <Icon name="pencil" size={14} />
        </button>
        <button
          type="button"
          className="rail-icon"
          aria-label={`Delete ${title}`}
          title="Delete"
          onClick={() => setMode("delete")}
        >
          <Icon name="trash" size={14} />
        </button>
      </span>
    </li>
  );
}

export function Rail({
  onNavigate,
  onConnection,
  onShortcuts,
  onTheme,
  dark,
}: {
  onNavigate: () => void;
  onConnection: () => void;
  onShortcuts: () => void;
  onTheme: () => void;
  dark: boolean;
}) {
  const sessions = useApp((s) => s.sessions);
  const load = useApp((s) => s.sessionsLoad);
  const open = useApp((s) => s.open);
  const route = useApp((s) => s.route);
  const meta = useApp((s) => s.meta);
  const metaLoad = useApp((s) => s.metaLoad);
  const connection = useApp((s) => s.connection);
  const navigate = useApp((s) => s.navigate);
  const refresh = useApp((s) => s.refreshSessions);
  const busy = useApp((s) => s.busy);
  const olderCursor = useApp((s) => s.olderCursor);
  const loadOlder = useApp((s) => s.loadOlderSessions);
  const [filter, setFilter] = useState("");
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);

  const needle = filter.trim().toLowerCase();
  const shown = needle ? sessions.filter((s) => s.title.toLowerCase().includes(needle)) : sessions;
  const go = (id: string | null) => {
    navigate(id ? { view: "session", id } : { view: "new" });
    onNavigate();
  };
  const host = connection.baseUrl
    ? connection.baseUrl.replace(/^https?:\/\//, "")
    : globalThis.location.host;

  // A failed list refresh counts: the server may be gone although the page once reached it.
  const link = load.state === "error" ? "error" : metaLoad.state;
  const serverState = busy
    ? "The server is busy, retrying"
    : link === "ready" && meta
      ? `Singletree ${meta.version}`
      : link === "loading"
        ? "Connecting…"
        : "Not connected";

  return (
    <nav className="rail-inner" aria-label="Sessions">
      <div className="rail-head">
        <span className="wordmark">
          <Icon name="harness" size={18} />
          Singletree
        </span>
        <button
          type="button"
          className="rail-new"
          aria-current={route.view === "new" ? "page" : undefined}
          onClick={() => go(null)}
        >
          <Icon name="plus" />
          New session
        </button>
        <label className="rail-filter">
          <Icon name="search" size={14} />
          <span className="sr-only">Filter sessions by title</span>
          <input
            type="search"
            placeholder="Filter by title"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
      </div>

      <div className="rail-list">
        {load.state === "loading" && sessions.length === 0 && (
          <ul className="sessions" aria-busy="true" aria-label="Loading sessions">
            {[62, 78, 54, 70].map((width) => (
              <li key={width} className="session-skeleton">
                <span style={{ width: `${width}%` }} />
              </li>
            ))}
          </ul>
        )}
        {load.state === "error" && sessions.length > 0 && (
          <p className="rail-message" role="status">
            This list is not being updated: {load.message}
          </p>
        )}
        {load.state === "error" && sessions.length === 0 && (
          <div className="rail-message" role="alert">
            <p>{load.message}</p>
            <button type="button" className="rail-btn" onClick={() => void refresh()}>
              Try again
            </button>
          </div>
        )}
        {load.state === "ready" && sessions.length === 0 && (
          <p className="rail-message">
            No sessions yet. Each task you give the agent becomes a session here, with its full
            history.
          </p>
        )}
        {sessions.length > 0 && shown.length === 0 && (
          <div className="rail-message">
            <p>No session title contains “{filter.trim()}”.</p>
            <button type="button" className="rail-btn" onClick={() => setFilter("")}>
              Clear filter
            </button>
          </div>
        )}
        {shown.length > 0 && (
          <ul className="sessions">
            {shown.map((record) => (
              <SessionRow
                key={record.id}
                record={record}
                status={liveStatus(record, open)}
                current={route.view === "session" && route.id === record.id}
                now={now}
                onOpen={() => go(record.id)}
              />
            ))}
          </ul>
        )}
        {olderCursor !== null && needle === "" && (
          <button type="button" className="rail-btn rail-more" onClick={() => void loadOlder()}>
            Load older sessions
          </button>
        )}
      </div>

      <div className="rail-foot">
        <button
          type="button"
          className="rail-server"
          aria-label={`Connection settings: ${host}, ${serverState}`}
          onClick={onConnection}
        >
          <span className={`link link-${link}`} aria-hidden="true" />
          <span className="rail-server-text">
            <span className="rail-server-host">{host}</span>
            <span className="rail-server-state">{serverState}</span>
          </span>
        </button>
        <button
          type="button"
          className="rail-icon"
          onClick={onShortcuts}
          aria-label="Keyboard shortcuts"
          title="Keyboard shortcuts"
        >
          <Icon name="keyboard" />
        </button>
        <button
          type="button"
          className="rail-icon"
          onClick={onTheme}
          aria-label={dark ? "Use the light theme" : "Use the dark theme"}
          title={dark ? "Light theme" : "Dark theme"}
        >
          <Icon name={dark ? "sun" : "moon"} />
        </button>
      </div>
    </nav>
  );
}
