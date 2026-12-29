// The session rail: the brand, new session, the way to the command bar and to the notes, the
// tenant's sessions by day of last activity, a session and its forks in one row, and at the foot
// the connection, or the account of a person who is signed in, and the settings.

import { type ReactNode, useEffect, useRef, useState } from "react";
import type { SessionRecord, SessionStatus } from "../api/types";
import { type Day, dayOf } from "../format";
import { liveStatus, type SignIn, useApp } from "../state/app";
import { faceOf, groupStatus } from "../state/groups";
import { useGroups } from "../state/useGroups";
import { useFocusAfterEdit } from "./focus";
import { Icon } from "./Icon";
import { KeyHint } from "./KeyHint";
import { Popup } from "./Popup";
import { Ring, type RingState } from "./Ring";
import { KEYS } from "./ShortcutsDialog";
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

/** What the sessions of a row are doing. `idle` draws a ring when that is nothing, too. */
export function Presence({
  sessions,
  idle,
}: {
  sessions: readonly SessionRecord[];
  idle?: boolean;
}) {
  const presence = useApp(
    (s) => PRESENCE[groupStatus(sessions.map((session) => liveStatus(session, s.open)))],
  );
  if (presence) return <Ring state={presence.state} label={presence.label} />;
  return idle ? <Ring state="idle" /> : null;
}

function SessionRow({
  record,
  sessions,
  current,
  onOpen,
  onDelete,
}: {
  /** The session that the row names and opens. */
  record: SessionRecord;
  /** That one and the ones it shares the row with: its forks, and what it was forked from. */
  sessions: readonly SessionRecord[];
  /** One of them is open. */
  current: boolean;
  onOpen: () => void;
  onDelete: () => void;
}) {
  const renameSession = useApp((s) => s.renameSession);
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
        <Presence sessions={sessions} />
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

/**
 * Who is signed in, where a chat has its account: the foot of the sidebar. While the connection
 * is in trouble the button says that instead, and opens the same menu.
 */
function Account({
  person,
  onConnection,
}: {
  person: Extract<SignIn, { at: "in" }>;
  onConnection: () => void;
}) {
  const { state, text } = useConnection();
  const signOut = useApp((s) => s.signOut);
  const { name, email } = person;
  const trouble = state === "bad" || state === "live";
  const named = `Account: ${name}, ${email}`;

  return (
    <Popup
      kind="menu"
      label="Account"
      place="above-start"
      trigger={(props) => (
        <button
          type="button"
          className="server account"
          aria-label={trouble ? `${named}. ${text}` : named}
          title={trouble ? text : email}
          {...props}
        >
          {trouble ? (
            <Ring state={state} />
          ) : (
            // Drawn by the stylesheet: a letter in the page would be read as part of the label.
            <span
              className="avatar"
              data-initial={[...name][0]?.toUpperCase()}
              aria-hidden="true"
            />
          )}
          <span>{trouble ? text : name}</span>
        </button>
      )}
    >
      {(close) => (
        <>
          <div className="account-who">
            {name}
            {name !== email && <span className="explain">{email}</span>}
          </div>
          <hr className="panel-rule" />
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              close();
              onConnection();
            }}
          >
            <Icon name="plug" />
            Connection
          </button>
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              close();
              void signOut();
            }}
          >
            <Icon name="signOut" />
            Sign out
          </button>
        </>
      )}
    </Popup>
  );
}

export function Rail({
  singleKeys,
  hideLabel,
  onHide,
  onSearch,
  onNavigate,
  onConnection,
  onDelete,
  settings,
}: {
  /** The one-character shortcuts are on, so the rows show them. */
  singleKeys: boolean;
  /** What the button beside the brand does here: hide the sidebar, or close the drawer. */
  hideLabel: string;
  onHide: () => void;
  /** Opens the command bar. */
  onSearch: () => void;
  /** A session, the new-session screen or the notes were chosen. */
  onNavigate: () => void;
  onConnection: () => void;
  onDelete: (record: SessionRecord) => void;
  settings: ReactNode;
}) {
  const signIn = useApp((s) => s.signIn);
  const visited = useApp((s) => s.visited);
  const load = useApp((s) => s.sessionsLoad);
  const route = useApp((s) => s.route);
  const navigate = useApp((s) => s.navigate);
  // There is something to see where the server keeps notes, or still has some.
  const memory = useApp((s) => s.meta !== null && (s.meta.memory || s.keptNotes));
  const refresh = useApp((s) => s.refreshSessions);
  const olderCursor = useApp((s) => s.olderCursor);
  const loadOlder = useApp((s) => s.loadOlderSessions);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  // The groups are days, so the list is sorted into them again as time passes.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  const groups = useGroups();
  const openId = route.view === "session" ? route.id : null;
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
          {singleKeys && <KeyHint keys={KEYS.new} />}
        </button>
        <button
          type="button"
          className="row"
          aria-haspopup="dialog"
          aria-keyshortcuts={`Meta+K Control+K${singleKeys ? " /" : ""}`}
          title="Search the sessions, or run a command"
          onClick={onSearch}
        >
          <Icon name="search" size={18} />
          Search
          <KeyHint keys={KEYS.commands} />
        </button>
        {memory && (
          <button
            type="button"
            className="row"
            aria-current={route.view === "memory" ? "page" : undefined}
            onClick={() => {
              navigate({ view: "memory" });
              onNavigate();
            }}
          >
            <Icon name="notes" size={18} />
            Memory
          </button>
        )}
      </div>

      <div className="sessions">
        {load.state === "loading" && groups.length === 0 && (
          <div className="skeleton" role="status" aria-busy="true" aria-label="Loading sessions">
            {[62, 78, 54, 70].map((width) => (
              <span key={width} style={{ width: `${width}%` }} />
            ))}
          </div>
        )}
        {load.state === "error" && (
          <div className="rail-note" role={groups.length === 0 ? "alert" : "status"}>
            {groups.length > 0 && "This list is not being updated. "}
            {load.message}
            <button type="button" className="link" onClick={() => void refresh()}>
              Try again
            </button>
          </div>
        )}
        {load.state === "ready" && groups.length === 0 && (
          <p className="rail-note">
            No sessions yet. Each task you give the agent becomes a session here, with its full
            history.
          </p>
        )}
        {GROUPS.map(({ day, label }) => {
          const ofDay = groups.filter(({ latest }) => dayOf(latest.updated_at, now) === day);
          if (ofDay.length === 0) return null;
          return (
            <section key={day} aria-labelledby={`group-${day}`}>
              <h2 className="group" id={`group-${day}`}>
                {label}
              </h2>
              <ul>
                {ofDay.map((group) => {
                  const record = faceOf(group, visited);
                  return (
                    <SessionRow
                      key={group.id}
                      record={record}
                      sessions={group.sessions}
                      current={group.sessions.some((session) => session.id === openId)}
                      onOpen={() => go(record.id)}
                      onDelete={() => onDelete(record)}
                    />
                  );
                })}
              </ul>
            </section>
          );
        })}
        {olderCursor !== null && (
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
        {signIn.at === "in" ? (
          <Account person={signIn} onConnection={onConnection} />
        ) : (
          <Connection onOpen={onConnection} />
        )}
        {settings}
      </div>
    </nav>
  );
}
