// The bar above the main pane: the way back to the rail when it is out of view, the session's
// title, its forks, the Files button and the session's menu.

import { type RefObject, useRef } from "react";
import type { SessionRecord } from "../api/types";
import { type OpenSession, useApp, workspace } from "../state/app";
import { changesAt } from "../state/points";
import { useRewind } from "../state/rewind";
import { Forks } from "./Forks";
import { useSettled } from "./files/hooks";
import { useFocusAfterEdit } from "./focus";
import { Icon } from "./Icon";
import { Popup } from "./Popup";
import { titleOf } from "./Rail";
import { TitleInput } from "./TitleInput";

/**
 * How many files the session has changed by event `at`, or so far when `at` is null. Null while
 * that is not known.
 */
function useChangedCount(open: OpenSession, at: number | null): number | null {
  const changes = changesAt(open.transcript, at);
  const { result } = useSettled(
    changes.state === "range" ? workspace.changes(open.id, changes.from, changes.to) : null,
    null,
  );
  if (changes.state === "unchanged") return 0;
  return result?.state === "ready" ? result.data.length : null;
}

function SessionBar({
  open,
  record,
  renaming,
  onRenaming,
  onDelete,
}: {
  open: OpenSession;
  record: SessionRecord;
  /** The title is being edited in its place. */
  renaming: boolean;
  onRenaming: (renaming: boolean) => void;
  onDelete: (record: SessionRecord) => void;
}) {
  const filesOpen = useApp((s) => s.files.open);
  const showFiles = useApp((s) => s.showFiles);
  const closeFiles = useApp((s) => s.closeFiles);
  const renameSession = useApp((s) => s.renameSession);
  const titleButton = useRef<HTMLButtonElement>(null);
  // A view that is rewound has its files, and how many of them had changed, at its point.
  const at = useRewind((s) => s.at);
  const changed = useChangedCount(open, at);
  useFocusAfterEdit(renaming, titleButton);

  return (
    <>
      {renaming ? (
        <TitleInput
          title={record.title}
          onDone={(next) => {
            if (next !== null) void renameSession(record.id, next);
            onRenaming(false);
          }}
        />
      ) : (
        <h1>
          <button ref={titleButton} type="button" title="Rename" onClick={() => onRenaming(true)}>
            {titleOf(record)}
          </button>
        </h1>
      )}
      <span className="spacer" />
      <Forks />
      <button
        type="button"
        className="tool"
        aria-pressed={filesOpen}
        onClick={() => (filesOpen ? closeFiles() : showFiles(at))}
      >
        <Icon name="panel" size={18} />
        <span className="words">Files</span>
        {changed !== null && changed > 0 && (
          <span className="count">
            {changed}
            <span className="words"> changed</span>
          </span>
        )}
      </button>
      <Popup
        kind="menu"
        label="Session menu"
        place="below-end"
        trigger={(props) => (
          <button type="button" className="icon-btn" aria-label="Session menu" {...props}>
            <Icon name="dots" size={18} />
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
                onRenaming(true);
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
                onDelete(record);
              }}
            >
              <Icon name="trash" />
              Delete
            </button>
          </>
        )}
      </Popup>
    </>
  );
}

export function TopBar({
  menuRef,
  menu,
  onMenu,
  renaming,
  onRenaming,
  onDelete,
}: {
  menuRef: RefObject<HTMLButtonElement | null>;
  /** How the rail comes back while it is out of view: as a drawer, or as the column it was. */
  menu: "drawer" | "column" | null;
  onMenu: () => void;
  renaming: boolean;
  onRenaming: (renaming: boolean) => void;
  onDelete: (record: SessionRecord) => void;
}) {
  const route = useApp((s) => s.route);
  const open = useApp((s) => s.open);

  return (
    <header className="bar">
      {menu && (
        <button
          ref={menuRef}
          type="button"
          className="icon-btn menu"
          aria-label={menu === "drawer" ? "Open the sidebar" : "Show the sidebar"}
          onClick={onMenu}
        >
          <Icon name={menu === "drawer" ? "menu" : "sidebar"} size={18} />
        </button>
      )}
      {route.view === "missing" ? (
        <h1>Not found</h1>
      ) : route.view === "memory" ? (
        <h1>Memory</h1>
      ) : route.view === "new" || !open ? (
        <h1>New session</h1>
      ) : open.record ? (
        <SessionBar
          open={open}
          record={open.record}
          renaming={renaming}
          onRenaming={onRenaming}
          onDelete={onDelete}
        />
      ) : (
        // No record yet, or none to come: the dock says why when the stream has failed.
        <h1>{open.stream.phase === "failed" ? "Session" : "Loading"}</h1>
      )}
    </header>
  );
}
