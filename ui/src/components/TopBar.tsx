// The bar above the main pane: the way back to the rail when it is out of view, the session's
// title, the Files button and the session's menu.

import { type RefObject, useRef, useState } from "react";
import type { SessionRecord } from "../api/types";
import { type OpenSession, useApp, workspace } from "../state/app";
import { changesAt } from "../state/points";
import { useRewind } from "../state/rewind";
import { useResource } from "../state/useResource";
import { useFocusAfterEdit } from "./focus";
import { Icon } from "./Icon";
import { Popup } from "./Popup";
import { titleOf } from "./Rail";
import { TitleInput } from "./TitleInput";

/** How many files the session has changed so far. Null while that is not known. */
function useChangedCount(open: OpenSession): number | null {
  const changes = changesAt(open.transcript, null);
  const loaded = useResource(
    changes.state === "range" ? workspace.changes(open.id, changes.from, changes.to) : null,
  );
  if (changes.state === "unchanged") return 0;
  return loaded?.state === "ready" ? loaded.data.length : null;
}

function SessionBar({
  open,
  record,
  onDelete,
}: {
  open: OpenSession;
  record: SessionRecord;
  onDelete: (record: SessionRecord) => void;
}) {
  const filesOpen = useApp((s) => s.files.open);
  const showFiles = useApp((s) => s.showFiles);
  const closeFiles = useApp((s) => s.closeFiles);
  const renameSession = useApp((s) => s.renameSession);
  const [renaming, setRenaming] = useState(false);
  const titleButton = useRef<HTMLButtonElement>(null);
  const changed = useChangedCount(open);
  useFocusAfterEdit(renaming, titleButton);

  return (
    <>
      {renaming ? (
        <TitleInput
          title={record.title}
          onDone={(next) => {
            if (next !== null) void renameSession(record.id, next);
            setRenaming(false);
          }}
        />
      ) : (
        <h1>
          <button ref={titleButton} type="button" title="Rename" onClick={() => setRenaming(true)}>
            {titleOf(record)}
          </button>
        </h1>
      )}
      <span className="spacer" />
      <button
        type="button"
        className="tool"
        aria-pressed={filesOpen}
        // A view that is rewound has its files at the point it is rewound to.
        onClick={() => (filesOpen ? closeFiles() : showFiles(useRewind.getState().at))}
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
  onDelete,
}: {
  menuRef: RefObject<HTMLButtonElement | null>;
  /** How the rail comes back while it is out of view: as a drawer, or as the column it was. */
  menu: "drawer" | "column" | null;
  onMenu: () => void;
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
      {route.view === "new" || !open ? (
        <h1>New session</h1>
      ) : open.record ? (
        <SessionBar open={open} record={open.record} onDelete={onDelete} />
      ) : (
        // No record yet, or none to come: the dock says why when the stream has failed.
        <h1>{open.stream.phase === "failed" ? "Session" : "Loading"}</h1>
      )}
    </header>
  );
}
