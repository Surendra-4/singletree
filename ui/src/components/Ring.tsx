import "./ring.css";

export type RingState = "idle" | "live" | "waiting" | "ok" | "bad";

/**
 * The presence mark, a small ring like the one in the logo. It says how something is doing:
 * a session, a run, the connection. Pass `label` unless text beside the ring says the same.
 */
export function Ring({ state, label }: { state: RingState; label?: string }) {
  return label === undefined ? (
    <span className="ring" data-state={state} aria-hidden="true" />
  ) : (
    <span className="ring" data-state={state} role="img" aria-label={label} title={label} />
  );
}
