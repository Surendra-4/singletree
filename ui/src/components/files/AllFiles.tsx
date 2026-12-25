// The all-files tab: the workspace as a tree of folders, and the file that is open under it.

import { type KeyboardEvent, memo, useMemo } from "react";
import type { DirEntry } from "../../api/types";
import { Toned } from "../../code/Toned";
import { languageOf, type Span, toneLines } from "../../code/tones";
import { formatBytes } from "../../format";
import { loader, useApp, workspace } from "../../state/app";
import type { Source } from "../../state/points";
import type { FileBody } from "../../state/workspace";
import { Icon } from "../Icon";
import { useSettled } from "./hooks";
import { useRoving } from "./keys";
import { Lines } from "./Lines";
import { Failed, FilePath, Loading, Note } from "./parts";
import { columnsOf, textLines } from "./rows";
import { isFile, parentRow, type TreeNode, treeOf, visibleRows } from "./tree";

export function AllFiles({
  sessionId,
  source,
  entries,
  path,
  opened,
  onToggle,
}: {
  sessionId: string;
  source: Source;
  /** The listing read from `source`. Not empty. */
  entries: readonly DirEntry[];
  /** The file the user opened. It is shown for as long as this point has it. */
  path: string | null;
  /** The folders that are open. */
  opened: ReadonlySet<string>;
  onToggle: (folder: string) => void;
}) {
  const selectFile = useApp((s) => s.selectFile);
  const tree = useMemo(() => treeOf(entries), [entries]);
  const rows = useMemo(() => visibleRows(tree, opened), [tree, opened]);
  const selected = path !== null && isFile(tree, path) ? path : null;
  const roving = useRoving<HTMLDivElement>(
    rows.map((row) => row.path),
    selected,
  );

  const activate = (row: TreeNode): void => {
    if (row.isDir) onToggle(row.path);
    else selectFile(row.path);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLElement>, row: TreeNode, index: number): void => {
    const isOpen = row.isDir && opened.has(row.path);
    if (event.key === "Enter" || event.key === " ") {
      activate(row);
    } else if (event.key === "ArrowRight" && row.isDir) {
      if (!isOpen) onToggle(row.path);
      else if (rows[index + 1]?.level === row.level + 1) roving.focus(index + 1);
    } else if (event.key === "ArrowLeft") {
      if (isOpen) onToggle(row.path);
      else roving.focus(parentRow(rows, row.path));
    } else {
      roving.onKey(event, index);
      return;
    }
    event.preventDefault();
  };

  return (
    <>
      <div className="file-list" role="tree" aria-label="All files" ref={roving.list}>
        {rows.map((row, index) => (
          <div
            key={row.path}
            className="file"
            role="treeitem"
            aria-level={row.level}
            aria-expanded={row.isDir ? opened.has(row.path) : undefined}
            aria-selected={row.path === selected}
            style={{ paddingLeft: 8 + (row.level - 1) * 14 }}
            tabIndex={roving.tabIndex(row.path)}
            onClick={() => activate(row)}
            onKeyDown={(event) => onKeyDown(event, row, index)}
            {...roving.row(row.path, index)}
          >
            <span className="twist">{row.isDir && <Icon name="chevron" size={14} />}</span>
            <span className="path-name">{row.name}</span>
          </div>
        ))}
      </div>
      {selected !== null && (
        <FileView key={selected} sessionId={sessionId} source={source} path={selected} />
      )}
    </>
  );
}

function FileView({
  sessionId,
  source,
  path,
}: {
  sessionId: string;
  source: Source;
  path: string;
}) {
  const selectFile = useApp((s) => s.selectFile);
  const resource = workspace.file(sessionId, source, path);
  const { result } = useSettled(resource, null);
  return (
    <>
      <div className="file-head">
        <FilePath path={path} />
        <button
          type="button"
          className="icon-btn"
          aria-label="Close file"
          onClick={() => selectFile(null)}
        >
          <Icon name="close" size={14} />
        </button>
      </div>
      {result?.state === "ready" ? (
        <FileBodyView path={path} body={result.data} />
      ) : result?.state === "error" ? (
        <Failed message={result.message} onRetry={() => loader.retry(resource)} />
      ) : (
        <Loading rows="lines" />
      )}
    </>
  );
}

function FileBodyView({ path, body }: { path: string; body: FileBody }) {
  const lines = useMemo(() => (body.kind === "text" ? textLines(body.text) : []), [body]);
  const columns = useMemo(() => columnsOf(lines), [lines]);
  const toned = useMemo(() => toneLines(lines, languageOf(path)), [lines, path]);
  if (body.kind === "too_large") {
    return <Note>This file is too large to show. The server serves files up to 1 MB.</Note>;
  }
  if (body.kind === "binary") {
    return <Note>Binary file, {formatBytes(body.bytes)}. Not shown.</Note>;
  }
  if (lines.length === 0) return <Note>This file is empty.</Note>;
  return (
    <Lines
      label={`Contents of ${path}`}
      rows={toned}
      numbers={1}
      columns={columns}
      lastLine={lines.length}
    >
      {(spans, index) => <Line number={index + 1} spans={spans} />}
    </Lines>
  );
}

/** Memoised: while the file scrolls, only the lines that come into view are drawn. */
const Line = memo(function Line({ number, spans }: { number: number; spans: readonly Span[] }) {
  return (
    <div className="ln">
      <span className="gut">
        <span className="no">{number}</span>
      </span>
      <span className="tx">
        <Toned spans={spans} />
      </span>
    </div>
  );
});
