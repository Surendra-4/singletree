// Whether the dashboard may be shown, and why not when it may not. A sign-in link carries a
// one-time code after the `#`. The code is taken out of the address at once and exchanged for the
// token of a session, which this browser keeps under a key of its own. The token goes nowhere but
// into the Authorization header. On a server that signs people in through an identity provider,
// a person who is signed in needs no link.

import { create } from "zustand";
import { askVisitor, endSignIn } from "../api/auth";
import { ApiError } from "../api/client";
import { sentence } from "../format";
import { adminHeld, holdAdmin, offerAccounts, takeSignInError } from "../state/signin";
import { login, logout, me, Unreachable } from "./client";

const KEY = "singletree.admin";

export interface AdminSession {
  token: string;
  email: string;
  expiresAt: string;
}

export type Reason =
  /** No link and no session: the first visit. */
  | "none"
  | "bad_code"
  | "throttled"
  | "off"
  | "unreachable"
  | "failed"
  | "ended"
  | "signed_out"
  /** Signed out in this browser, but the server could not be told. */
  | "signed_out_here"
  /** Signed in through the identity provider, as somebody the page is not for. */
  | "not_admin";

/** The server's identity provider, and the address it signed this browser in as, if it did. */
export interface Sso {
  provider: string;
  email: string | null;
}

export type Gate =
  | { at: "checking" }
  | { at: "in"; session: AdminSession }
  | {
      at: "out";
      reason: Reason;
      /** How long the server asks to wait, for `throttled`. */
      retryAfter: number | null;
      /** The server's own words, for `failed`; with `sso`, why a sign-in did not work. */
      message: string | null;
      /** The new link did not work, and a sign-in from before is still here to go back to. */
      resume: boolean;
      /** Null when the server signs nobody in, or when this screen has no use for it. */
      sso: Sso | null;
    };

function isSession(value: unknown): value is AdminSession {
  if (typeof value !== "object" || value === null) return false;
  const { token, email, expiresAt } = value as Partial<AdminSession>;
  return typeof token === "string" && typeof email === "string" && typeof expiresAt === "string";
}

function load(): AdminSession | null {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return isSession(value) ? value : null;
  } catch {
    // Storage is blocked, or what it holds is not ours: signed out.
    return null;
  }
}

function save(session: AdminSession): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(session));
  } catch {
    // Storage is full or blocked: the sign-in lasts as long as the page does.
  }
}

function drop(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    // See `save`.
  }
}

/**
 * Forget a session that the server takes no longer: refused, or ended with the admin page being
 * turned off. Another tab may have signed in anew meanwhile, and that sign-in stays.
 */
function forget(token: string): void {
  if (load()?.token === token) drop();
}

async function askSso(): Promise<Sso | null> {
  const visitor = await askVisitor(30_000);
  if (visitor?.user) offerAccounts(false);
  return visitor && { provider: visitor.provider, email: visitor.user?.email ?? null };
}

/** End the admin session this browser holds, if it holds one. For the sign-out of the chat. */
export async function endAdminSession(): Promise<void> {
  const stored = load();
  if (!stored) return;
  drop();
  // The server may have ended it already, and the sign-out goes on either way.
  await logout(stored.token).catch(() => undefined);
}

const gone = (error: unknown): error is ApiError =>
  error instanceof ApiError && (error.status === 401 || error.status === 404);

/** The code of a sign-in link, which leaves the address and its history entry as it is read. */
function takeCode(): string | null {
  const found = /^#code=(.*)$/.exec(location.hash)?.[1];
  if (found === undefined) return null;
  history.replaceState(history.state, "", location.pathname + location.search);
  return found || null;
}

interface GateState {
  gate: Gate;
  /** On opening the page: the code in the address, else the session from before. */
  boot: () => void;
  /** A link opened in a tab that shows the page already changes only what is after the `#`. */
  follow: () => void;
  retry: () => void;
  resume: () => void;
  /** A request of the signed-in page failed. */
  fail: (error: unknown) => void;
  signOut: () => Promise<void>;
  /** Open the dashboard as the person the identity provider signed in. */
  openSignedIn: () => void;
  /** End the sign-in through the identity provider, to sign in as somebody else. */
  leaveProvider: () => Promise<void>;
}

