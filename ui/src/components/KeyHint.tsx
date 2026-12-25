/**
 * A key drawn beside a control as a hint for the eye. The control names the shortcut itself,
 * with `aria-keyshortcuts`, so the hint stays out of its accessible name.
 */
export function KeyHint({ children }: { children: string }) {
  return (
    <span className="key-hint" aria-hidden="true">
      <kbd>{children}</kbd>
    </span>
  );
}
