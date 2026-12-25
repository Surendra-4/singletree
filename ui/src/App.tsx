import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ConnectionDialog } from "./components/ConnectionDialog";
import { Icon } from "./components/Icon";
import { NewSession } from "./components/NewSession";
import { Rail } from "./components/Rail";
import { SessionView } from "./components/SessionView";
import { ShortcutsDialog } from "./components/ShortcutsDialog";
import { useApp } from "./state/app";
import { loadTheme, saveTheme, type Theme } from "./state/settings";
import { statusOf } from "./state/transcript";

function useMedia(query: string): boolean {
  return useSyncExternalStore(
    (notify) => {
      const list = matchMedia(query);
      list.addEventListener("change", notify);
      return () => list.removeEventListener("change", notify);
    },
    () => matchMedia(query).matches,
  );
}

const isTyping = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));

export function App() {
  const boot = useApp((s) => s.boot);
  const route = useApp((s) => s.route);
  const open = useApp((s) => s.open);
  const announcement = useApp((s) => s.announcement);

  const [dialog, setDialog] = useState<"connection" | "shortcuts" | null>(null);
  const [drawer, setDrawer] = useState(false);
  const [workspace, setWorkspace] = useState(false);
  const [theme, setTheme] = useState<Theme>(loadTheme);
  const input = useRef<HTMLTextAreaElement>(null);

  const narrow = useMedia("(max-width: 860px)");
  const sheet = useMedia("(max-width: 1180px)");
  const systemDark = useMedia("(prefers-color-scheme: dark)");
  const dark = theme === "dark" || (theme === "system" && systemDark);

  useEffect(() => boot(), [boot]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (document.querySelector("dialog[open]")) return;
      const app = useApp.getState();
      const mod = event.metaKey || event.ctrlKey;
      if (event.altKey && !mod && event.code === "KeyN") {
        event.preventDefault();
        app.navigate({ view: "new" });
        requestAnimationFrame(() => input.current?.focus());
      } else if (event.altKey && !mod && event.code === "KeyH") {
        event.preventDefault();
        if (app.open) app.setTimelineOpen(!app.timelineOpen);
      } else if (mod && event.key === ".") {
        event.preventDefault();
        if (app.open && statusOf(app.open.transcript) !== "idle") void app.stop();
      } else if (event.key === "Escape") {
        setDrawer(false);
        setWorkspace(false);
      } else if (!isTyping(event.target) && !mod && !event.altKey) {
        if (event.key === "/") {
          event.preventDefault();
          input.current?.focus();
        } else if (event.key === "?") {
          event.preventDefault();
          setDialog("shortcuts");
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // A dialog opened from the drawer replaces it instead of stacking on top of it.
  const openDialog = (which: "connection" | "shortcuts") => {
    setDrawer(false);
    setDialog(which);
  };

  const toggleTheme = () => {
    const next: Theme = dark ? "light" : "dark";
    saveTheme(next);
    setTheme(next);
  };

  return (
    <div className="app">
      <a className="skip" href="#main">
        Skip to the session
      </a>
      <aside className={`rail${drawer ? " is-open" : ""}`} inert={narrow && !drawer}>
        <Rail
          dark={dark}
          onNavigate={() => setDrawer(false)}
          onConnection={() => openDialog("connection")}
          onShortcuts={() => openDialog("shortcuts")}
          onTheme={toggleTheme}
        />
      </aside>
      {narrow && drawer && (
        <button
          type="button"
          className="scrim"
          aria-label="Close the session list"
          onClick={() => setDrawer(false)}
        />
      )}

      <main id="main" className="main" tabIndex={-1}>
        {route.view === "session" && open ? (
          <SessionView
            key={open.id}
            open={open}
            inputRef={input}
            sheet={sheet}
            workspaceOpen={workspace}
            onWorkspace={setWorkspace}
            onMenu={() => setDrawer(true)}
            onConnection={() => setDialog("connection")}
          />
        ) : (
          <div className="new-wrap">
            <header className="work-head new-head">
              <button
                type="button"
                className="icon-btn menu-btn"
                aria-label="Open the session list"
                onClick={() => setDrawer(true)}
              >
                <Icon name="menu" />
              </button>
              <span className="work-title">Singletree</span>
            </header>
            <NewSession inputRef={input} onConnection={() => setDialog("connection")} />
          </div>
        )}
      </main>

      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>

      {dialog === "connection" && <ConnectionDialog onClose={() => setDialog(null)} />}
      {dialog === "shortcuts" && <ShortcutsDialog onClose={() => setDialog(null)} />}
    </div>
  );
}
