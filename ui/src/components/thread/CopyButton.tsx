import { useEffect, useRef, useState } from "react";
import { Icon } from "../Icon";

type State = "idle" | "copied" | "failed";

/** Copies `text` and says for a moment how that went, in its icon and in its name. */
export function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = useState<State>("idle");
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const show = (next: State) => {
    setState(next);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 1500);
  };
  const copy = () => {
    // The clipboard API is missing on a page served over plain http from another host.
    if (navigator.clipboard === undefined) {
      show("failed");
      return;
    }
    navigator.clipboard.writeText(text).then(
      () => show("copied"),
      () => show("failed"),
    );
  };

  const said = state === "idle" ? label : state === "copied" ? "Copied" : "Could not copy";
  const icon = state === "idle" ? "copy" : state === "copied" ? "check" : "alert";
  return (
    <button type="button" className="icon-btn" aria-label={said} title={said} onClick={copy}>
      <Icon name={icon} />
    </button>
  );
}
