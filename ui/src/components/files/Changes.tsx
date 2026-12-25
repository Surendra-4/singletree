// The changes tab: the files that differ between two records of the workspace, and the diff of
// the one that is open.

import { memo, useEffect, useMemo } from "react";
import type { FileChange } from "../../api/types";
import { Toned } from "../../code/Toned";
import { languageOf } from "../../code/tones";
import { formatBytes } from "../../format";
import { loader, useApp, workspace } from "../../state/app";
import type { FileBody, FileSides, FileStat } from "../../state/workspace";
import { useSettled } from "./hooks";
import { useRoving } from "./keys";
import { LINE_HEIGHT, Lines } from "./Lines";
import { Failed, FilePath, Loading, Note } from "./parts";
import { type DiffRow, fileDiff } from "./rows";

export interface Range {
  /** Null is the empty workspace. */
  from: string | null;
  to: string;
}

const KIND = { added: "new", modified: null, deleted: "deleted" } as const;
/** Said above a file that is all new or all gone, which is shown whole. */
const WHOLE = { added: "New file", modified: null, deleted: "Deleted file" } as const;
const SIGN = { same: "", add: "+", del: "−" } as const;
const HUNK_HEIGHT = 30;

function Counts({ stat }: { stat: FileStat | undefined }) {
  if (!stat || stat.added === null || stat.removed === null) return null;
  if (stat.added + stat.removed === 0) return null;
  return (
    <span className="st">
      {stat.added > 0 && <span className="plus">+{stat.added}</span>}
      {stat.added > 0 && stat.removed > 0 && " "}
      {stat.removed > 0 && <span className="minus">−{stat.removed}</span>}
    </span>
  );
}

export function ChangesView({
  sessionId,
  range,
  changes,
  path,
}: {
  sessionId: string;
  range: Range;
  /** What differs between the two ends of `range`. Not empty. */
  changes: readonly FileChange[];
  /** The file the user opened. The first one is open until they open another. */
  path: string | null;
}) {
  const selectFile = useApp((s) => s.selectFile);
  const stats = useSettled(workspace.stats(sessionId, range.from, range.to), null).result;
  const counted = useMemo(
    () => new Map(stats?.state === "ready" ? stats.data.map((stat) => [stat.path, stat]) : []),
    [stats],
  );
  const selected = changes.find((change) => change.path === path) ?? changes[0];
  const roving = useRoving<HTMLUListElement>(
    changes.map((change) => change.path),
    selected?.path ?? null,
  );

  // A file opened from outside the panel can be far down the list.
  const { list } = roving;
  const selectedPath = selected?.path;
  useEffect(() => {
    if (selectedPath === undefined) return;
    list.current?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
  }, [list, selectedPath]);

  return (
    <>
      <ul className="file-list" aria-label="Changed files" ref={roving.list}>
        {changes.map((change, index) => (
          <li key={change.path}>
            <button
              type="button"
              className="file"
              aria-current={change === selected ? "true" : undefined}
              onClick={() => selectFile(change.path)}
              tabIndex={roving.tabIndex(change.path)}
              onKeyDown={(event) => roving.onKey(event, index)}
              {...roving.row(change.path, index)}
            >
              <FilePath path={change.path} />
              {KIND[change.change] && <span className="kind">{KIND[change.change]}</span>}
              <Counts stat={counted.get(change.path)} />
            </button>
          </li>
        ))}
      </ul>
      {selected && (
        <ChangeDiff key={selected.path} sessionId={sessionId} range={range} change={selected} />
      )}
    </>
  );
}

function ChangeDiff({
  sessionId,
  range,
  change,
}: {
  sessionId: string;
  range: Range;
  change: FileChange;
}) {
  const resource = workspace.sides(sessionId, range.from, range.to, change);
  const sides = useSettled(resource, change);
  if (sides.result?.state === "ready") {
    return <SidesDiff change={sides.of} sides={sides.result.data} />;
  }
  if (sides.result?.state === "error") {
    return <Failed message={sides.result.message} onRetry={() => loader.retry(resource)} />;
  }
  return <Loading rows="lines" />;
}

const sizeOf = (body: FileBody | null): string | null =>
  body?.kind === "binary" ? formatBytes(body.bytes) : null;

/** Why a change has no lines to show, or null when both of its sides are text. */
function notText(change: FileChange, { before, after }: FileSides): string | null {
  if (before?.kind === "too_large" || after?.kind === "too_large") {
    return "This file is too large to show, so there is no line diff. The server serves files up to 1 MB.";
  }
  if (before?.kind !== "binary" && after?.kind !== "binary") return null;
  if (change.change === "added") return `New binary file, ${sizeOf(after)}. Not shown.`;
  if (change.change === "deleted") return `Deleted binary file, ${sizeOf(before)}. Not shown.`;
  const sizes = [sizeOf(before), sizeOf(after)].filter((size) => size !== null);
  return `Binary file, ${sizes.join(" before, ")}${sizes.length === 2 ? " now" : ""}. No line diff.`;
}

function SidesDiff({ change, sides }: { change: FileChange; sides: FileSides }) {
  const refusal = notText(change, sides);
  const before = sides.before?.kind === "text" ? sides.before.text : "";
  const after = sides.after?.kind === "text" ? sides.after.text : "";
  const heading = WHOLE[change.change];
  const diff = useMemo(
    () => (refusal === null ? fileDiff(before, after, heading, languageOf(change.path)) : null),
    [refusal, before, after, heading, change.path],
  );
  // A file shown whole has one side, so one column of numbers.
  const whole = heading !== null;

  if (diff === null) return <Note>{refusal}</Note>;
  if (diff.added + diff.removed === 0) {
    return (
      <Note>
        {change.change === "added"
          ? "New file. It is empty."
          : change.change === "deleted"
            ? "Deleted file. It was empty."
            : "The text is the same before and after."}
      </Note>
    );
  }
  return (
    <Lines
      label={`Changes in ${change.path}: ${diff.added} added, ${diff.removed} removed`}
      rows={diff.rows}
      heightOf={(row) => (row.kind === "hunk" ? HUNK_HEIGHT : LINE_HEIGHT)}
      numbers={whole ? 1 : 2}
      columns={diff.columns}
      lastLine={diff.lastLine}
    >
      {(row) => <Row row={row} whole={whole} />}
    </Lines>
  );
}

/** Memoised: while the diff scrolls, only the rows that come into view are drawn. */
const Row = memo(function Row({ row, whole }: { row: DiffRow; whole: boolean }) {
  if (row.kind === "hunk") return <div className={whole ? "hunk whole" : "hunk"}>{row.text}</div>;
  const { kind, before, after } = row.line;
  return (
    <div className={`ln ${kind}`}>
      <span className="gut">
        {whole ? (
          <span className="no">{before ?? after}</span>
        ) : (
          <>
            <span className="no">{before}</span>
            <span className="no">{after}</span>
          </>
        )}
        <span className="sg">{SIGN[kind]}</span>
      </span>
      <span className="tx">
        <Toned spans={row.spans} />
      </span>
    </div>
  );
});
