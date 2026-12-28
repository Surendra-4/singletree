// Whether the dashboard may be shown, and why not when it may not. A sign-in link carries a
// one-time code after the `#`. The code is taken out of the address at once and exchanged for the
// token of a session, which this browser keeps under a key of its own. The token goes nowhere but
// into the Authorization header.

import { create } from "zustand";
import { ApiError } from "../api/client";
import { sentence } from "../format";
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
  | "signed_out_here";

export type Gate =
  | { at: "checking" }
  | { at: "in"; session: AdminSession }
  | {
      at: "out";
      reason: Reason;
      /** How long the server asks to wait, for `throttled`. */
      retryAfter: number | null;
      /** The server's own words, for `failed`. */
      message: string | null;
      /** The new link did not work, and a sign-in from before is still here to go back to. */
      resume: boolean;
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
}

export const createGate = () =>
  create<GateState>((set, get) => {
    let booted = false;
    let again: () => Promise<void> = async () => undefined;

    const out = (reason: Reason, more: { retryAfter?: number | null; message?: string } = {}) => {
      const resume = reason === "bad_code" || reason === "throttled" || reason === "failed";
      set({
        gate: {
          at: "out",
          reason,
          retryAfter: more.retryAfter ?? null,
          message: more.message ?? null,
          resume: resume && load() !== null,
        },
      });
    };

    const enter = (session: AdminSession) => {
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
      set({ gate: { at: "checking" } });
      try {
        const { token, email, expires_at } = await login(code);
        enter({ token, email, expiresAt: expires_at });
      } catch (error) {
        // A code the server cannot even read (422) is a link that does not work, like any other.
        const bad = error instanceof ApiError && (error.status === 401 || error.status === 422);
        if (bad) out("bad_code");
        else problem(error);
      }
    };

    const check = async (stored: AdminSession) => {
      again = () => check(stored);
      set({ gate: { at: "checking" } });
      try {
        const { email, expires_at } = await me(stored.token);
        enter({ token: stored.token, email, expiresAt: expires_at });
      } catch (error) {
        if (gone(error)) forget(stored.token);
        if (error instanceof ApiError && error.status === 401) out("ended");
        else problem(error);
      }
    };

    const resume = () => {
      const stored = load();
      if (stored) void check(stored);
      else out("none");
    };

    return {
      gate: { at: "checking" },
      boot: () => {
        // The page asks twice in development; the code works once.
        if (booted) return;
        booted = true;
        const code = takeCode();
        if (code === null) resume();
        else void exchange(code);
      },
      follow: () => {
        const code = takeCode();
        if (code !== null) void exchange(code);
      },
      retry: () => void again(),
      resume,
      fail: (error) => {
        const { gate } = get();
        if (gate.at !== "in" || !gone(error)) return;
        forget(gate.session.token);
        out(error.status === 401 ? "ended" : "off");
      },
      signOut: async () => {
        const { gate } = get();
        if (gate.at !== "in") return;
        drop();
        set({ gate: { at: "checking" } });
        try {
          await logout(gate.session.token);
          out("signed_out");
        } catch (error) {
          // A session that had ended already is as signed out as can be.
          const ended = error instanceof ApiError && error.status === 401;
          out(ended ? "signed_out" : "signed_out_here");
        }
      },
    };
  });

export const useGate = createGate();
