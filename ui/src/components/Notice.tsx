import type { ReactNode } from "react";
import { Icon } from "./Icon";

/** Something that went wrong, said above the composer, with what can be done about it. */
export function Notice({
  children,
  actions,
  onDismiss,
}: {
  children: ReactNode;
  actions?: ReactNode;
  onDismiss?: () => void;
}) {
  return (
    <div className="notice" role="alert">
      <Icon name="alert" />
      <p>{children}</p>
      {actions && <div className="notice-actions">{actions}</div>}
      {onDismiss && (
        <button type="button" className="icon-btn" aria-label="Dismiss" onClick={onDismiss}>
          <Icon name="close" />
        </button>
      )}
    </div>
  );
}
