// The composer: send, stop, and while a run is active, when the message should reach the model.

import { type KeyboardEvent, type RefObject, useLayoutEffect, useState } from "react";
import type { Delivery } from "../api/types";
import { useApp } from "../state/app";
import { ChecksEditor, usableChecks } from "./ChecksEditor";
import { Icon } from "./Icon";

const DELIVERY: { value: Delivery; label: string; hint: string }[] = [
  {
    value: "after_turn",
    label: "After this turn",
    hint: "Wait until the agent finishes, then start a new run.",
  },
  {
    value: "next_step",
    label: "At the next step",
    hint: "Hand it to the model before its next call.",
  },
  {
    value: "interrupt",
    label: "Interrupt now",
    hint: "Cut the model off and hand it over at once.",
  },
];

export function Composer({
  inputRef,
  active,
  stopping,
}: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  /** A run is open (running or waiting for approval). */
  active: boolean;
  stopping: boolean;
}) {
  const send = useApp((s) => s.send);
  const stop = useApp((s) => s.stop);
  const checks = useApp((s) => s.open?.checks ?? []);
  const setChecks = useApp((s) => s.setChecks);
  const [text, setText] = useState("");
  const [delivery, setDelivery] = useState<Delivery>("after_turn");
  const [draftChecks, setDraftChecks] = useState<typeof checks | null>(null);
  const ready = text.trim() !== "";

  // Grow with the text up to a third of the window, then scroll inside.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the height depends on the text
  useLayoutEffect(() => {
    const area = inputRef.current;
    if (!area) return;
    area.style.height = "auto";
    area.style.height = `${Math.min(area.scrollHeight, Math.round(window.innerHeight / 3))}px`;
  }, [text, inputRef]);

  const submit = () => {
    if (!ready) return;
    send(text.trim(), active ? delivery : "after_turn");
    setText("");
    setDelivery("after_turn");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    } else if (event.key === "Escape") {
      event.currentTarget.blur();
    }
  };

  const toggleChecks = () => {
    if (draftChecks === null) setDraftChecks(checks);
    else {
      setChecks(usableChecks(draftChecks));
      setDraftChecks(null);
    }
  };

  return (
    <form
      className="composer"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <div className="composer-inner">
        {draftChecks !== null && (
          <div className="composer-checks">
            <p className="composer-checks-lead">
              Completion checks run in the sandbox when the agent says it is done. A failing check
              sends it back to work.
            </p>
            <ChecksEditor checks={draftChecks} onChange={setDraftChecks} />
          </div>
        )}
        <div className="composer-box">
          <textarea
            ref={inputRef}
            rows={1}
            aria-label="Message"
            placeholder={active ? "Add to the run, or redirect the agent" : "Message the agent"}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="composer-bar">
            <button
              type="button"
              className={`btn btn-quiet composer-checks-toggle${checks.length > 0 ? " has-checks" : ""}`}
              aria-expanded={draftChecks !== null}
              onClick={toggleChecks}
            >
              {draftChecks !== null
                ? "Save checks"
                : checks.length > 0
                  ? `Checks: ${checks.length}`
                  : "Checks"}
            </button>
            {active && (
              <fieldset className="segmented" aria-label="When to deliver this message">
                {DELIVERY.map((option) => (
                  <label key={option.value} title={option.hint}>
                    <input
                      type="radio"
                      name="delivery"
                      value={option.value}
                      checked={delivery === option.value}
                      onChange={() => setDelivery(option.value)}
                    />
                    <span>{option.label}</span>
                  </label>
                ))}
              </fieldset>
            )}
            <span className="composer-fill" />
            {active && (
              <button type="button" className="btn" disabled={stopping} onClick={() => void stop()}>
                <Icon name="stop" />
                {stopping ? "Stopping…" : "Stop"}
              </button>
            )}
            <button type="submit" className="btn btn-primary" disabled={!ready}>
              <Icon name="send" />
              {active ? "Queue" : "Send"}
            </button>
          </div>
        </div>
      </div>
    </form>
  );
}
