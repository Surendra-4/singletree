import { Dialog } from "./Dialog";

const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";

const SHORTCUTS: { keys: string[]; does: string; single?: true }[] = [
  { keys: ["N"], does: "New session", single: true },
  { keys: ["/"], does: "Search the sessions", single: true },
  { keys: ["?"], does: "Show this list", single: true },
  { keys: ["["], does: "Rewind the view one step", single: true },
  { keys: ["]"], does: "Go one step forward in a rewound view", single: true },
  { keys: ["↑", "↓"], does: "Go from step to step on the line beside the conversation" },
  { keys: ["Shift", "Esc"], does: "Go to the message box" },
  { keys: ["Enter"], does: "Send the message" },
  { keys: ["Shift", "Enter"], does: "New line in the message" },
  { keys: [MOD, "."], does: "Stop the run" },
  { keys: ["Esc"], does: "Close what is open: a menu, the files panel, the sidebar" },
  { keys: ["Esc"], does: "Go back to now from a rewound view" },
  { keys: ["Enter"], does: "Allow the call that waits for you, unless you are typing" },
  { keys: ["Esc"], does: "Deny the call that waits for you, unless you are typing" },
];

export function ShortcutsDialog({
  singleKeys,
  onClose,
}: {
  /** The one-character shortcuts are on. They are left out of the list when they are off. */
  singleKeys: boolean;
  onClose: () => void;
}) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose}>
      <dl className="dialog-body shortcuts">
        {SHORTCUTS.filter((shortcut) => singleKeys || !shortcut.single).map((shortcut) => (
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
