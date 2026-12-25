// The session rail: the brand, new session, search, the tenant's sessions by day of last
// activity, and at the foot the connection and the settings.

import { type ReactNode, type RefObject, useEffect, useRef, useState } from "react";
import type { SessionRecord, SessionStatus } from "../api/types";
import { type Day, dayOf } from "../format";
import { liveStatus, useApp } from "../state/app";
import { useFocusAfterEdit } from "./focus";
import { Icon } from "./Icon";
import { KeyHint } from "./KeyHint";
import { Popup } from "./Popup";
import { Ring, type RingState } from "./Ring";
import { TitleInput } from "./TitleInput";

const GROUPS: { day: Day; label: string }[] = [
  { day: "today", label: "Today" },
  { day: "yesterday", label: "Yesterday" },
  { day: "earlier", label: "Earlier" },
];

const PRESENCE: Record<SessionStatus, { state: RingState; label: string } | null> = {
  idle: null,
  queued: { state: "live", label: "Queued" },
  running: { state: "live", label: "Running" },
  waiting: { state: "waiting", label: "Waiting for you" },
};

export const titleOf = (record: SessionRecord) => record.title || "Untitled session";

function SessionRow({
  record,
  current,
  onOpen,
  onDelete,
}: {
  record: SessionRecord;
  current: boolean;
  onOpen: () => void;
  onDelete: () => void;
}) {
  const renameSession = useApp((s) => s.renameSession);
  const presence = useApp((s) => PRESENCE[liveStatus(record, s.open)]);
  const [renaming, setRenaming] = useState(false);
  const row = useRef<HTMLButtonElement>(null);
  const title = titleOf(record);
  useFocusAfterEdit(renaming, row);

  if (renaming) {
    return (
      <li className="session">
        <TitleInput
          title={record.title}
          onDone={(next) => {
            if (next !== null) void renameSession(record.id, next);
            setRenaming(false);
          }}
        />
      </li>
    );
  }

  return (
    <li className="session">
      <button
        ref={row}
        type="button"
        className="row"
        aria-current={current ? "page" : undefined}
        onClick={onOpen}
      >
        <span className="title">{title}</span>
        {presence && <Ring state={presence.state} label={presence.label} />}
      </button>
      <Popup
        kind="menu"
        label={`Actions for ${title}`}
        place="below-end"
        trigger={(props) => (
          <button type="button" className="icon-btn" aria-label={`Actions for ${title}`} {...props}>
            <Icon name="dots" />
          </button>
        )}
      >
        {(close) => (
          <>
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              onClick={() => {
                close();
                setRenaming(true);
              }}
            >
              <Icon name="pencil" />
              Rename
            </button>
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              onClick={() => {
                close();
                onDelete();
              }}
            >
              <Icon name="trash" />
              Delete
            </button>
          </>
        )}
      </Popup>
    </li>
  );
}

