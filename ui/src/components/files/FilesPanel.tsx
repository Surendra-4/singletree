// The files panel beside the conversation: what the session changed and every file of the
// workspace, as they are now or as they were at an earlier point of the log.

import { type KeyboardEvent, type ReactNode, useId, useRef, useState } from "react";
import { type FilesTab, loader, useApp, workspace } from "../../state/app";
import { type Changes, changesAt, type Files, filesAt, type Source } from "../../state/points";
import { useRewind } from "../../state/rewind";
import { useDerived } from "../../state/useDerived";
import { Icon } from "../Icon";
import { AllFiles } from "./AllFiles";
import { ChangesView } from "./Changes";
import { usePanelFocus, useSettled } from "./hooks";
import { Failed, Loading, Note } from "./parts";
import { type Absence, describePoint, noChanges, noFiles, type Shows } from "./point";
import "./files.css";

const TABS: { id: FilesTab; label: string }[] = [
  { id: "changes", label: "Changes" },
  { id: "all", label: "All files" },
];

const NOTHING = { state: "nothing_yet" } as const;

export function FilesPanel() {
  const sessionId = useApp((s) => (s.files.open ? (s.open?.id ?? null) : null));
  return sessionId === null ? null : <Panel key={sessionId} sessionId={sessionId} />;
}

function Panel({ sessionId }: { sessionId: string }) {
  const { at, tab, path } = useApp((s) => s.files);
  const closeFiles = useApp((s) => s.closeFiles);
  const setFilesTab = useApp((s) => s.setFilesTab);
  const showFiles = useApp((s) => s.showFiles);
  const rewound = useRewind((s) => s.at !== null);
  const shows: Shows = at === null ? "latest" : rewound ? "rewound" : "step";
  const when = useApp((s) =>
    s.open && s.files.at !== null ? describePoint(s.open.transcript, s.files.at) : null,
  );
  const changes = useDerived<Changes>((s) =>
    s.open ? changesAt(s.open.transcript, s.files.at) : NOTHING,
  );
  const files = useDerived<Files>((s) =>
    s.open ? filesAt(s.open.transcript, s.files.at) : NOTHING,
  );
  const records = useApp((s) => s.open?.transcript.config?.features.snapshots !== false);

  const range = changes.state === "range" ? changes : null;
  const changed = range && workspace.changes(sessionId, range.from, range.to);
  const listed = useSettled(changed, range);
  const shown =
    listed.result?.state === "ready" && listed.of !== null
      ? { range: listed.of, changes: listed.result.data }
      : null;

  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const toggleFolder = (folder: string): void =>
    setOpened((now) => {
      const next = new Set(now);
      if (!next.delete(folder)) next.add(folder);
      return next;
    });

  const panel = useRef<HTMLElement>(null);
  usePanelFocus(panel);
  const id = useId();

  // With the focus inside it the panel takes Escape: see the order in `App`.
  const onKeyDown = (event: KeyboardEvent<HTMLElement>): void => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    closeFiles();
  };

  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>): void => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    const other = TABS.find((one) => one.id !== tab);
    if (!other) return;
    event.preventDefault();
    setFilesTab(other.id);
    document.getElementById(`${id}-${other.id}`)?.focus();
  };

  const absent = ({ text, allFiles }: Absence): ReactNode => (
    <Note
      action={
        allFiles && (
          <button type="button" className="btn ghost" onClick={() => setFilesTab("all")}>
            All files
          </button>
        )
      }
    >
      {text}
    </Note>
  );

  const changesBody = (): ReactNode => {
    if (changes.state !== "range") return absent(noChanges(changes.state, shows, records));
    if (shown !== null) {
      return shown.changes.length === 0 ? (
        absent(noChanges("unchanged", shows, records))
      ) : (
        <ChangesView
          sessionId={sessionId}
          range={shown.range}
          changes={shown.changes}
          path={path}
        />
      );
    }
    if (changed !== null && listed.result?.state === "error") {
      return <Failed message={listed.result.message} onRetry={() => loader.retry(changed)} />;
    }
    return <Loading rows="files" />;
  };

  return (
    <aside className="files-panel" aria-label="Files" ref={panel} onKeyDown={onKeyDown}>
      <div className="files-head">
        <div className="tabs" role="tablist" aria-label="Files to list">
          {TABS.map((one) => (
            <button
              key={one.id}
              type="button"
              role="tab"
              className="tab"
              id={`${id}-${one.id}`}
              aria-selected={one.id === tab}
              aria-controls={`${id}-body`}
              tabIndex={one.id === tab ? 0 : -1}
              data-autofocus={one.id === tab ? "" : undefined}
              onClick={() => setFilesTab(one.id)}
              onKeyDown={onTabKey}
            >
              {one.label}
              {one.id === "changes" && shown !== null && shown.changes.length > 0
                ? ` ${shown.changes.length}`
                : null}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="icon-btn files-close"
          aria-label="Close files"
          onClick={closeFiles}
        >
          <Icon name="close" size={18} />
          <Icon name="chevron" size={18} />
        </button>
      </div>
      {when !== null && (
        <p className="files-point">
          {files.state === "readable" ? "Files as they were" : "No files were recorded"} {when}.
          {/* From a view that is rewound this takes the whole view back, as the bar in the dock
              does. On a phone the panel covers that bar. */}
          <button type="button" className="link" onClick={() => showFiles(null)}>
            {rewound ? "Back to now" : "Back to latest"}
          </button>
        </p>
      )}
      <div
        className="files-body"
        role="tabpanel"
        id={`${id}-body`}
        aria-labelledby={`${id}-${tab}`}
      >
        {tab === "changes" ? (
          changesBody()
        ) : files.state === "readable" ? (
          <AllFilesTab
            sessionId={sessionId}
            source={files.source}
            latest={shows === "latest"}
            path={path}
            opened={opened}
            onToggle={toggleFolder}
          />
        ) : (
          absent(noFiles(files.state, shows))
        )}
      </div>
    </aside>
  );
}

function AllFilesTab({
  sessionId,
  source,
  latest,
  path,
  opened,
  onToggle,
}: {
  sessionId: string;
  source: Source;
  latest: boolean;
  path: string | null;
  opened: ReadonlySet<string>;
  onToggle: (folder: string) => void;
}) {
  const listing = workspace.listing(sessionId, source);
  const listed = useSettled(listing, source);
  if (listed.result?.state === "error") {
    return <Failed message={listed.result.message} onRetry={() => loader.retry(listing)} />;
  }
  if (listed.result?.state !== "ready") return <Loading rows="files" />;
  if (listed.result.data.length === 0) {
    return (
      <Note>{latest ? "The workspace is empty." : "The workspace was empty at this point."}</Note>
    );
  }
  return (
    <AllFiles
      sessionId={sessionId}
      source={listed.of}
      entries={listed.result.data}
      path={path}
      opened={opened}
      onToggle={onToggle}
    />
  );
}
