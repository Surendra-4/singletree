import { Fragment, memo, useMemo } from "react";
import { diffLines, diffStats, toHunks } from "../diff/lines";

const SIGN = { same: " ", add: "+", del: "−" } as const;

/** A unified line diff of two texts, with unchanged stretches folded away. */
export const DiffView = memo(function DiffView({
  before,
  after,
}: {
  before: string;
  after: string;
}) {
  const { hunks, skippedAfter, stats } = useMemo(() => {
    const lines = diffLines(before, after);
    return { ...toHunks(lines), stats: diffStats(lines) };
  }, [before, after]);

  if (hunks.length === 0) return <p className="diff-empty">No difference.</p>;

  const skip = (count: number) => (
    <div className="diff-skip">
      {count} unchanged line{count === 1 ? "" : "s"}
    </div>
  );

  return (
    <figure className="diff" aria-label={`Diff: ${stats.added} added, ${stats.removed} removed`}>
      <div className="diff-body">
        {hunks.map((hunk) => (
          <Fragment key={`${hunk.lines[0]?.before}:${hunk.lines[0]?.after}`}>
            {hunk.skippedBefore > 0 && skip(hunk.skippedBefore)}
            {hunk.lines.map((line) => (
              <div
                key={`${line.kind}:${line.before}:${line.after}`}
                className={`diff-line diff-${line.kind}`}
              >
                <span className="diff-no">{line.before ?? ""}</span>
                <span className="diff-no">{line.after ?? ""}</span>
                <span className="diff-sign">{SIGN[line.kind]}</span>
                <span className="diff-text">{line.text}</span>
              </div>
            ))}
          </Fragment>
        ))}
        {skippedAfter > 0 && skip(skippedAfter)}
      </div>
    </figure>
  );
});
