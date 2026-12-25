// Small parts of the panel: a file's path, and what stands in place of content (a load in
// progress, a failure, a plain sentence).

import type { ReactNode } from "react";

const BARS = ["58%", "74%", "46%"];

/** Stands where the content will be. `rows` gives each bar the height of a row of that content. */
export function Loading({ rows }: { rows: "files" | "lines" }) {
  return (
    <output className={`files-loading files-loading-${rows}`} aria-label="Loading">
      {BARS.map((width) => (
        <span key={width} style={{ width }} />
      ))}
    </output>
  );
}

export function Failed({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="files-note" role="alert">
      <p>{message}</p>
      <button type="button" className="btn ghost" onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

export function Note({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="files-note">
      <p>{children}</p>
      {action}
    </div>
  );
}

/** A path that gives up its folders before its name when the row is too narrow for both. */
export function FilePath({ path }: { path: string }) {
  const cut = path.lastIndexOf("/") + 1;
  return (
    <span className="path">
      {cut > 0 && <span className="path-dir">{path.slice(0, cut)}</span>}
      <span className="path-name">{path.slice(cut)}</span>
    </span>
  );
}
