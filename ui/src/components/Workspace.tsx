// The workspace as of the timeline's position: the files of the newest snapshot at or before
// that event, a viewer, and what changed since the snapshot before it.

import { useMemo, useState } from "react";
import type { DirEntry, FileChange } from "../api/types";
import { formatBytes, notRecordedWhy } from "../format";
import { api } from "../state/app";
import type { RecordedSnapshot, Snapshot } from "../state/transcript";
import { type Loaded, useLoad } from "../state/useLoad";
import { DiffView } from "./DiffView";
import { Icon } from "./Icon";

interface TreeRow {
  path: string;
  name: string;
  depth: number;
  isDir: boolean;
  size: number;
}

/** Files as an indented list, with the folders their paths imply. */
function treeOf(entries: DirEntry[]): TreeRow[] {
  const rows: TreeRow[] = [];
  const seen = new Set<string>();
  const sorted = entries.filter((e) => !e.is_dir).sort((a, b) => a.path.localeCompare(b.path));
  for (const entry of sorted) {
    const parts = entry.path.split("/");
    for (let depth = 0; depth < parts.length - 1; depth += 1) {
      const dir = parts.slice(0, depth + 1).join("/");
      if (!seen.has(dir)) {
        seen.add(dir);
        rows.push({ path: dir, name: parts[depth] ?? "", depth, isDir: true, size: 0 });
      }
    }
    rows.push({
      path: entry.path,
      name: parts.at(-1) ?? "",
      depth: parts.length - 1,
      isDir: false,
      size: entry.size,
    });
  }
  return rows;
}

function decode(bytes: Uint8Array): string | null {
  return bytes.includes(0) ? null : new TextDecoder().decode(bytes);
}

function Status<T>({
  load,
  children,
}: {
  load: Loaded<T>;
  children: (data: T) => React.ReactNode;
}) {
  if (load.state === "ready") return <>{children(load.data)}</>;
  if (load.state === "error") {
    return (
      <div className="panel-message" role="alert">
        <p>{load.message}</p>
        <button type="button" className="btn" onClick={load.retry}>
          Try again
        </button>
      </div>
    );
  }
  return (
    <div className="panel-skeleton" role="status" aria-busy="true" aria-label="Loading">
      <span style={{ width: "58%" }} />
      <span style={{ width: "74%" }} />
      <span style={{ width: "46%" }} />
    </div>
  );
}

const MAX_LINES = 3000;

function FileView({
  sessionId,
  snapshotId,
  cacheKey,
  path,
}: {
  sessionId: string;
  snapshotId: string | undefined;
  cacheKey: string;
  path: string;
}) {
  const content = useLoad(
    `${cacheKey}|file|${path}`,
    () => api.fileContent(sessionId, path, snapshotId),
    snapshotId !== undefined,
  );
  return (
    <Status load={content}>
      {(bytes) => {
        const text = decode(bytes);
        if (text === null)
          return (
            <p className="panel-message">Binary file, {formatBytes(bytes.length)}. Not shown.</p>
          );
        const lines = text.replace(/\n$/, "").split("\n");
        return (
          <>
            <pre className="code">
              {lines.slice(0, MAX_LINES).map((line, at) => (
                <span key={at} className="code-line">
                  {line}
                  {"\n"}
                </span>
              ))}
            </pre>
            {lines.length > MAX_LINES && (
              <p className="panel-message">
                Showing the first {MAX_LINES} of {lines.length} lines.
              </p>
            )}
          </>
        );
      }}
    </Status>
  );
}