/** How the connection is doing, in a word and in full. */
function useConnection(): { state: RingState; text: string; detail: string } {
  const meta = useApp((s) => s.meta);
  const metaLoad = useApp((s) => s.metaLoad);
  const listLoad = useApp((s) => s.sessionsLoad);
  const busy = useApp((s) => s.busy);
  const keyRefused = useApp((s) => s.keyRefused);
  const baseUrl = useApp((s) => s.connection.baseUrl);
  const host = baseUrl ? baseUrl.replace(/^https?:\/\//, "") : globalThis.location.host;

  if (busy) return { state: "live", text: "The server is busy", detail: `trying again, ${host}` };
  if (keyRefused) return { state: "bad", text: "API key refused", detail: host };
  // A failed list refresh counts: the server may be gone although the page once reached it.
  if (listLoad.state === "error" || metaLoad.state === "error") {
    return { state: "bad", text: "Not connected", detail: host };
  }
  if (metaLoad.state === "ready" && meta) {
    return { state: "ok", text: host, detail: `connected, Singletree ${meta.version}` };
  }
  return { state: "idle", text: "Connecting", detail: host };
}

function Connection({ onOpen }: { onOpen: () => void }) {
  const { state, text, detail } = useConnection();

  return (
    <button
      type="button"
      className="server"
      aria-label={`Connection: ${text}, ${detail}`}
      title={`${text}, ${detail}`}
      onClick={onOpen}
    >
      <Ring state={state} />
      <span>{text}</span>
    </button>
  );
}

export function Rail({
  searchRef,
  singleKeys,
  hideLabel,
  onHide,
  onNavigate,
  onConnection,
  onDelete,
  settings,
}: {
  searchRef: RefObject<HTMLInputElement | null>;
  /** The one-character shortcuts are on, so the rows show them. */
  singleKeys: boolean;
  /** What the button beside the brand does here: hide the sidebar, or close the drawer. */
  hideLabel: string;
  onHide: () => void;
  /** A session or the new-session screen was chosen. */
  onNavigate: () => void;
  onConnection: () => void;
  onDelete: (record: SessionRecord) => void;
  settings: ReactNode;
}) {
  const sessions = useApp((s) => s.sessions);
  const load = useApp((s) => s.sessionsLoad);
  const route = useApp((s) => s.route);
  const navigate = useApp((s) => s.navigate);
  const refresh = useApp((s) => s.refreshSessions);
  const olderCursor = useApp((s) => s.olderCursor);
  const loadOlder = useApp((s) => s.loadOlderSessions);
  const [query, setQuery] = useState("");
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  // The groups are days, so the list is sorted into them again as time passes.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  const needle = query.trim().toLowerCase();
  const shown = needle ? sessions.filter((s) => s.title.toLowerCase().includes(needle)) : sessions;
  const go = (id: string | null) => {
    navigate(id ? { view: "session", id } : { view: "new" });
    onNavigate();
  };

  return (
    <nav className="rail-inner" aria-label="Sessions">
      <div className="brand">
        <Icon name="harness" size={20} />
        Singletree
        <button type="button" className="icon-btn" aria-label={hideLabel} onClick={onHide}>
          <Icon name="sidebar" size={18} />
        </button>
      </div>

      <div className="nav">
        <button
          type="button"
          className="row"
          aria-keyshortcuts={singleKeys ? "N" : undefined}
          onClick={() => go(null)}
        >
          <Icon name="plus" size={18} />
          New session
          {singleKeys && <KeyHint>N</KeyHint>}
        </button>
        <label className="row search">
          <Icon name="search" size={18} />
          <input
            ref={searchRef}
            type="search"
            aria-label="Search sessions by title"
            aria-keyshortcuts={singleKeys ? "/" : undefined}
            placeholder="Search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Escape") return;
              event.stopPropagation();
              setQuery("");
              event.currentTarget.blur();
            }}
          />
          {singleKeys && query === "" && <KeyHint>/</KeyHint>}
        </label>
      </div>

      <div className="sessions">
        {load.state === "loading" && sessions.length === 0 && (
          <div className="skeleton" role="status" aria-busy="true" aria-label="Loading sessions">
            {[62, 78, 54, 70].map((width) => (
              <span key={width} style={{ width: `${width}%` }} />
            ))}
          </div>
        )}
        {load.state === "error" && (
          <div className="rail-note" role={sessions.length === 0 ? "alert" : "status"}>
            {sessions.length > 0 && "This list is not being updated. "}
            {load.message}
            <button type="button" className="link" onClick={() => void refresh()}>
              Try again
            </button>
          </div>
        )}
        {load.state === "ready" && sessions.length === 0 && (
          <p className="rail-note">
            No sessions yet. Each task you give the agent becomes a session here, with its full
            history.
          </p>
        )}
        {sessions.length > 0 && shown.length === 0 && (
          <div className="rail-note">
            No session title contains “{query.trim()}”.
            <button type="button" className="link" onClick={() => setQuery("")}>
              Clear the search
            </button>
          </div>
        )}
        {GROUPS.map(({ day, label }) => {
          const records = shown.filter((record) => dayOf(record.updated_at, now) === day);
          if (records.length === 0) return null;
          return (
            <section key={day} aria-labelledby={`group-${day}`}>
              <h2 className="group" id={`group-${day}`}>
                {label}
              </h2>
              <ul>
                {records.map((record) => (
                  <SessionRow
                    key={record.id}
                    record={record}
                    current={route.view === "session" && route.id === record.id}
                    onOpen={() => go(record.id)}
                    onDelete={() => onDelete(record)}
                  />
                ))}
              </ul>
            </section>
          );
        })}
        {olderCursor !== null && needle === "" && (
          <button
            type="button"
            className="link rail-more"
            disabled={loadingOlder}
            onClick={() => {
              setLoadingOlder(true);
              void loadOlder().finally(() => setLoadingOlder(false));
            }}
          >
            {loadingOlder ? "Loading older sessions" : "Load older sessions"}
          </button>
        )}
      </div>

      <div className="rail-foot">
        <Connection onOpen={onConnection} />
        {settings}
      </div>
    </nav>
  );
}
