// The switcher under a message that has more than one attempt: a mark for how each of them ended,
// which one this is, and a step to the one before it and the one after it. Each attempt is a
// session of its own. Stepping to one opens it with the message, and the control that was pressed,
// where they were.

import { useLayoutEffect, useRef } from "react";
import { useApp } from "../../state/app";
import { type Attempts, outcomeOf, ownOutcome } from "../../state/family";
import { Icon } from "../Icon";
import { outcomeWords, Pip } from "../Pip";

const STEPS = [
  { by: "previous", way: -1, label: "Previous attempt", icon: "chevronLeft" },
  { by: "next", way: 1, label: "Next attempt", icon: "chevron" },
] as const;

export function AttemptSwitch({ attempts }: { attempts: Attempts }) {
  const { seq, sessions, current } = attempts;
  const openId = useApp((s) => s.open?.id);
  const own = useApp((s) => (s.open ? ownOutcome(s.open.transcript) : "none"));
  const landing = useApp((s) => s.open?.landing);
  const stepTo = useApp((s) => s.stepTo);
  const buttons = useRef<Partial<Record<"previous" | "next", HTMLButtonElement | null>>>({});

  const standing = sessions.map((session) => (session.id === openId ? own : outcomeOf(session)));
  const place = `Attempt ${current + 1} of ${sessions.length}`;

  // The reader has just come here from another attempt, which happens once.
  // biome-ignore lint/correctness/useExhaustiveDependencies: what it says is how things stand then
  useLayoutEffect(() => {
    if (landing?.seq !== seq) return;
    buttons.current[landing.by]?.focus({ preventScroll: true });
    useApp.setState(({ open }) => ({
      open: open && { ...open, landing: null },
      announcement: `${place}, ${outcomeWords(standing[current] ?? "none")}.`,
    }));
  }, [landing, seq]);

  const step = ({ by, way, label, icon }: (typeof STEPS)[number]) => {
    const to = sessions[current + way];
    const outcome = standing[current + way];
    return (
      <button
        key={by}
        ref={(element) => {
          buttons.current[by] = element;
        }}
        type="button"
        className="icon-btn"
        aria-label={label}
        title={
          outcome === undefined
            ? undefined
            : `Attempt ${current + way + 1}: ${outcomeWords(outcome)}`
        }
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
    <div className="attempts" role="group" aria-label="Attempts at this message">
      {step(STEPS[0])}
      <span className="pips">
        {sessions.map((session, at) => (
          <Pip
            key={session.id}
            outcome={standing[at] ?? "none"}
            label={`Attempt ${at + 1}: ${outcomeWords(standing[at] ?? "none")}`}
            current={at === current}
          />
        ))}
      </span>
      {place}
      {step(STEPS[1])}
    </div>
  );
}
