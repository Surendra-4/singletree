// The marks on the line that runs down the left of the conversation: a node for each message,
// a tick for each call of an agent block, and the row that says where a rewound view stands.
// Where the line is drawn, and that it is not drawn on a phone, is in line.css, which the thread
// loads after its own styles.

import { memo } from "react";
import { useRewind } from "../../state/rewind";
import type { Entry, ToolEntry } from "../../state/thread";
import { Ring } from "../Ring";
import { callMark, firstWords, tickWords } from "./words";

/** From this many calls on, the ticks of a block stand closer together. */
const DENSE_FROM = 21;

/** A call the log has closed: it went through, failed, or never ran. An open one has no tick yet. */
export const isClosedCall = (entry: Entry): entry is ToolEntry =>
  entry.kind === "tool" &&
  entry.outcome !== "proposed" &&
  entry.outcome !== "waiting" &&
  entry.outcome !== "running";

/**
 * The tick of one call. `here` marks the call whose end the view is rewound to. It stands in
 * the stack of its block, and level with its own line in a work list that is unfolded.
 */
export function Tick({ entry, here }: { entry: ToolEntry; here: boolean }) {
  const to = useRewind((s) => s.to);
  const failed = callMark(entry)?.tone === "bad" || undefined;
  const { afterSeq } = entry;
  // Only a call the workspace was recorded after is a point the files can go back to.
  if (!entry.recorded || afterSeq === null) {
    return (
      <span
        className="tick"
        data-failed={failed}
        title={tickWords(entry, false)}
        aria-hidden="true"
      />
    );
  }
  const name = tickWords(entry, true);
  return (
    <button
      type="button"
      className="tick"
      data-recorded=""
      data-failed={failed}
      aria-label={name}
      aria-current={here || undefined}
      title={name}
      onClick={() => to(afterSeq)}
    />
  );
}

/** The ticks of some calls of one block, oldest first. `of` is how many calls the block has. */
export const Ticks = memo(function Ticks({
  calls,
  of,
  here,
  future,
}: {
  calls: readonly ToolEntry[];
  of: number;
  /** The view is rewound to a point before these calls, in the middle of their block. */
  future?: boolean;
  /** The event the view is rewound to, if it is the end of one of these calls. */
  here: number | null;
}) {
  if (calls.length === 0) return null;
  return (
    <div
      className="ticks"
      data-dense={of >= DENSE_FROM || undefined}
      data-future={future || undefined}
    >
      {calls.map((entry) => (
        <Tick key={entry.key} entry={entry} here={here !== null && entry.afterSeq === here} />
      ))}
    </div>
  );
});

/** The node of a message. It rewinds to `seq`, the point before the message, when there is one. */
export function Node({ seq, text }: { seq: number | null; text: string }) {
  const to = useRewind((s) => s.to);
  if (seq === null) return <span className="node" aria-hidden="true" />;
  return (
    <button
      type="button"
      className="node"
      aria-label={`Rewind to before this message: ${firstWords(text)}`}
      title="Rewind to before this message"
      onClick={() => to(seq)}
    />
  );
}

/**
 * What a row of the thread is followed by: a block, one that is at work, or the row that marks
 * where a rewound view stands. The row draws the line down to it, over a gap that depends on it.
 */
export type Next = "user" | "agent" | "work" | "fork" | "here";

/** Where a rewound view stands: the ring, and under it what had not happened yet. */
export function Here({ next }: { next?: Next | undefined }) {
  return (
    <p className="here" data-next={next}>
      <Ring state="idle" large />
      You are here. What follows has not happened at this point.
    </p>
  );
}
