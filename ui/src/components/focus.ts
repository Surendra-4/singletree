import { type RefObject, useCallback, useEffect, useRef } from "react";

/** A dialog or a popup is open. It has the keys: nothing behind it hears them. */
export const hasOverlay = (): boolean =>
  document.querySelector("dialog[open], .popup-panel:not([inert])") !== null;

/**
 * When a field that is edited in place goes away it takes the focus with it. This gives the
 * focus to `target`, the control the field stood in for, unless the user has put it somewhere
 * else.
 */
export function useFocusAfterEdit(editing: boolean, target: RefObject<HTMLElement | null>): void {
  const wasEditing = useRef(false);
  useEffect(() => {
    if (wasEditing.current && !editing && document.activeElement === document.body) {
      target.current?.focus();
    }
    wasEditing.current = editing;
  }, [editing, target]);
}

/**
 * A ref for a control that its own press takes away. When it goes with the focus on it, `target`,
 * a control beside it that stays, gets the focus.
 */
export function useFocusHandOver(target: RefObject<HTMLElement | null>) {
  return useCallback(
    (control: HTMLElement | null) => () => {
      if (control === document.activeElement) target.current?.focus();
    },
    [target],
  );
}
