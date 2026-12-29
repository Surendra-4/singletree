import { useCallback, useEffect, useRef, useState } from "react";
import type { SessionRecord } from "./api/types";
import { CommandBar } from "./components/CommandBar";
import { ConnectionDialog } from "./components/ConnectionDialog";
import { DeleteDialog } from "./components/DeleteDialog";
import { FilesPanel } from "./components/files/FilesPanel";
import { hasOverlay } from "./components/focus";
import { MemoryPage } from "./components/MemoryPage";
import { NewSession } from "./components/NewSession";
import { NotFound } from "./components/NotFound";
import { Rail, titleOf } from "./components/Rail";
import { Session } from "./components/Session";
import { Settings } from "./components/Settings";
import { ShortcutsDialog } from "./components/ShortcutsDialog";
import { SignInScreen } from "./components/SignInScreen";
import { TopBar } from "./components/TopBar";
import { showTab } from "./favicon";
import { TIGHT } from "./layout";
import { useApp } from "./state/app";
import type { Command } from "./state/commands";
import { useRewind } from "./state/rewind";
import {
  loadRailOpen,
  loadSingleKeys,
  loadTheme,
  saveRailOpen,
  saveSingleKeys,
  saveTheme,
  type Theme,
} from "./state/settings";
import { statusOf } from "./state/transcript";
import { useMedia } from "./useMedia";

type DialogState =
  // `key` tells the command bar from the one before, which may still be fading out.
  | { kind: "commands"; key: number; search: boolean }
  | { kind: "connection" | "shortcuts" }
  | { kind: "delete"; record: SessionRecord }
  | null;

const isTyping = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));

const isWriting = (target: EventTarget | null) =>
  target instanceof HTMLTextAreaElement && target.value !== "";

