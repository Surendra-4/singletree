import type { Theme } from "../state/settings";
import { Icon } from "./Icon";
import { Popup } from "./Popup";

const THEMES: { value: Theme; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

/** The settings kept in this browser: the theme and the one-character shortcuts. */
export function Settings({
  theme,
  onTheme,
  singleKeys,
  onSingleKeys,
  onShortcuts,
}: {
  theme: Theme;
  onTheme: (theme: Theme) => void;
  singleKeys: boolean;
  onSingleKeys: (on: boolean) => void;
  onShortcuts: () => void;
}) {
  return (
    <Popup
      kind="dialog"
      label="Settings"
      place="above-end"
      trigger={(props) => (
        <button type="button" className="icon-btn" aria-label="Settings" {...props}>
          <Icon name="sliders" size={18} />
        </button>
      )}
    >
      {(close) => (
        <>
          <fieldset>
            <legend className="panel-title">Theme</legend>
            <div className="segmented">
              {THEMES.map((option) => (
                <label key={option.value}>
                  <input
                    type="radio"
                    name="theme"
                    value={option.value}
                    checked={theme === option.value}
                    onChange={() => onTheme(option.value)}
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <label className="switch-row">
            <span className="text">
              Single-key shortcuts
              <span className="explain">N, / and ? work without a modifier key.</span>
            </span>
            <input
              type="checkbox"
              role="switch"
              className="switch"
              checked={singleKeys}
              aria-checked={singleKeys}
              onChange={(event) => onSingleKeys(event.target.checked)}
            />
          </label>
          <hr className="panel-rule" />
          <button
            type="button"
            className="menu-item"
            onClick={() => {
              close();
              onShortcuts();
            }}
          >
            <Icon name="keyboard" />
            Keyboard shortcuts
          </button>
        </>
      )}
    </Popup>
  );
}
