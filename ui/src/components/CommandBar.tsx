// The command bar: one field over the page that finds an action or a session. The field keeps the
// focus while the arrow keys go through the list under it, and Enter does what is marked.

import {
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { formatAgo } from "../format";
import { useApp } from "../state/app";
import {
  COMMAND_WORDS,
  type Command,
  generalCommands,
  matchingCommands,
  matchingSessions,
  type SessionMatch,
  sessionCommands,
} from "../state/commands";
import { useRewind } from "../state/rewind";
import { useGroups } from "../state/useGroups";
import { useModal } from "./Dialog";
import { stepTo } from "./files/keys";
import { Icon, type IconName } from "./Icon";
import { KeyHint } from "./KeyHint";
import { Presence, titleOf } from "./Rail";
import { KEYS } from "./ShortcutsDialog";
import "./command.css";

const ICONS: Record<Command["id"], IconName> = {
  retry: "retry",
  rewind: "rewind",
  now: "down",
  show_files: "panel",
  hide_files: "panel",
  fork: "fork",
  stop: "stop",
  rename: "pencil",
  delete: "trash",
  new: "plus",
  dark: "moon",
  light: "sun",
  shortcuts: "keyboard",
  connection: "plug",
};

/** The shortcuts of the commands that have one. `single`: one of the keys that can be off. */
const SHORTCUT: Partial<Record<Command["id"], { keys: string[]; single?: true }>> = {
  now: { keys: KEYS.now },
  stop: { keys: KEYS.stop },
  new: { keys: KEYS.new, single: true },
  shortcuts: { keys: KEYS.shortcuts, single: true },
};

interface Option {
  id: string;
  run: () => void;
  content: ReactNode;
}

export function CommandBar({
  singleKeys,
  dark,
  onCommand,
  onSession,
  onClose,
}: {
  /** The one-character shortcuts are on. */
  singleKeys: boolean;
  /** The dark theme is the one that is on. */
  dark: boolean;
  onCommand: (command: Command) => void;
  onSession: (id: string) => void;
  onClose: () => void;
}) {
  const open = useApp((s) => s.open);
  const sessions = useGroups();
  const visited = useApp((s) => s.visited);
  const more = useApp((s) => s.olderCursor !== null);
  const filesOpen = useApp((s) => s.files.open);
  const at = useRewind((s) => s.at);
  const [query, setQuery] = useState("");
  /** The option that was gone to. Until then it is the first one. */
  const [marked, setMarked] = useState<string | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();
  useModal(dialog);

  const groups = useMemo(() => {
    const command = (one: Command): Option => {
      const shortcut = SHORTCUT[one.id];
      return {
        id: one.id,
        run: () => onCommand(one),
        content: (
          <>
            <Icon name={ICONS[one.id]} size={18} />
            <span className="title">{COMMAND_WORDS[one.id]}</span>
            {shortcut && (singleKeys || !shortcut.single) && <KeyHint keys={shortcut.keys} />}
          </>
        ),
      };
    };
    const session = ({ group, session }: SessionMatch): Option => ({
      id: group.id,
      run: () => onSession(session.id),
      content: (
        <>
          <span className="presence">
            <Presence sessions={group.sessions} idle />
          </span>
          <span className="title">{titleOf(session)}</span>
          <span className="ago">{formatAgo(group.latest.updated_at, Date.now())}</span>
        </>
      ),
    });
    const own = open ? sessionCommands(open, at, filesOpen) : [];
    return [
      { label: "This session", options: matchingCommands(own, query).map(command) },
      { label: "General", options: matchingCommands(generalCommands(dark), query).map(command) },
      {
        label: "Sessions",
        // An open session has enough of its own to offer before anything is typed.
        options: matchingSessions(sessions, visited, query, open === null).map(session),
      },
    ].filter((group) => group.options.length > 0);
  }, [open, sessions, visited, filesOpen, at, query, dark, singleKeys, onCommand, onSession]);

  const options = groups.flatMap((group) => group.options);
  const active = options.find((option) => option.id === marked) ?? options[0];
  const optionId = (option: Option) => `${id}-${option.id}`;

  // biome-ignore lint/correctness/useExhaustiveDependencies: `active` is what the effect follows
  useEffect(() => {
    list.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [active?.id]);

  const run = (option: Option | undefined) => {
    if (!option) return;
    // The focus goes back to where it was first, so that what runs can take it from there.
    dialog.current?.close();
    option.run();
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      event.stopPropagation();
      run(active);
      return;
    }
    // Home and End belong to the text.
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const to = stepTo(event.key, active ? options.indexOf(active) : 0, options.length);
    if (to !== null) setMarked(options[to]?.id ?? null);
  };

  /** Closed, it fades out before it goes. */
  const leave = () => {
    const fading = dialog.current?.getAnimations({ subtree: true }) ?? [];
    void Promise.allSettled(fading.map((animation) => animation.finished)).then(onClose);
  };

  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: the click closes on the backdrop only; Escape is the dialog's own key
    <dialog
      ref={dialog}
      className="command"
      aria-label="Command bar"
      onClose={leave}
      onClick={(event) => {
        if (event.target === dialog.current) dialog.current.close();
      }}
    >
      <input
        data-autofocus
        type="text"
        role="combobox"
        aria-label="Command or session"
        aria-expanded={options.length > 0}
        aria-autocomplete="list"
        aria-controls={`${id}-list`}
        aria-activedescendant={active && optionId(active)}
        autoComplete="off"
        spellCheck={false}
        placeholder="Type a command, or search your sessions"
        value={query}
        onChange={(event) => {
          setQuery(event.target.value);
          setMarked(null);
        }}
        onKeyDown={onKeyDown}
      />
      <div
        ref={list}
        id={`${id}-list`}
        className="command-list"
        role="listbox"
        aria-label="Commands and sessions"
      >
        {groups.map((group) => (
          // biome-ignore lint/a11y/useSemanticElements: a group of options, not of fields
          <div key={group.label} role="group" aria-label={group.label}>
            <p className="group" aria-hidden="true">
              {group.label}
            </p>
            {group.options.map((option) => (
              // biome-ignore lint/a11y/useKeyWithClickEvents: the field has the keys: see `onKeyDown`
              // biome-ignore lint/a11y/useFocusableInteractive: the focus stays in the field, which names the marked option
              <div
                key={option.id}
                id={optionId(option)}
                className="option"
                role="option"
                aria-selected={option === active}
                onPointerMove={() => setMarked(option.id)}
                onClick={() => run(option)}
              >
                {option.content}
              </div>
            ))}
          </div>
        ))}
      </div>
      {options.length === 0 && (
        <p className="command-note" role="status">
          Nothing is called “{query.trim()}”.
          {more && " Older sessions can be loaded at the end of the list in the sidebar."}
        </p>
      )}
      <p className="command-foot" aria-hidden="true">
        <span>Enter to run</span>
        <span>Arrows to move</span>
        <span>Esc to close</span>
      </p>
    </dialog>
  );
}
