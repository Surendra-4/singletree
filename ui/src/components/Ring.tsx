import "./ring.css";

export type RingState = "idle" | "live" | "waiting" | "ok" | "bad";

/**
 * The presence mark, a small ring like the one in the logo. It says how something is doing:
 * a session, a run, the connection. Pass `label` unless text beside the ring says the same.
 */
export function Ring({ state, size, label }: { state: RingState; size: 8 | 14; label?: string }) {
  const className = `ring ring-${size}`;
  return label === undefined ? (
    <span className={className} data-state={state} aria-hidden="true" />
  ) : (
    <span className={className} data-state={state} role="img" aria-label={label} title={label} />
  );
}
