// The composer: the message box with its row of controls. It is the same box for the first
// message of a new session and for every later one; what differs comes in through its props.

import {
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useState,
} from "react";
import type { Check, Delivery } from "../api/types";
import { dropKept, keptText, typing } from "../state/signin";
import { ChecksEditor, usableChecks } from "./ChecksEditor";
import { Icon } from "./Icon";
import { Popup } from "./Popup";
import "./composer.css";

const DELIVERY: { value: Delivery; label: string; explain: string }[] = [
  {
    value: "after_turn",
    label: "After this turn",
    explain: "Wait until the agent finishes, then start a new run.",
  },
  {
    value: "next_step",
    label: "At the next step",
    explain: "Hand it to the model before its next call.",
  },
  {
    value: "interrupt",
    label: "Interrupt now",
    explain: "Cut the model off and hand it over at once.",
  },
];

const EMPTY_CHECK: Check = { name: "", command: "" };

/** Show the count once the text has used this share of the server's limit. */
const NEAR_LIMIT = 0.9;

export function Composer({
  inputRef,
  kind,
  takesFocus = true,
  maxChars,
  blocked,
  checks,
  onChecks,
  run,
  onSend,
  children,
}: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  /**
   * `task` opens a new session, in the middle of the screen. `message` sits in the dock.
   * `fork` is the dock's box while the view is rewound: what it sends goes on from that point in
   * a new session, so it is not timed into the run that may be open here.
   */
  kind: "task" | "message" | "fork";
  /** It is ready to be typed into as soon as it is there, unless the focus belongs elsewhere. */
  takesFocus?: boolean;
  /** The server's limit on a message. Null while it is not known. */
  maxChars: number | null;
  /** Nothing can be sent right now, whatever the text. */
  blocked: boolean;
  checks: Check[];
  onChecks: (checks: Check[]) => void;
  /**
   * The run that is open, if one is: it can be stopped, and a message can be timed into it.
   * `working` is false while it waits for an approval.
   */
  run: { working: boolean; stopping: boolean; onStop: () => void } | null;
  /** Sends the text. If it returns a promise, the text stays until that resolves. */
  onSend: (text: string, delivery: Delivery) => Promise<void> | void;
  /** The controls between the completion checks and the send button. */
  children: ReactNode;
}) {
  // It starts with what was typed here when a sign-in ended, if anything was.
  const [text, setText] = useState(keptText);
  const [delivery, setDelivery] = useState<Delivery>("after_turn");
  const [draftChecks, setDraftChecks] = useState<Check[] | null>(null);
  const [sending, setSending] = useState(false);

  const place = kind === "task" ? "below" : "above";
  const message = text.trim();
  const over = maxChars !== null && message.length > maxChars;
  const ready = message !== "" && !over && !blocked && !sending;
  const chosen = DELIVERY.find((option) => option.value === delivery) ?? DELIVERY[0];

  // Only where there is a keyboard. A touch screen would answer the focus by covering half of
  // itself with its own.
  // biome-ignore lint/correctness/useExhaustiveDependencies: once, as it comes
  useEffect(() => {
    if (takesFocus && matchMedia("(hover: hover)").matches) inputRef.current?.focus();
  }, []);

  useEffect(() => dropKept(), []);
  useEffect(() => typing(text), [text]);

  // Grow with the text up to a third of the window, then scroll inside.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the height depends on the text, and on the rows the kind starts with
  useLayoutEffect(() => {
    const area = inputRef.current;
    if (!area) return;
    area.style.height = "auto";
    area.style.height = `${Math.min(area.scrollHeight, Math.round(window.innerHeight / 3))}px`;
  }, [text, kind, inputRef]);

  const forks = kind === "fork";
  const timed = run !== null && !forks;
  const submit = () => {
    if (!ready) return;
    const sent = onSend(message, timed ? delivery : "after_turn");
    setDelivery("after_turn");
    if (!sent) {
      setText("");
      return;
    }
    setSending(true);
    sent
      .then(
        () => setText(""),
        () => undefined,
      )
      .finally(() => setSending(false));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Safari reports the Enter that ends an input-method composition with keyCode 229 and
    // `isComposing` already false.
    const composing = event.nativeEvent.isComposing || event.keyCode === 229;
    if (event.key === "Enter" && !event.shiftKey && !composing) {
      event.preventDefault();
      // A key that sends a message is used up: nothing else may read it as an answer.
      if (ready) event.stopPropagation();
      submit();
    } else if (event.key === "Escape") {
      event.currentTarget.blur();
    }
  };

  const toggleChecks = (open: boolean) => {
    if (open) setDraftChecks(checks.length > 0 ? checks : [EMPTY_CHECK]);
    else if (draftChecks !== null) {
      onChecks(usableChecks(draftChecks));
      setDraftChecks(null);
    }
  };

  return (
    <form
      className="composer"
      data-kind={kind}
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <textarea
        ref={inputRef}
        rows={kind === "message" ? 1 : 2}
        aria-label="Message"
        placeholder={
          kind === "task"
            ? "Describe the task"
            : forks
              ? "Continue from here in a new session. This one stays as it is."
              : run?.working
                ? "Tell the agent something while it works"
                : "Message the agent"
        }
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
      />
      <div className="composer-row">
        <Popup
          kind="dialog"
          label="Completion checks"
          place={`${place}-start`}
          onToggle={toggleChecks}
          trigger={(props) =>
            checks.length === 0 ? (
              <button
                type="button"
                className="icon-btn"
                aria-label="Add a completion check"
                title="Add a completion check"
                {...props}
              >
                <Icon name="plus" size={18} />
              </button>
            ) : (
              <button type="button" className="chip" title="Completion checks" {...props}>
                <Icon name="plus" size={18} />
                {checks.length === 1 ? "1 check" : `${checks.length} checks`}
              </button>
            )
          }
        >
          {(close) => (
            <div className="checks-panel">
              <p className="panel-text">
                Completion checks run in the sandbox when the agent says it is done. A check that
                fails sends it back to work.
              </p>
              <ChecksEditor checks={draftChecks ?? []} onChange={setDraftChecks} />
              <button type="button" className="btn primary" onClick={close}>
                Done
              </button>
            </div>
          )}
        </Popup>
        <div className="composer-set">{children}</div>
        <span className="spacer" />
        {maxChars !== null && message.length > maxChars * NEAR_LIMIT && (
          <span className="composer-count" role="status" data-over={over}>
            {message.length.toLocaleString()} / {maxChars.toLocaleString()}
          </span>
        )}
        {timed && message !== "" && (
          <Popup
            kind="menu"
            label="When to deliver this message"
            place="above-end"
            trigger={(props) => (
              <button
                type="button"
                className="chip"
                title="When to deliver this message"
                {...props}
              >
                {chosen?.label}
                <Icon name="chevronDown" size={14} />
              </button>
            )}
          >
            {(close) =>
              DELIVERY.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  role="menuitemradio"
                  aria-checked={delivery === option.value}
                  className="menu-item"
                  onClick={() => {
                    setDelivery(option.value);
                    close();
                    inputRef.current?.focus();
                  }}
                >
                  <Icon name="check" />
                  <span className="text">
                    {option.label}
                    <span className="explain">{option.explain}</span>
                  </span>
                </button>
              ))
            }
          </Popup>
        )}
        {(!timed || message !== "") &&
          (forks ? (
            <button
              type="submit"
              className="send"
              aria-label="Continue from here in a new session"
              title="Continue from here in a new session"
              disabled={!ready}
            >
              <Icon name="fork" size={18} />
            </button>
          ) : (
            <button type="submit" className="send" aria-label="Send" disabled={!ready}>
              <Icon name="send" size={18} />
            </button>
          ))}
        {run && (
          <button
            type="button"
            className="send stop"
            aria-label={run.stopping ? "Stopping" : "Stop"}
            title={run.stopping ? "Stopping" : "Stop the run"}
            disabled={run.stopping}
            onClick={run.onStop}
          >
            <Icon name="stop" size={18} />
          </button>
        )}
      </div>
    </form>
  );
}
