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

/**
 * A path that gives up its folders before its name when the row is too narrow for both. The two
 * parts are drawn apart, which a screen reader would read as two words, so it is given the path
 * whole and the drawn parts are kept from it.
 */
export function FilePath({ path }: { path: string }) {
  const cut = path.lastIndexOf("/") + 1;
  return (
    <span className="path">
      <span className="sr-only">{path}</span>
      {cut > 0 && (
        <span className="path-dir" aria-hidden="true">
          {path.slice(0, cut)}
        </span>
      )}
      <span className="path-name" aria-hidden="true">
        {path.slice(cut)}
      </span>
    </span>
  );
}