function ChangeView({
  sessionId,
  change,
  to,
  from,
}: {
  sessionId: string;
  change: FileChange;
  to: string;
  from: string | undefined;
}) {
  const sides = useLoad(`${sessionId}|change|${from ?? ""}|${to}|${change.path}`, async () => {
    const [before, after] = await Promise.all([
      change.change === "added" || from === undefined
        ? null
        : api.fileContent(sessionId, change.path, from),
      change.change === "deleted" ? null : api.fileContent(sessionId, change.path, to),
    ]);
    return { before: before ? decode(before) : "", after: after ? decode(after) : "" };
  });
  return (
    <Status load={sides}>
      {({ before, after }) =>
        before === null || after === null ? (
          <p className="panel-message">Binary file. No line diff.</p>
        ) : (
          <DiffView before={before} after={after} />
        )
      }
    </Status>
  );
}

const CHANGE_WORDS = { added: "Added", modified: "Modified", deleted: "Deleted" } as const;
const CHANGE_SIGN = { added: "A", modified: "M", deleted: "D" } as const;

export function Workspace({
  sessionId,
  snapshot,
  notRecorded,
  previous,
  atSeq,
  head,
  onClose,
}: {
  sessionId: string;
  /** The snapshot the workspace is read from: the newest at or before the timeline's position. */
  snapshot: RecordedSnapshot | null;
  /** Set instead of `snapshot` when recording the workspace failed at that point. */
  notRecorded: Snapshot | null;
  /** The recorded snapshot before that point, which the changes are measured against. */
  previous: RecordedSnapshot | null;
  atSeq: number;
  head: number;
  onClose: (() => void) | null;
}) {
  const [tab, setTab] = useState<"files" | "changes">("files");
  const [selected, setSelected] = useState<string | null>(null);
  const atHead = atSeq >= head;
  const cacheKey = `${sessionId}|${snapshot?.id ?? `live@${head}`}`;
  const canList = snapshot !== null || atHead;

  const files = useLoad(
    canList ? `${cacheKey}|files` : null,
    () => api.listFiles(sessionId, snapshot?.id),
    snapshot !== null,
  );
  const changes = useLoad(
    snapshot ? `${sessionId}|diff|${previous?.id ?? ""}|${snapshot.id}` : null,
    () => api.diff(sessionId, snapshot?.id ?? "", previous?.id),
  );
  const tree = useMemo(() => (files.state === "ready" ? treeOf(files.data.entries) : []), [files]);
  const changeList = changes.state === "ready" ? changes.data.changes : [];
  const selectedChange = changeList.find((c) => c.path === selected);
  const selectedFile = tree.find((row) => !row.isDir && row.path === selected);

  return (
    <aside className="workspace" aria-label="Workspace">
      <header className="workspace-head">
        <div>
          <h2>Workspace</h2>
          <p className="workspace-as-of">
            {notRecorded
              ? atHead
                ? `Current files. Not recorded at event ${notRecorded.seq}`
                : `Not recorded at event ${notRecorded.seq}`
              : snapshot
                ? snapshot.seq === atSeq
                  ? `Snapshot taken at event ${snapshot.seq}`
                  : `As of event ${snapshot.seq}, the last snapshot before event ${atSeq}`
                : atHead
                  ? "Current files, no snapshot yet"
                  : `No snapshot yet at event ${atSeq}`}
          </p>
        </div>
        {onClose && (
          <button type="button" className="icon-btn" aria-label="Close workspace" onClick={onClose}>
            <Icon name="close" />
          </button>
        )}
      </header>

      <div className="tabs" role="tablist" aria-label="Workspace views">
        <button
          type="button"
          role="tab"
          id="tab-files"
          aria-selected={tab === "files"}
          aria-controls="pane-workspace"
          onClick={() => setTab("files")}
        >
          Files
        </button>
        <button
          type="button"
          role="tab"
          id="tab-changes"
          aria-selected={tab === "changes"}
          aria-controls="pane-workspace"
          onClick={() => setTab("changes")}
        >
          Changes{snapshot && changes.state === "ready" ? ` (${changeList.length})` : ""}
        </button>
      </div>

      <div
        className="workspace-body"
        role="tabpanel"
        id="pane-workspace"
        aria-labelledby={tab === "files" ? "tab-files" : "tab-changes"}
      >
        {notRecorded && (
          <p className="panel-message" role="status">
            The workspace was not recorded at event {notRecorded.seq}:{" "}
            {notRecordedWhy(notRecorded.reason)}.{" "}
            {atHead
              ? "These are the files as they are now; this point has no diff and cannot be forked."
              : previous
                ? `The last recorded state is from event ${previous.seq}. It is not shown here, because it is not what the files were at this point.`
                : "Nothing was recorded before it either."}
          </p>
        )}
        {!canList && !notRecorded && (
          <p className="panel-message">
            Singletree records the workspace after each call that changes it (an edit, a write, a
            command). Move the timeline to a later event, or to a square mark, to see the files as
            they were.
          </p>
        )}

        {tab === "files" && canList && (
          <Status load={files}>
            {() =>
              tree.length === 0 ? (
                <p className="panel-message">The workspace is empty.</p>
              ) : (
                <ul className="files">
                  {tree.map((row) => (
                    <li
                      key={`${row.isDir ? "d" : "f"}:${row.path}`}
                      style={{ paddingInlineStart: `${row.depth * 16}px` }}
                    >
                      {row.isDir ? (
                        <span className="files-dir">
                          <Icon name="folder" size={14} />
                          {row.name}
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="files-file"
                          aria-current={selected === row.path ? "true" : undefined}
                          onClick={() => setSelected(selected === row.path ? null : row.path)}
                        >
                          <Icon name="file" size={14} />
                          <span className="files-name">{row.name}</span>
                          {snapshot === null && (
                            <span className="files-size num">{formatBytes(row.size)}</span>
                          )}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )
            }
          </Status>
        )}

        {tab === "changes" && snapshot && (
          <Status load={changes}>
            {() =>
              changeList.length === 0 ? (
                <p className="panel-message">
                  Nothing changed between this snapshot and the one before it.
                </p>
              ) : (
                <ul className="files">
                  {!previous && (
                    <li className="files-note">
                      This is the session's first snapshot, so every file in it counts as added.
                    </li>
                  )}
                  {changeList.map((change) => (
                    <li key={change.path}>
                      <button
                        type="button"
                        className="files-file"
                        aria-current={selected === change.path ? "true" : undefined}
                        onClick={() => setSelected(selected === change.path ? null : change.path)}
                      >
                        <span
                          className={`change change-${change.change}`}
                          title={CHANGE_WORDS[change.change]}
                        >
                          {CHANGE_SIGN[change.change]}
                          <span className="sr-only"> {CHANGE_WORDS[change.change]}</span>
                        </span>
                        <span className="files-name">{change.path}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )
            }
          </Status>
        )}
        {tab === "changes" && !snapshot && !notRecorded && atHead && (
          <p className="panel-message">
            Changes appear once the agent has changed a file. Each one is measured against the
            snapshot before it.
          </p>
        )}
      </div>

      {tab === "files" && selectedFile && (
        <section className="viewer" aria-label={`File ${selectedFile.path}`}>
          <header className="viewer-head">
            <span className="viewer-path">{selectedFile.path}</span>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close file"
              onClick={() => setSelected(null)}
            >
              <Icon name="close" size={14} />
            </button>
          </header>
          <div className="viewer-body">
            <FileView
              sessionId={sessionId}
              snapshotId={snapshot?.id}
              cacheKey={cacheKey}
              path={selectedFile.path}
            />
          </div>
        </section>
      )}
      {tab === "changes" && snapshot && selectedChange && (
        <section className="viewer" aria-label={`Changes to ${selectedChange.path}`}>
          <header className="viewer-head">
            <span className="viewer-path">{selectedChange.path}</span>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close diff"
              onClick={() => setSelected(null)}
            >
              <Icon name="close" size={14} />
            </button>
          </header>
          <div className="viewer-body">
            <ChangeView
              sessionId={sessionId}
              change={selectedChange}
              to={snapshot.id}
              from={previous?.id}
            />
          </div>
        </section>
      )}
    </aside>
  );
}
