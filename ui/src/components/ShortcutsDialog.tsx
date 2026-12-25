import { Dialog } from "./Dialog";

const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";
const ALT = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌥" : "Alt";

export const SHORTCUTS: { keys: string[]; does: string }[] = [
  { keys: [ALT, "N"], does: "New session" },
  { keys: ["/"], does: "Focus the message box" },
  { keys: ["Enter"], does: "Send the message" },
  { keys: ["Shift", "Enter"], does: "New line in the message" },
  { keys: [MOD, "."], does: "Stop the run" },
  { keys: [ALT, "H"], does: "Open or close the timeline" },
  { keys: ["←", "→"], does: "Move the timeline one event (when it has focus)" },
  { keys: ["?"], does: "Show this list" },
];

export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose}>
      <dl className="dialog-body shortcuts">
        {SHORTCUTS.map((shortcut) => (
          <div key={shortcut.does}>
            <dt>{shortcut.does}</dt>
            <dd>
              {shortcut.keys.map((key) => (
                <kbd key={key}>{key}</kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
    </Dialog>
  );
}
