// The switcher under a message that has more than one attempt: a mark for how each of them answered
// it, which one this is, and a step to the one before it and the one after it. Each attempt is a
// session of its own. Stepping to one opens it with the message, and the control that was pressed,
// where they were.

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useApp } from "../../state/app";
import { type Attempts, shownOutcome } from "../../state/family";
import { Icon } from "../Icon";
import { outcomeWords, Pip } from "../Pip";

const STEPS = {
  previous: { way: -1, label: "Previous attempt", icon: "chevronLeft" },
  next: { way: 1, label: "Next attempt", icon: "chevron" },
} as const;

/** More attempts than this are told by the words alone. */
const MOST_PIPS = 8;

/** How long an attempt may take to come before the switcher says that it is on its way. */
const LATE_MS = 400;

export function AttemptSwitch({ attempts: { seq, attempts, current } }: { attempts: Attempts }) {
  const own = useApp((s) =>
    s.open
      ? shownOutcome(s.open.transcript, seq, attempts[current]?.session.id === s.open.id)
      : null,
  );
  const landing = useApp((s) => s.open?.landing);
  const arriving = useApp((s) => s.arriving);
  const stepTo = useApp((s) => s.stepTo);
  const buttons = useRef<Partial<Record<keyof typeof STEPS, HTMLButtonElement | null>>>({});

  /** What is on screen under the message is the open session's own, so its log has the word. */
  const words = attempts.map(({ outcome }, at) => (at === current && own ? own : outcome));
  const placeOf = (at: number) => `${at + 1} of ${attempts.length}`;
  const place = `Attempt ${placeOf(current)}`;

  const coming = attempts.findIndex(({ session }) => session.id === arriving);
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (coming === -1) return;
    const timer = setTimeout(() => setLate(true), LATE_MS);
    return () => {
      clearTimeout(timer);
      setLate(false);
    };
  }, [coming]);

  // The reader has just come here from another attempt, which happens once.
  // biome-ignore lint/correctness/useExhaustiveDependencies: what it says is how things stand then
  useLayoutEffect(() => {
    if (landing?.seq !== seq) return;
    buttons.current[landing.by]?.focus({ preventScroll: true });
    useApp.setState(({ open }) => ({
      open: open && { ...open, landing: null },
      announcement: `${place}, ${outcomeWords(words[current] ?? "none")}.`,
    }));
  }, [landing, seq]);

  const step = (by: keyof typeof STEPS) => {
    const { way, label, icon } = STEPS[by];
    const to = attempts[current + way]?.session;
    const outcome = words[current + way];
    return (
      <button
        ref={(element) => {
          buttons.current[by] = element;
        }}
        type="button"
        className="icon-btn"
        aria-label={label}
        title={outcome && `Attempt ${current + way + 1}: ${outcomeWords(outcome)}`}
        // It keeps the focus at the last attempt, so that the way back is one key away.
        aria-disabled={to === undefined}
        onClick={(event) => {
          const message = event.currentTarget.closest(".user");
          const pane = message?.closest(".scroll");
          if (!to || !message || !pane) return;
          const bottom = message.getBoundingClientRect().bottom - pane.getBoundingClientRect().top;
          stepTo(to.id, { seq, bottom, by });
        }}
      >
        <Icon name={icon} size={14} />
      </button>
    );
  };

  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is for a form
    <div
      className="attempts"
      role="group"
      aria-label="Attempts at this message"
      aria-busy={coming !== -1}
    >
      {step("previous")}
      {attempts.length <= MOST_PIPS && (
        <span className="pips">
          {attempts.map(({ session }, at) => (
            <Pip
              key={session.id}
              outcome={words[at] ?? "none"}
              label={`Attempt ${at + 1}: ${outcomeWords(words[at] ?? "none")}`}
              current={at === current}
            />
          ))}
        </span>
      )}
      {/* Both words are there and one shows, so that the steps stay where they are. */}
      <span className="place">
        <span aria-hidden={late}>{place}</span>
        <span aria-hidden={!late}>Opening {placeOf(coming === -1 ? current : coming)}</span>
      </span>
      {step("next")}
    </div>
  );
}