export const createGate = () =>
  create<GateState>((set, get) => {
    let booted = false;
    let again: () => Promise<void> = async () => undefined;
    let turn = 0;
    /**
     * Shows that the gate is at work, and returns whether this is still what it is at: a link
     * that arrives meanwhile is not to be answered over by what was asked before it.
     */
    const begin = () => {
      turn += 1;
      const mine = turn;
      set({ gate: { at: "checking" } });
      return () => mine === turn;
    };

    const out = (
      reason: Reason,
      more: { retryAfter?: number | null; message?: string | null; sso?: Sso | null } = {},
    ) => {
      const resume = reason === "bad_code" || reason === "throttled" || reason === "failed";
      set({
        gate: {
          at: "out",
          reason,
          retryAfter: more.retryAfter ?? null,
          message: more.message ?? null,
          resume: resume && load() !== null,
          sso: more.sso ?? null,
        },
      });
    };

    const enter = (session: AdminSession) => {
      // Signed in: what a sign-out before said no longer holds.
      holdAdmin(false);
      save(session);
      set({ gate: { at: "in", session } });
    };

    const problem = (error: unknown) => {
      if (error instanceof Unreachable) return out("unreachable");
      if (error instanceof ApiError && error.status === 404) return out("off");
      if (error instanceof ApiError && error.status === 429) {
        return out("throttled", { retryAfter: error.retryAfter });
      }
      const said = error instanceof Error && error.message ? sentence(error.message) : "";
      out("failed", { message: said });
    };

    const exchange = async (code: string) => {
      again = () => exchange(code);
      const current = begin();
      try {
        const { token, email, expires_at } = await login(code);
        if (current()) enter({ token, email, expiresAt: expires_at });
      } catch (error) {
        if (!current()) return;
        // A code the server cannot even read (422) is a link that does not work, like any other.
        const bad = error instanceof ApiError && (error.status === 401 || error.status === 422);
        if (bad) out("bad_code");
        else problem(error);
      }
    };

    /** The way in without a link, for a person the identity provider has signed in. */
    const signedIn = async (sso: Sso) => {
      again = () => signedIn(sso);
      const current = begin();
      try {
        const { token, email, expires_at } = await login();
        if (current()) enter({ token, email, expiresAt: expires_at });
      } catch (error) {
        if (!current()) return;
        if (error instanceof ApiError && error.status === 403) out("not_admin", { sso });
        // The sign-in ended between the two requests.
        else if (error instanceof ApiError && error.status === 401) {
          out("ended", { sso: { ...sso, email: null } });
        } else problem(error);
      }
    };

    /**
     * No admin session, for `reason`. Where the server signs people in, somebody who is signed
     * in gets one for the asking: `byItself`, without a press, when the page is opened. `why`
     * says what became of a sign-in that was begun here.
     */
    const arrive = async (reason: "none" | "ended", byItself: boolean, why: string | null) => {
      const current = begin();
      const sso = await askSso();
      if (!current()) return;
      if (!sso?.email) out(reason, { sso, message: why });
      else if (byItself && !adminHeld()) await signedIn(sso);
      else out(reason === "none" && adminHeld() ? "signed_out" : reason, { sso });
    };

    const check = async (stored: AdminSession, byItself: boolean, why: string | null) => {
      again = () => check(stored, byItself, why);
      const current = begin();
      try {
        const { email, expires_at } = await me(stored.token);
        if (current()) enter({ token: stored.token, email, expiresAt: expires_at });
      } catch (error) {
        if (!current()) return;
        if (gone(error)) forget(stored.token);
        if (error instanceof ApiError && error.status === 401) {
          await arrive("ended", byItself, why);
        } else problem(error);
      }
    };

    const resume = (byItself = false, why: string | null = null) => {
      const stored = load();
      if (stored) void check(stored, byItself, why);
      else void arrive("none", byItself, why);
    };

    return {
      gate: { at: "checking" },
      boot: () => {
        // The page asks twice in development; the code works once.
        if (booted) return;
        booted = true;
        const code = takeCode();
        const why = takeSignInError();
        if (code === null) resume(true, why);
        else void exchange(code);
      },
      follow: () => {
        const code = takeCode();
        if (code !== null) void exchange(code);
      },
      retry: () => void again(),
      resume: () => resume(),
      fail: (error) => {
        const { gate } = get();
        if (gate.at !== "in" || !gone(error)) return;
        forget(gate.session.token);
        if (error.status === 401) void arrive("ended", false, null);
        else out("off");
      },
      signOut: async () => {
        const { gate } = get();
        if (gate.at !== "in") return;
        drop();
        holdAdmin(true);
        const current = begin();
        let reason: Reason = "signed_out";
        try {
          await logout(gate.session.token);
        } catch (error) {
          // A session that had ended already is as signed out as can be.
          const ended = error instanceof ApiError && error.status === 401;
          if (!ended) reason = "signed_out_here";
        }
        const sso = await askSso();
        if (current()) out(reason, { sso });
      },
      openSignedIn: () => {
        const { gate } = get();
        if (gate.at === "out" && gate.sso) void signedIn(gate.sso);
      },
      leaveProvider: async () => {
        const current = begin();
        try {
          await endSignIn();
        } catch (error) {
          if (!(error instanceof ApiError && error.status === 401)) return problem(error);
        }
        offerAccounts(true);
        const sso = await askSso();
        if (current()) out("signed_out", { sso });
      },
    };
  });

export const useGate = createGate();
