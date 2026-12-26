// A button and the panel it opens beside itself: a menu of choices or a small dialog of
// settings. It closes on Escape, on a click outside and when focus leaves it, and fades out.

import {
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import "./popup.css";

const ITEMS = '[role^="menuitem"]:not(:disabled)';
const FIELDS = "input, select, textarea, button";

export interface TriggerProps {
  ref: RefObject<HTMLButtonElement | null>;
  "aria-haspopup": "menu" | "dialog";
  "aria-expanded": boolean;
  "aria-controls": string | undefined;
  onClick: () => void;
}

export function Popup({
  kind,
  label,
  place,
  trigger,
  onToggle,
  scrim,
  children,
}: {
  kind: "menu" | "dialog";
  /** The panel's accessible name. */
  label: string;
  /** Which side of the anchor the panel opens on, and which edge it lines up with. */
  place: "above-start" | "above-end" | "below-start" | "below-end";
  trigger: (props: TriggerProps) => ReactNode;
  onToggle?: (open: boolean) => void;
  /**
   * Something lies between the panel and the page, for a panel that is a sheet over it on a phone.
   * A press on it closes the panel and reaches nothing under it.
   */
  scrim?: boolean;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [fading, setFading] = useState(false);
  const root = useRef<HTMLSpanElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  /** What the panel shows. As it fades out it goes on showing what it did. */
  const content = useRef<ReactNode>(null);
  const id = useId();

  const set = useCallback(
    (next: boolean) => {
      setOpen(next);
      setFading(!next && !matchMedia("(prefers-reduced-motion: reduce)").matches);
      onToggle?.(next);
    },
    [onToggle],
  );
  const close = () => {
    set(false);
    button.current?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const first = (selector: string) => panel.current?.querySelector<HTMLElement>(selector);
    const start =
      kind === "menu"
        ? (first(`${ITEMS}[aria-checked="true"]`) ?? first(ITEMS))
        : (first("[data-autofocus]") ?? first(FIELDS));
    (start ?? panel.current)?.focus();
  }, [open, kind]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) set(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open, set]);

  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return;
    if (event.key === "Escape") {
      // The panel takes the key: nothing behind it reacts to the same press.
      event.stopPropagation();
      close();
      return;
    }
    if (kind === "dialog") {
      // A field of the panel does not submit the form the panel may be part of.
      if (event.key === "Enter" && event.target instanceof HTMLInputElement) event.preventDefault();
      return;
    }
    const items = [...(panel.current?.querySelectorAll<HTMLElement>(ITEMS) ?? [])];
    const focused = document.activeElement;
    const at = focused instanceof HTMLElement ? items.indexOf(focused) : -1;
    const to =
      event.key === "ArrowDown"
        ? (at + 1) % items.length
        : event.key === "ArrowUp"
          ? (at - 1 + items.length) % items.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? items.length - 1
              : -1;
    if (to < 0) return;
    event.preventDefault();
    items[to]?.focus();
  };

  const onBlur = (event: FocusEvent) => {
    const left =
      event.relatedTarget instanceof Node && !root.current?.contains(event.relatedTarget);
    if (open && left) set(false);
  };

  if (open) content.current = children(close);

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: it hears the keys and the focus of the controls inside it and is not one itself
    <span ref={root} className="popup" onKeyDown={onKeyDown} onBlur={onBlur}>
      {trigger({
        ref: button,
        "aria-haspopup": kind,
        "aria-expanded": open,
        "aria-controls": open ? id : undefined,
        onClick: () => set(!open),
      })}
      {scrim && (open || fading) && (
        // For the pointer. The keyboard has Escape.
        <button
          type="button"
          className="scrim"
          aria-label="Close"
          tabIndex={-1}
          inert={!open}
          onClick={close}
        />
      )}
      {(open || fading) && (
        // biome-ignore lint/a11y/useAriaPropsSupportedByRole: the role is menu or dialog, and both take a name
        <div
          ref={panel}
          id={id}
          className={`popup-panel ${place}`}
          role={kind}
          aria-label={label}
          tabIndex={-1}
          inert={!open}
          onAnimationEnd={(event) => {
            if (event.target === event.currentTarget) setFading(false);
          }}
        >
          {content.current}
        </div>
      )}
    </span>
  );
}
