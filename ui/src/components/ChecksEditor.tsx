import type { Check } from "../api/types";
import { Icon } from "./Icon";

/** Completion checks: shell commands the harness runs before it accepts a final answer. */
export function ChecksEditor({
  checks,
  onChange,
}: {
  checks: Check[];
  onChange: (checks: Check[]) => void;
}) {
  const patch = (at: number, change: Partial<Check>) =>
    onChange(checks.map((check, index) => (index === at ? { ...check, ...change } : check)));

  return (
    <div className="checks">
      {checks.length > 0 && (
        <ul className="checks-list">
          {checks.map((check, at) => (
            <li key={at} className="checks-row">
              <input
                className="input checks-name"
                aria-label={`Check ${at + 1} name`}
                placeholder="Name"
                value={check.name}
                onChange={(e) => patch(at, { name: e.target.value })}
              />
              <input
                className="input input-mono checks-command"
                aria-label={`Check ${at + 1} command`}
                placeholder="Command, e.g. python -m pytest -q"
                value={check.command}
                spellCheck={false}
                onChange={(e) => patch(at, { command: e.target.value })}
              />
              <button
                type="button"
                className="icon-btn"
                aria-label={`Remove check ${at + 1}`}
                title="Remove"
                onClick={() => onChange(checks.filter((_, index) => index !== at))}
              >
                <Icon name="close" size={14} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <button
        type="button"
        className="btn btn-quiet"
        onClick={() => onChange([...checks, { name: "", command: "" }])}
      >
        <Icon name="plus" size={14} />
        Add a check
      </button>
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
