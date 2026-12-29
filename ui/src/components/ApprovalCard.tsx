// The approval card: the call that waits for the user, in plain words, with what it would run
// or change. It sits in the dock above the composer until the call is allowed or denied.

import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Toned } from "../code/Toned";
import { languageOf } from "../code/tones";
import { diffLines, diffStats, diffTones } from "../diff/lines";
import { useApp } from "../state/app";
import { useRewind } from "../state/rewind";
import type { ToolItem } from "../state/transcript";
import { hasOverlay } from "./focus";
import { KeyHint } from "./KeyHint";
import { argumentLines } from "./thread/detail";
import "./approval.css";

/** A card that has just appeared does not take a key that was already on its way. */
const ARM_MS = 400;

const SIGN = { same: " ", add: "+", del: "−" } as const;

interface Wording {
  title: string;
  why: string;
  /** What "always allow" covers: the server grants a whole tool for the session. */
  always: string;
}

function wordingOf({ name, source }: ToolItem): Wording {
  if (source) {
    const { server, tool } = source;
    return {
      title: `Allow ${tool} on ${server}?`,
      why: "Permissions are set to ask, so every change waits for you. This one is made by a service the operator connected, outside the sandbox.",
      always: `Always allow ${tool} on ${server} in this session`,
    };
  }
  switch (name) {
    case "run":
      return {
        title: "Allow this command?",
        why: "Permissions are set to ask, so every command waits for you.",
        always: "Always allow commands in this session",
      };
    case "write_file":
      return {
        title: "Allow writing this file?",
        why: "Permissions are set to ask, so every change to a file waits for you.",
        always: "Always allow writing files in this session",
      };
    case "edit_file":
      return {
        title: "Allow this edit?",
        why: "Permissions are set to ask, so every change to a file waits for you.",
        always: "Always allow edits in this session",
      };
    case "remember":
      return {
        title: "Allow saving this note?",
        why: "Permissions are set to ask, so every change to the notes waits for you.",
        always: "Always allow saving notes in this session",
      };
    case "forget":
      return {
        title: "Allow deleting this note?",
        why: "Permissions are set to ask, so every change to the notes waits for you.",
        always: "Always allow deleting notes in this session",
      };
    default:
      return {
        title: `Allow this call to ${name}?`,
        why: "Permissions are set to ask, so this call waits for you.",
        always: `Always allow ${name} in this session`,
      };
  }
}

const text = (item: ToolItem, key: string): string => {
  const value = item.args[key];
  return typeof value === "string" ? value : "";
};

function Change({ path, before, after }: { path: string; before: string; after: string }) {
  const changed = useMemo(() => {
    const lines = diffLines(before, after);
    const tones = diffTones(lines, languageOf(path));
    return lines
      .map((line, at) => ({ line, spans: tones[at] ?? [] }))
      .filter(({ line }) => line.kind !== "same");
  }, [path, before, after]);
  const { added, removed } = diffStats(changed.map(({ line }) => line));
  return (
    <>
      <p className="approval-file">
        <code>{path}</code>
        {added > 0 && <span className="plus">+{added}</span>}
        {removed > 0 && <span className="minus">−{removed}</span>}
      </p>
      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: a block that scrolls takes focus so the keyboard can scroll it */}
      <pre className="approval-change" tabIndex={0}>
        {changed.map(({ line, spans }) => (
          <span key={`${line.kind}:${line.before}:${line.after}`} data-kind={line.kind}>
            {SIGN[line.kind]} <Toned spans={spans} />
          </span>
        ))}
      </pre>
    </>
  );
}

/** Whether Enter and Escape may answer the card from where the key was pressed. */
function mayAnswerFrom(target: EventTarget | null, card: HTMLElement): boolean {
  if (card.closest("[inert]") || hasOverlay()) return false;
  if (!(target instanceof HTMLElement)) return false;
  // The composer takes the keys as soon as it holds any text.
  if (target instanceof HTMLTextAreaElement) {
    return target.value === "" && card.parentElement?.contains(target) === true;
  }
  return target.closest("button, a, input, select, [tabindex='0']") === null;
}

export function ApprovalCard({
  item,
  others,
  inputRef,
}: {
  item: ToolItem;
  /** How many more calls wait behind this one. */
  others: number;
  inputRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const approve = useApp((s) => s.approve);
  const [sent, setSent] = useState(false);
  const [armedAt] = useState(() => performance.now() + ARM_MS);
  const card = useRef<HTMLElement>(null);
  const { title, why, always } = wordingOf(item);
  const { callId } = item;

  const answer = useCallback(
    (decision: "allow" | "deny", scope: "once" | "session") => {
      // The card goes away with the answer; focus that was on it moves on to the composer.
      if (card.current?.contains(document.activeElement)) inputRef.current?.focus();
      setSent(true);
      void approve(callId, decision, scope).finally(() => setSent(false));
    },
    [approve, callId, inputRef],
  );

  useEffect(() => {
    if (sent) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Enter" && event.key !== "Escape") return;
      const plain = !(event.metaKey || event.ctrlKey || event.altKey || event.shiftKey);
      if (!plain || event.repeat || event.isComposing || performance.now() < armedAt) return;
      // While the view is rewound, Escape is the way back to now: see the order in `App`,
      // which may have heard the key first and used it.
      const rewound = event.defaultPrevented || useRewind.getState().at !== null;
      if (event.key === "Escape" && rewound) return;
      if (!card.current || !mayAnswerFrom(event.target, card.current)) return;
      event.preventDefault();
      answer(event.key === "Enter" ? "allow" : "deny", "once");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [answer, armedAt, sent]);

  return (
    <section ref={card} className="approval" aria-labelledby="approval-title">
      <header>
        <h2 id="approval-title">{title}</h2>
        {others > 0 && <span>{others} more waiting</span>}
      </header>
      <p>
        {item.delegation !== null && "A sub-agent is asking. "}
        {why}
      </p>
      {item.name === "run" ? (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: as in `Change`
        <pre tabIndex={0}>{text(item, "command")}</pre>
      ) : item.name === "write_file" ? (
        <Change path={text(item, "path")} before="" after={text(item, "content")} />
      ) : item.name === "edit_file" ? (
        <Change
          path={text(item, "path")}
          before={text(item, "old_text")}
          after={text(item, "new_text")}
        />
      ) : item.source ? (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: as in `Change`
        <pre className="approval-note" tabIndex={0}>
          {argumentLines(item.args).join("\n") || "No arguments."}
        </pre>
      ) : item.name === "remember" || item.name === "forget" ? (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: as in `Change`
        <pre className="approval-note" tabIndex={0}>
          {item.name === "remember" ? text(item, "text") : (item.noteText ?? text(item, "id"))}
        </pre>
      ) : (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: as in `Change`
        <pre tabIndex={0}>{item.approval?.summary || item.name}</pre>
      )}
      <div className="btns">
        <button
          type="button"
          className="btn text"
          disabled={sent}
          onClick={() => answer("allow", "session")}
        >
          {always}
        </button>
        <span className="spacer" />
        <button
          type="button"
          className="btn ghost"
          aria-keyshortcuts="Escape"
          disabled={sent}
          onClick={() => answer("deny", "once")}
        >
          Deny
          <KeyHint keys={["Esc"]} />
        </button>
        <button
          type="button"
          className="btn primary"
          aria-keyshortcuts="Enter"
          disabled={sent}
          onClick={() => answer("allow", "once")}
        >
          Allow
          <KeyHint keys={["Enter"]} />
        </button>
      </div>
    </section>
  );
}
