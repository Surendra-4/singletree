// The admin page at /admin: the screens before a sign-in, and the dashboard after it. It is a
// chunk of its own, which people who never open the page do not download.

import { type ReactNode, useEffect } from "react";
import { loginUrl } from "../api/auth";
import { Ring } from "../components/Ring";
import { showTab } from "../favicon";
import { holdAdmin, offersAccounts } from "../state/signin";
import { Dashboard } from "./Dashboard";
import { type Gate, type Reason, type Sso, useGate } from "./gate";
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

type Out = Extract<Gate, { at: "out" }>;

/** `sso` is set where the server's identity provider is a way in: then no link is asked for. */
function screenOf({ reason, retryAfter, message, sso }: Out): Screen {
  switch (reason) {
    case "none":
      return sso
        ? {
            title: "Admin",
            text:
              message ??
              "This page shows how this server is used. It opens for the addresses that the server's configuration names.",
          }
        : {
            title: "Admin",
            text: "This page shows how this server is used. It opens with a sign-in link, which is made on the server for one of the addresses that its configuration names:",
            command: true,
          };
    case "not_admin":
      return {
        title: "This account cannot open the admin page",
        text: `You are signed in as ${sso?.email}, which is not an address the server names for this page.`,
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
        text: "This server names nobody who may open it. Add your address to emails under [admin] in the server's configuration, and restart the server.",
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
      return sso
        ? { title: "Your sign-in has ended", text: message ?? "Sign in again to go on." }
        : {
            title: "Your sign-in has ended",
            text: "Sign in again with a new link, made on the server:",
            command: true,
          };
    case "signed_out": {
      const title = "You are signed out";
      if (!sso) {
        return { title, text: "To sign in again, make a new link on the server:", command: true };
      }
      return {
        title,
        text: sso.email
          ? `You are still signed in to Singletree as ${sso.email}.`
          : "Sign in again to open the admin page.",
      };
    }
    case "signed_out_here": {
      const title = "You are signed out in this browser";
      const text =
        "The server could not be told, so the session stays good there until it expires.";
      return sso
        ? { title, text }
        : { title, text: `${text} To sign in again, make a new link:`, command: true };
    }
  }
}

/** The ways on where the server's identity provider signs people in. */
function ProviderWays({ reason, sso }: { reason: Reason; sso: Sso }) {
  const openSignedIn = useGate((s) => s.openSignedIn);
  const leaveProvider = useGate((s) => s.leaveProvider);
  if (reason === "not_admin") {
    return (
      <>
        <a className="btn primary" href="/">
          Go to Singletree
        </a>
        <button type="button" className="btn ghost" onClick={() => void leaveProvider()}>
          Sign out
        </button>
      </>
    );
  }
  return sso.email ? (
    <button type="button" className="btn primary" onClick={openSignedIn}>
      Open the admin page
    </button>
  ) : (
    <a
      className="btn primary"
      href={loginUrl("/admin", offersAccounts())}
      onClick={() => holdAdmin(false)}
    >
      Sign in with {sso.provider}
    </a>
  );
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

  const screen = screenOf(gate);
  return (
    <Stage title={screen.title}>
      <p className="reason" role="alert">
        {screen.text}
      </p>
      {screen.command && (
        <>
          <pre className="cli">{COMMAND}</pre>
          <p className="then-open">Then open the link it prints in this browser.</p>
        </>
      )}
      {(screen.retry || gate.resume || gate.sso) && (
        <div className="ways">
          {gate.sso && <ProviderWays reason={gate.reason} sso={gate.sso} />}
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
