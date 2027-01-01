// The memory page: the notes that sessions keep across sessions. A person reads them here, adds
// one, deletes one or all of them.

import { type FormEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import { describeError } from "../api/client";
import type { Note, SessionRecord } from "../api/types";
import { firstWords, formatAgo } from "../format";
import { useApp } from "../state/app";
import { noteLength, useNotes } from "../state/notes";
import { Dialog } from "./Dialog";
import { Icon } from "./Icon";
import { Notice } from "./Notice";
import { titleOf } from "./Rail";
import "./memory.css";

/** What a copy of a deleted note does, said wherever one is deleted. */
const COPIES = "in the logs of old sessions stay until those sessions are deleted.";

/**
 * Where a note came from: a link while that session exists. `source` is undefined until the
 * server has said whether it does.
 */
function From({ source }: { source: SessionRecord | null | undefined }) {
  if (source === undefined) return null;
  if (source === null) return <span> · from a deleted session</span>;
  return (
    <span>
      {" "}
      · from{" "}
      <a className="link" href={`#/s/${encodeURIComponent(source.id)}`}>
        {titleOf(source)}
      </a>
    </span>
  );
}

function NoteRow({
  note,
  source,
  onDelete,
}: {
  note: Note;
  source: SessionRecord | null | undefined;
  onDelete: () => void;
}) {
  const { text, written_by, created_at, session_id } = note;
  return (
    <li>
      <div className="note-words">
        <p>{text}</p>
        <p className="note-facts">
          {written_by === "model" ? "Saved by the agent" : "Added by you"} ·{" "}
          <time dateTime={created_at} title={new Date(created_at).toLocaleString()}>
            {formatAgo(created_at, Date.now())}
          </time>
          {session_id !== null && <From source={source} />}
        </p>
      </div>
      <button
        type="button"
        className="icon-btn"
        aria-label={`Delete the note “${firstWords(text)}”`}
        title="Delete"
        onClick={onDelete}
      >
        <Icon name="trash" />
      </button>
    </li>
  );
}

export function MemoryPage() {
  // Null until the server has said.
  const memory = useApp((s) => s.meta?.memory ?? null);
  const maxChars = useApp((s) => s.meta?.limits.max_note_chars ?? null);
  const connection = useApp((s) => s.connection);
  const sessions = useApp((s) => s.sessions);
  const listed = useApp((s) => s.sessionsLoad.state === "ready");
  const { notes, cursor, failed, sources, read, readOlder, add, remove, removeAll, findSources } =
    useNotes();
  const [draft, setDraft] = useState("");
  /** What became of the last thing that was asked for. */
  const [said, setSaid] = useState<{ words: string; failed: boolean } | null>(null);
  const [adding, setAdding] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  /** The place in the list whose button gets the focus, when the one that had it is deleted. */
  const focusAt = useRef<number | null>(null);

  // biome-ignore lint/correctness/useExhaustiveDependencies: another connection has other notes
  useEffect(() => {
    setSaid(null);
    void read();
  }, [read, connection]);

  useEffect(() => {
    if (!listed) return;
    const known = new Set(sessions.map((session) => session.id));
    findSources(
      (notes ?? []).flatMap(({ session_id }) =>
        session_id !== null && !known.has(session_id) ? [session_id] : [],
      ),
    );
  }, [notes, sessions, listed, findSources]);

  useLayoutEffect(() => {
    const at = focusAt.current;
    if (at === null || !notes) return;
    focusAt.current = null;
    // Whoever has gone on to something else meanwhile is left there.
    if (document.activeElement !== document.body) return;
    const buttons = list.current?.querySelectorAll<HTMLButtonElement>("button");
    const next = buttons?.[Math.min(at, buttons.length - 1)];
    (next ?? field.current)?.focus();
  }, [notes]);

  const failure = (error: unknown) => setSaid({ words: describeError(error), failed: true });
  const done = (words: string) => setSaid({ words, failed: false });

  const text = draft.trim();
  const length = noteLength(text);
  const over = maxChars !== null && length > maxChars;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (text === "" || adding || over) return;
    setAdding(true);
    setSaid(null);
    add(text)
      .then((outcome) => {
        setDraft("");
        done(outcome === "kept" ? "That note is already kept." : "Note added.");
      }, failure)
      .finally(() => setAdding(false));
  };

  const deleteOne = (id: string, at: number) => {
    setSaid(null);
    focusAt.current = at;
    remove(id).then(
      (outcome) =>
        done(
          outcome === "gone"
            ? "That note was already deleted."
            : `Note deleted. Its copies ${COPIES}`,
        ),
      (error: unknown) => {
        focusAt.current = null;
        failure(error);
      },
    );
  };

  const deleteAll = () => {
    setConfirming(false);
    setSaid(null);
    removeAll().then(() => {
      done(`All notes deleted. Their copies ${COPIES}`);
      field.current?.focus();
    }, failure);
  };

  const older = () => {
    setLoadingOlder(true);
    setSaid(null);
    readOlder()
      .catch(failure)
      .finally(() => setLoadingOlder(false));
  };

  const sourceOf = (id: string | null) =>
    id === null ? undefined : (sessions.find((session) => session.id === id) ?? sources[id]);
  const empty = notes !== null && notes.length === 0 && cursor === null;

  return (
    <div className="stage">
      <div className="memory">
        <div className="memory-column">
          <p className="memory-lead">
            {memory === false
              ? "Memory is off on this server: sessions read no notes, and none can be added. Notes kept from before can still be deleted."
              : "Short notes kept across sessions. A session with memory on is shown the newest when it starts, can search them and can save more."}
          </p>
          {memory && (
            <form className="memory-add" onSubmit={submit}>
              <input
                ref={field}
                className="input"
                aria-label="New note"
                placeholder="A fact or preference to keep"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                aria-invalid={over}
                aria-describedby={over ? "note-over" : undefined}
              />
              <button type="submit" className="btn primary" disabled={text === "" || over}>
                Add
              </button>
            </form>
          )}
          {memory && over && (
            <p className="memory-problem" id="note-over" role="status">
              The note has {length.toLocaleString()} characters; the limit is{" "}
              {maxChars.toLocaleString()}.
            </p>
          )}
          {/* It is there from the start, so that what it says is announced when it is said. */}
          <p className="memory-said" role="status">
            {said?.failed === false ? said.words : ""}
          </p>
          {said?.failed && (
            <p className="memory-problem" role="alert">
              {said.words}
            </p>
          )}

          {failed !== null ? (
            <Notice
              actions={
                <button type="button" className="btn primary" onClick={() => void read()}>
                  Try again
                </button>
              }
            >
              The notes could not be read. {failed}
            </Notice>
          ) : notes === null ? (
            <p className="memory-quiet late" role="status">
              Loading the notes
            </p>
          ) : empty ? (
            <p className="memory-quiet">
              {memory === false
                ? "No notes are kept."
                : "No notes yet. A session with memory on saves them, and you can add your own."}
            </p>
          ) : (
            <div>
              <div className="memory-head">
                <button type="button" className="btn text" onClick={() => setConfirming(true)}>
                  Delete all
                </button>
              </div>
              <ul ref={list} className="notes" aria-label="Notes">
                {notes.map((note, at) => (
                  <NoteRow
                    key={note.id}
                    note={note}
                    source={sourceOf(note.session_id)}
                    onDelete={() => deleteOne(note.id, at)}
                  />
                ))}
              </ul>
              {cursor !== null && (
                <button
                  type="button"
                  className="link memory-more"
                  disabled={loadingOlder}
                  onClick={older}
                >
                  {loadingOlder ? "Loading older notes" : "Load older notes"}
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {confirming && (
        <Dialog title="Delete all notes?" onClose={() => setConfirming(false)}>
          <div className="dialog-body">
            <p>
              Every note is deleted. This cannot be undone. Copies stay in the logs of the sessions
              that were shown a note or saved one, until those sessions are deleted.
            </p>
            <footer className="dialog-foot">
              <button
                type="button"
                className="btn ghost"
                data-autofocus
                onClick={() => setConfirming(false)}
              >
                Keep
              </button>
              <button type="button" className="btn primary" onClick={deleteAll}>
                Delete all notes
              </button>
            </footer>
          </div>
        </Dialog>
      )}
    </div>
  );
}
