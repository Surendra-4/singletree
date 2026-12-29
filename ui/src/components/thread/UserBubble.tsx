import {
  type FormEvent,
  type KeyboardEvent,
  memo,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useApp } from "../../state/app";
import type { Attempts } from "../../state/family";
import { useRewind } from "../../state/rewind";
import { typing } from "../../state/signin";
import type { UserBlock } from "../../state/thread";
import { useFocusAfterEdit, useFocusHandOver } from "../focus";
import { Icon } from "../Icon";
import { AttemptSwitch } from "./AttemptSwitch";
import { CopyButton } from "./CopyButton";
import { useThread } from "./context";
import { type Next, Node } from "./Line";
import { queuedWords } from "./words";

/** A message this long is folded to its first lines until the reader asks for all of it. */
const isLong = (text: string) => text.length > 1200 || text.split("\n").length > 14;

function Editor({ block, seq, onClose }: { block: UserBlock; seq: number; onClose: () => void }) {
  const forkAndSend = useApp((s) => s.forkAndSend);
  const [text, setText] = useState(block.text);
  const [sending, setSending] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  // New words are not lost with a sign-in that ends: they come back in the message box.
  useEffect(() => typing(text === block.text ? "" : text), [text, block.text]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: the height follows the text
  useLayoutEffect(() => {
    const element = area.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${element.scrollHeight}px`;
  }, [text]);

  useLayoutEffect(() => {
    const element = area.current;
    element?.focus();
    element?.setSelectionRange(element.value.length, element.value.length);
  }, []);

  const ready = text.trim() !== "" && !sending;
  const send = async () => {
    if (!ready) return;
    setSending(true);
    setRefused(null);
    // On success the fork is the open session and this editor is gone with the old thread.
    const why = await forkAndSend(
      seq,
      text.trim(),
      block.checks.length > 0 ? block.checks : undefined,
    );
    if (why !== null) {
      setRefused(why);
      setSending(false);
    }
  };
  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    void send();
  };
  // The editor takes Escape wherever in it the focus is: see the order in `App`.
  const onEscape = (event: KeyboardEvent) => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    onClose();
  };
  const onEnter = (event: KeyboardEvent) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  return (
    <form className="edit" onSubmit={onSubmit} onKeyDown={onEscape}>
      <textarea
        ref={area}
        rows={1}
        value={text}
        aria-label="Edit message"
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onEnter}
      />
      <div className="edit-foot">
        <p>
          {refused ??
            "Sending continues in a new session, with the files as they were before this message. This session stays as it is."}
        </p>
        <button type="button" className="btn ghost" onClick={onClose}>
          Cancel
        </button>
        <button type="submit" className="btn primary" disabled={!ready}>
          {sending ? "Forking" : "Send"}
        </button>
      </div>
    </form>
  );
}

export const UserBubble = memo(function UserBubble({
  block,
  next,
  runOpen,
  future,
  here,
  attempts,
}: {
  block: UserBlock;
  next: Next | undefined;
  /** A run is open, which says when a queued message will be delivered. */
  runOpen: boolean;
  /** The view is rewound to a point before this message. */
  future: boolean;
  /** That point is the one right before it, which its node and its action rewind to. */
  here: boolean;
  /** The message has other attempts, in other sessions. */
  attempts: Attempts | null;
}) {
  const retry = useApp((s) => s.retrySend);
  const discard = useApp((s) => s.discardSend);
  const busy = useApp((s) => s.busy);
  const rewindTo = useRewind((s) => s.to);
  const { opened } = useThread();
  const [editing, setEditing] = useState(false);
  const [all, setAll] = useState(false);
  const bubble = useRef<HTMLDivElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  useFocusAfterEdit(editing, editButton);
  const rewindButton = useFocusHandOver(editButton);
  const long = isLong(block.text);
  const { editSeq } = block;
  // A message the agent has is a node on the line. One the log does not hold yet is not.
  const node = block.state === "delivered" && <Node seq={editSeq} text={block.text} here={here} />;

  if (editing && editSeq !== null) {
    return (
      <div
        ref={bubble}
        className="user"
        data-next={next}
        data-future={future || undefined}
        data-seq-start={block.seq}
        data-seq-end={block.seq}
      >
        {node}
        <Editor block={block} seq={editSeq} onClose={() => setEditing(false)} />
      </div>
    );
  }

  const edit = () => {
    opened(bubble.current);
    setEditing(true);
  };

  return (
    <div
      ref={bubble}
      className="user"
      data-state={block.state}
      data-attempts={attempts !== null || undefined}
      data-next={next}
      data-future={future || undefined}
      data-seq-start={block.seq ?? undefined}
      data-seq-end={block.seq ?? undefined}
    >
      {node}
      <div className="user-line">
        <div className={`bubble${long && !all ? " clamped" : ""}`}>
          <span className="sr-only">You: </span>
          {block.text}
        </div>
        {block.state === "delivered" && (
          <div className="acts">
            {editSeq !== null && (
              <button
                ref={editButton}
                type="button"
                className="icon-btn"
                aria-label="Edit message"
                title="Edit and send again. The new session starts with the files as they were before this message."
                onClick={edit}
              >
                <Icon name="pencil" />
              </button>
            )}
            <CopyButton text={block.text} label="Copy message" />
            {editSeq !== null && !here && (
              <button
                ref={rewindButton}
                type="button"
                className="icon-btn"
                aria-label="Rewind to here"
                title="Rewind to before this message"
                onClick={() => rewindTo(editSeq)}
              >
                <Icon name="rewind" />
              </button>
            )}
          </div>
        )}
      </div>
      {long && (
        <button type="button" className="link user-more" onClick={() => setAll(!all)}>
          {all ? "Show less" : "Show all"}
        </button>
      )}
      {block.state === "queued" && (
        <p className="user-meta">{queuedWords(block.delivery, runOpen)}</p>
      )}
      {block.state === "sending" && (
        <p className="user-meta">{busy ? "The server is busy. Trying again." : "Sending"}</p>
      )}
      {block.state === "failed" && (
        <p className="user-meta failed" role="alert">
          <span>Not sent. {block.failure}</span>
          <button type="button" className="link" onClick={() => retry(block.messageId)}>
            Try again
          </button>
          <button type="button" className="link" onClick={() => discard(block.messageId)}>
            Discard
          </button>
        </p>
      )}
      {attempts && <AttemptSwitch attempts={attempts} />}
    </div>
  );
});