export function App() {
  const boot = useApp((s) => s.boot);
  // The open session is read through what the layout needs of it, so the shell does not
  // render again for every event of a run.
  const missing = useApp((s) => s.route.view === "missing");
  const memory = useApp((s) => s.route.view === "memory");
  const sessionId = useApp((s) => (s.route.view === "session" ? (s.open?.id ?? null) : null));
  const title = useApp((s) => (s.open?.record ? titleOf(s.open.record) : null));
  const status = useApp((s) =>
    s.route.view === "session" && s.open ? statusOf(s.open.transcript) : "idle",
  );
  const filesOpen = useApp((s) => s.files.open);
  const keyRefused = useApp((s) => s.keyRefused);
  const signIn = useApp((s) => s.signIn);
  const signedOut = signIn.at === "out";
  const announcement = useApp((s) => s.announcement);

  const [dialog, setDialog] = useState<DialogState>(null);
  const [railOpen, setRailOpen] = useState(loadRailOpen);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [theme, setTheme] = useState<Theme>(loadTheme);
  const [singleKeys, setSingleKeys] = useState(loadSingleKeys);
  const [renaming, setRenaming] = useState(false);
  const rail = useRef<HTMLElement>(null);
  const main = useRef<HTMLElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  const narrow = useMedia("(max-width: 760px)");
  const tight = useMedia(`(max-width: ${TIGHT}px)`);
  const systemDark = useMedia("(prefers-color-scheme: dark)");
  const files = sessionId !== null && filesOpen ? (narrow ? "sheet" : "column") : "closed";
  // The rail is a column while there is room for it beside the conversation and the files.
  const drawer = narrow || (tight && files === "column");
  const railShown = drawer ? drawerOpen : railOpen;

  useEffect(() => boot(), [boot]);

  // Nothing works until the server has a key it accepts, so the place to enter one opens.
  useEffect(() => {
    if (!keyRefused) return;
    setDrawerOpen(false);
    setDialog({ kind: "connection" });
  }, [keyRefused]);

  // What was open over the page goes with the page.
  useEffect(() => {
    if (!signedOut) return;
    setDrawerOpen(false);
    setDialog(null);
  }, [signedOut]);

  // The tab says how the session is doing, for whoever has gone to another one meanwhile: in
  // its title, and in the mark, which is ink at rest, blue while the session works and amber,
  // and filled like the ring, while it waits for the user.
  useEffect(() => {
    const name = missing
      ? "Not found"
      : memory
        ? "Memory"
        : sessionId === null
          ? "New session"
          : (title ?? "Session");
    if (signedOut) showTab("Sign in · Singletree", "idle");
    else if (status === "idle") showTab(`${name} · Singletree`, "idle");
    else if (status === "waiting") showTab(`Needs you · ${name}`, "waiting");
    else showTab(`Working · ${name}`, "working");
  }, [signedOut, missing, memory, sessionId, title, status]);

  // Focus follows the drawer in, and back out unless it has gone somewhere else by then.
  const drawerWasOpen = useRef(false);
  useEffect(() => {
    const focused = document.activeElement;
    if (!drawer) setDrawerOpen(false);
    else if (drawerOpen) rail.current?.querySelector("button")?.focus();
    else if (
      drawerWasOpen.current &&
      (focused === document.body || rail.current?.contains(focused))
    ) {
      menuButton.current?.focus();
    }
    drawerWasOpen.current = drawer && drawerOpen;
  }, [drawer, drawerOpen]);

  const showRail = useCallback(
    (shown: boolean) => {
      if (drawer) setDrawerOpen(shown);
      else {
        saveRailOpen(shown);
        setRailOpen(shown);
      }
    },
    [drawer],
  );

  // A dialog opened from the drawer replaces it instead of stacking on top of it.
  const openDialog = useCallback((next: DialogState) => {
    setDrawerOpen(false);
    setDialog(next);
  }, []);
  /** `search`: it is opened to find a session. */
  const openCommands = useCallback(
    (search: boolean) => openDialog({ kind: "commands", key: Date.now(), search }),
    [openDialog],
  );
  // A dialog that says it has closed may have another one in its place already.
  const closeDialog = () => setDialog((now) => (now === dialog ? null : now));

  const startNew = useCallback(() => {
    setDrawerOpen(false);
    useApp.getState().navigate({ view: "new" });
    requestAnimationFrame(() => input.current?.focus());
  }, []);

  const chooseTheme = (next: Theme) => {
    saveTheme(next);
    setTheme(next);
  };

  const commandsOpen = dialog?.kind === "commands";

  // Escape goes to the innermost thing that has the focus and a use for it, which then keeps
  // the key to itself: the command bar or another dialog, a popup, a field edited in place (a
  // title, a message), the files panel. What is left arrives here and closes what lies on top: the
  // drawer, then the files sheet under it. With neither open it brings a rewound view back to
  // now, and only when the view is at now it is the approval card's key.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // The sign-in screen has no commands and no shortcuts.
      if (signedOut) return;
      const mod = event.metaKey || event.ctrlKey;
      // The command bar opens from anywhere but from a dialog that asks for something.
      if (mod && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (document.querySelector("dialog[open]") === null) openCommands(false);
        else if (commandsOpen) setDialog(null);
        return;
      }
      if (hasOverlay()) return;
      const app = useApp.getState();
      const rewind = useRewind.getState();
      if (mod && event.key === ".") {
        event.preventDefault();
        if (app.open && statusOf(app.open.transcript) !== "idle") void app.stop();
      } else if (event.key === "Escape" && event.shiftKey) {
        event.preventDefault();
        input.current?.focus();
      } else if (event.key === "Escape") {
        if (drawer && drawerOpen) setDrawerOpen(false);
        else if (files === "sheet") app.closeFiles();
        // A message that is being written keeps the key, as it does from the approval card.
        else if (rewind.at !== null && !isWriting(event.target)) {
          // The key is used up: the approval card, which hears it too, leaves it alone.
          event.preventDefault();
          rewind.now();
        }
      } else if (singleKeys && !isTyping(event.target) && !mod && !event.altKey) {
        if (event.key === "n" || event.key === "N") {
          event.preventDefault();
          startNew();
        } else if (event.key === "/") {
          event.preventDefault();
          openCommands(true);
        } else if (event.key === "?") {
          event.preventDefault();
          setDialog({ kind: "shortcuts" });
        } else if (app.open && (event.key === "[" || event.key === "]")) {
          event.preventDefault();
          rewind.step(event.key === "[" ? -1 : 1);
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [signedOut, commandsOpen, drawer, drawerOpen, files, singleKeys, openCommands, startNew]);

  const runCommand = (command: Command) => {
    const app = useApp.getState();
    const rewind = useRewind.getState();
    switch (command.id) {
      case "retry":
        void app.forkAndSend(command.seq, command.text, command.checks);
        break;
      case "rewind":
        rewind.to(command.seq);
        break;
      case "now":
        rewind.now();
        break;
      case "fork":
      case "fork_here":
        void app.forkAt(command.seq);
        break;
      case "show_files":
        app.showFiles(rewind.at);
        break;
      case "hide_files":
        app.closeFiles();
        break;
      case "stop":
        void app.stop();
        break;
      case "rename":
        setRenaming(true);
        break;
      case "delete":
        if (app.open?.record) openDialog({ kind: "delete", record: app.open.record });
        break;
      case "new":
        startNew();
        break;
      case "memory":
        app.navigate({ view: "memory" });
        break;
      case "dark":
      case "light":
        chooseTheme(command.id);
        break;
      default:
        openDialog({ kind: command.id });
    }
  };

  // Nothing is drawn while it is not known which of the two screens it would be.
  if (signIn.at === "checking") return null;
  if (signIn.at === "out") {
    return (
      <>
        <SignInScreen
          provider={signIn.provider}
          why={signIn.why}
          onApiKey={() => setDialog({ kind: "connection" })}
        />
        {dialog?.kind === "connection" && <ConnectionDialog onClose={closeDialog} />}
      </>
    );
  }

  return (
    <div
      className="app"
      data-rail={drawer ? "drawer" : "column"}
      data-rail-open={railShown}
      data-files={files}
    >
      {/* A button, not a link to #main: the address after the # is the route. */}
      <button type="button" className="skip" onClick={() => main.current?.focus()}>
        Skip to the session
      </button>
      <aside ref={rail} className="rail" inert={!railShown}>
        <Rail
          singleKeys={singleKeys}
          hideLabel={drawer ? "Close the sidebar" : "Hide the sidebar"}
          onHide={() => showRail(false)}
          onSearch={() => openCommands(true)}
          onNavigate={() => setDrawerOpen(false)}
          onConnection={() => openDialog({ kind: "connection" })}
          onDelete={(record) => openDialog({ kind: "delete", record })}
          settings={
            <Settings
              theme={theme}
              onTheme={chooseTheme}
              singleKeys={singleKeys}
              onSingleKeys={(on) => {
                saveSingleKeys(on);
                setSingleKeys(on);
              }}
              onShortcuts={() => openDialog({ kind: "shortcuts" })}
            />
          }
        />
      </aside>
      {drawer && drawerOpen && (
        // For the pointer. The keyboard has the button beside the brand, and Escape.
        <button
          type="button"
          className="scrim"
          aria-label="Close the sidebar"
          tabIndex={-1}
          onClick={() => setDrawerOpen(false)}
        />
      )}

      <main
        ref={main}
        className="main"
        tabIndex={-1}
        inert={(drawer && drawerOpen) || files === "sheet"}
      >
        <TopBar
          menuRef={menuButton}
          menu={railShown ? null : drawer ? "drawer" : "column"}
          onMenu={() => showRail(true)}
          renaming={renaming}
          onRenaming={setRenaming}
          onDelete={(record) => setDialog({ kind: "delete", record })}
        />
        {sessionId !== null ? (
          <Session
            key={sessionId}
            inputRef={input}
            onConnection={() => setDialog({ kind: "connection" })}
          />
        ) : missing ? (
          <NotFound onNew={startNew} />
        ) : memory ? (
          <MemoryPage />
        ) : (
          <NewSession inputRef={input} onConnection={() => setDialog({ kind: "connection" })} />
        )}
      </main>

      {files !== "closed" && (
        // The panel is the landmark: a second one around it would name the same thing twice.
        <div className="files" inert={drawer && drawerOpen}>
          <FilesPanel />
        </div>
      )}

      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>

      {dialog?.kind === "commands" && (
        <CommandBar
          key={dialog.key}
          search={dialog.search}
          singleKeys={singleKeys}
          dark={theme === "system" ? systemDark : theme === "dark"}
          onCommand={runCommand}
          onSession={(id) => useApp.getState().navigate({ view: "session", id })}
          onClose={closeDialog}
        />
      )}
      {dialog?.kind === "connection" && <ConnectionDialog onClose={closeDialog} />}
      {dialog?.kind === "shortcuts" && (
        <ShortcutsDialog singleKeys={singleKeys} onClose={closeDialog} />
      )}
      {dialog?.kind === "delete" && <DeleteDialog record={dialog.record} onClose={closeDialog} />}
    </div>
  );
}
