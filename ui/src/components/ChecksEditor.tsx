import type { Check } from "../api/types";
import { useApp } from "../state/app";
import { Icon } from "./Icon";

/** Why no check can be added to `count` others. Null when one can, as when the server has no limit. */
export function checksLimit(count: number, max: number | undefined): string | null {
  if (max === undefined || count < max) return null;
  return `A message can bring at most ${max} completion ${max === 1 ? "check" : "checks"}.`;
}

/** The rows can fill the panel, and the line about the limit comes in under the last of them. */
const bringIntoView = (line: HTMLElement | null) => line?.scrollIntoView({ block: "nearest" });

/** Completion checks: shell commands the harness runs before it accepts a final answer. */
export function ChecksEditor({
  checks,
  onChange,
}: {
  checks: Check[];
  onChange: (checks: Check[]) => void;
}) {
  const max = useApp((s) => s.meta?.limits.max_checks_per_message);
  const limit = checksLimit(checks.length, max);
  const patch = (at: number, change: Partial<Check>) =>
    onChange(checks.map((check, index) => (index === at ? { ...check, ...change } : check)));

  return (
    <div className="checks">
      <ul>
        {checks.map((check, at) => (
          <li key={at}>
            <input
              className="input"
              aria-label={`Check ${at + 1} name`}
              placeholder="Name"
              value={check.name}
              onChange={(event) => patch(at, { name: event.target.value })}
            />
            <input
              className="input mono"
              aria-label={`Check ${at + 1} command`}
              placeholder="python -m pytest -q"
              value={check.command}
              spellCheck={false}
              onChange={(event) => patch(at, { command: event.target.value })}
            />
            <button
              type="button"
              className="icon-btn"
              aria-label={`Remove check ${at + 1}`}
              onClick={() => onChange(checks.filter((_, index) => index !== at))}
            >
              <Icon name="close" />
            </button>
          </li>
        ))}
      </ul>
      {/* Not `disabled`: the button has the focus when it adds the last check there is room for,
          and would lose it, and with it the keys of the panel it is in. */}
      <button
        type="button"
        className="btn text"
        aria-disabled={limit !== null}
        onClick={() => {
          if (limit === null) onChange([...checks, { name: "", command: "" }]);
        }}
      >
        <Icon name="plus" />
        Add a check
      </button>
      {limit !== null && (
        <p ref={bringIntoView} className="field-hint" role="status">
          {limit}
        </p>
      )}
    </div>
  );
}

/** Checks ready to send: rows left half-filled are dropped, unnamed ones take their command as name. */
export function usableChecks(checks: Check[]): Check[] {
  return checks
    .filter((check) => check.command.trim() !== "")
    .map((check) => ({
      name: check.name.trim() || check.command.trim(),
      command: check.command.trim(),
    }));
}
