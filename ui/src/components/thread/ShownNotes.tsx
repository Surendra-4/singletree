// The line at the start of a thread for a session that was shown the notes of earlier sessions.
// It opens to the notes, as they were when the session got them.

import { memo, useId, useRef, useState } from "react";
import type { NotesBlock } from "../../state/thread";
import { Icon } from "../Icon";
import { useThread } from "./context";

export const ShownNotes = memo(function ShownNotes({
  block,
  future,
}: {
  block: NotesBlock;
  /** The view is rewound to a point before the notes were shown. */
  future: boolean;
}) {
  const { opened } = useThread();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const listId = useId();
  const count = block.notes.length;

  return (
    <div
      ref={box}
      className="shown"
      data-future={future || undefined}
      data-seq-start={block.seq}
      data-seq-end={block.seq}
    >
      <button
        type="button"
        className="work-line"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => {
          if (!open) opened(box.current);
          setOpen(!open);
        }}
      >
        <Icon name="chevron" size={14} />
        <span>
          The agent was shown {count} {count === 1 ? "note" : "notes"} from earlier sessions
        </span>
      </button>
      {open && (
        <div id={listId} className="opened">
          <div>
            <ul className="shown-list">
              {block.notes.map((note) => (
                <li key={note.id}>{note.text}</li>
              ))}
            </ul>
            <a className="link" href="#/memory">
              Manage notes
            </a>
          </div>
        </div>
      )}
    </div>
  );
});
