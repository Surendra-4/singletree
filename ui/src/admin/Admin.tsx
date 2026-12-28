// The admin page at /admin: the screens before a sign-in, and the dashboard after it. It is a
// chunk of its own, which people who never open the page do not download.

import { type ReactNode, useEffect } from "react";
import { Ring } from "../components/Ring";
import { showTab } from "../favicon";
import { Dashboard } from "./Dashboard";
import { type Gate, type Reason, useGate } from "./gate";
import { plural } from "./words";
import "./admin.css";

/** Made on the server by whoever can run commands there. */
const COMMAND = "singletree admin link <your address>";

interface Screen {
  title: string;
  text: string;
  /** How to make a link follows the words. */
  command?: boolean;
  retry?: boolean;
}

function screenOf(reason: Reason, retryAfter: number | null, message: string | null): Screen {
  switch (reason) {
    case "none":
      return {
        title: "Admin",
        text:
          "This page shows how this server is used. It opens with a sign-in link, which is made on the server for one of the addresses that its configuration names:",
        command: true,
      };
    case "bad_code":
      return {
        title: "That sign-in link does not work",
        text: "A link works once, and only for a short time. Make a new one on the server:",
        command: true,
      };
    case "throttled": {
      const seconds = retryAfter === null ? null : Math.ceil(retryAfter);
      const wait =
        seconds === null
          ? "a while"
          : seconds < 90
            ? plural(seconds, "second")
            : plural(Math.ceil(seconds / 60), "minute");
      return {
        title: "Too many tries",
        text: `The server takes no more sign-ins from this address for now. Try again in ${wait}.`,
        retry: true,
      };
    }
    case "off":
      return {
        title: "The admin page is not turned on",
        text:
          "This server names nobody who may open it. Add your address to emails under [admin] in the server's configuration, and restart the server.",
      };
    case "unreachable":
      return {
        title: "The server cannot be reached",
        text: "Check that it is running and that this computer can reach it.",
        retry: true,
      };
    case "failed":
      return {
        title: "Signing in did not work",
        text: message || "The server did not say why.",
        retry: true,
      };
    case "ended":
      return {
        title: "Your sign-in has ended",
        text: "Sign in again with a new link, made on the server:",
        command: true,
      };
    case "signed_out":
      return {
        title: "You are signed out",
        text: "To sign in again, make a new link on the server:",
        command: true,
      };
    case "signed_out_here":
      return {
        title: "You are signed out in this browser",
        text:
          "The server could not be told, so the session stays good there until it expires. To sign in again, make a new link:",
        command: true,
      };
  }
}

/** The mark at scale, as on a new session, over what there is to say. */
function Stage({ title, live, children }: { title: string; live?: boolean; children?: ReactNode }) {
  return (
    <main className="admin-gate">
      <div className="stage">
        <div className="empty">
          <div className="origin">
            <Ring state={live ? "live" : "idle"} />
          </div>
          <h1>{title}</h1>
          {children}
        </div>
      </div>
    </main>
  );
}

function SignIn({ gate }: { gate: Exclude<Gate, { at: "in" }> }) {
  const retry = useGate((s) => s.retry);
  const resume = useGate((s) => s.resume);
  if (gate.at === "checking") return <Stage title="Signing in" live />;

  const screen = screenOf(gate.reason, gate.retryAfter, gate.message);
  return (
    <Stage title={screen.title}>
      <p className="reason" role="alert">
        {screen.text}
      </p>
      {screen.command && (
        <>
          <pre className="command">{COMMAND}</pre>
          <p className="after">Then open the link it prints in this browser.</p>
        </>
      )}
      {(screen.retry || gate.resume) && (
        <div className="ways">
          {screen.retry && (
            <button type="button" className="btn primary" onClick={retry}>
              Try again
            </button>
          )}
          {gate.resume && (
            <button type="button" className="btn ghost" onClick={resume}>
              Go to the dashboard
            </button>
          )}
        </div>
      )}
    </Stage>
  );
}

export function Admin() {
  const gate = useGate((s) => s.gate);

  useEffect(() => {
    showTab("Admin · Singletree", "idle");
    const { boot, follow } = useGate.getState();
    boot();
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);

  return gate.at === "in" ? (
    <Dashboard key={gate.session.token} session={gate.session} />
  ) : (
    <SignIn gate={gate} />
  );
}
