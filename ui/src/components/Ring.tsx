import "./ring.css";

export type RingState = "idle" | "live" | "waiting" | "ok" | "bad";

/**
 * The presence mark, a small ring like the one in the logo. It says how something is doing:
 * a session, a run, the connection. Pass `label` unless text beside the ring says the same.
 * `large` is its size on a line of the thread, where its shape says what the run is doing.
 */
export function Ring({
  state,
  label,
  large,
}: {
  state: RingState;
  label?: string;
  large?: boolean;
}) {
  const size = large ? "large" : undefined;
  return label === undefined ? (
    <span className="ring" data-state={state} data-size={size} aria-hidden="true" />
  ) : (
    <span
      className="ring"
      data-state={state}
      data-size={size}
      role="img"
      aria-label={label}
      title={label}
    />
  );
}
