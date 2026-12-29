// What the interface says and keeps around a sign-in through an identity provider. Signing in
// leaves the page for the provider's, so what has to outlast that waits in the browser's storage.

import { hashOf, routeOf } from "./route";

/** Why a sign-in did not work, by the reason the server puts in the address. */
const REASONS: ReadonlyMap<string, string> = new Map([
  ["cancelled", "You cancelled the sign-in. Sign in when you are ready."],
  [
    "email_not_verified",
    "Your email address has not been verified. Verify it with the sign-in service, then sign in again.",
  ],
  ["invalid_state", "That sign-in had expired or was begun somewhere else. Sign in again."],
  [
    "invalid_token",
    "The answer from the sign-in service could not be checked, so you were not signed in. Try again, and tell whoever runs this server if it happens again.",
  ],
  [
    "no_email",
    "The sign-in service gave no email address for this account. Sign in with an account that has one.",
  ],
  [
    "not_allowed",
    "This account may not use this server. Ask whoever runs it to let your address in.",
  ],
  ["provider_error", "The sign-in service could not finish the sign-in. Try again."],
  [
    "provider_unavailable",
    "The sign-in service cannot be reached right now. Try again in a few minutes.",
  ],
  ["rate_limited", "There have been too many sign-in attempts. Wait a minute, then try again."],
  ["server_busy", "The server is too busy to sign you in right now. Try again in a moment."],
]);

export const reasonSaid = (reason: string): string =>
  REASONS.get(reason) ?? "The sign-in did not work. Try again.";

export const ENDED = "Your sign-in has ended. Sign in again to go on where you were.";

/** Where signing in comes back to: the page as it is. */
export const here = () => `${location.pathname}${location.search}${location.hash}`;

/** The part of the address that says where in the chat one is. */
function place(): string {
  const route = routeOf(globalThis.location.hash);
  return route.view === "missing" ? globalThis.location.hash : hashOf(route);
}

// ---------------------------------------------------------------------------- what was typed

const KEPT = "singletree.kept";

interface Kept {
  hash: string;
  text: string;
}

/** The words in the message boxes on screen, each read by a function of its own. */
const boxes = new Set<() => string>();

/** A message box holds `text`. Returns how to take that back, for an effect. */
export function typing(text: string): () => void {
  const box = () => text;
  boxes.add(box);
  return () => void boxes.delete(box);
}

function kept(): Kept | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(KEPT) ?? "null") as Partial<Kept> | null;
    return typeof value?.hash === "string" && typeof value.text === "string"
      ? { hash: value.hash, text: value.text }
      : null;
  } catch {
    // Storage is blocked, or what it holds is not ours.
    return null;
  }
}

/**
 * Keep this place, and what was typed there and not sent: the messages in `unsent` and what
 * the boxes hold.
 */
export function keepPlace(unsent: readonly string[]): void {
  const words = new Set([...unsent, ...[...boxes].map((read) => read())].map((t) => t.trim()));
  words.delete("");
  try {
    sessionStorage.setItem(KEPT, JSON.stringify({ hash: place(), text: [...words].join("\n\n") }));
  } catch {
    // Storage is full or blocked: the words are lost with the page.
  }
}

/** What was kept for the message box of this place. */
export function keptText(): string {
  const waiting = kept();
  return waiting?.hash === place() ? waiting.text : "";
}

/** Drop what was kept for this place, which its box holds now. Without a place, drop all. */
export function dropKept(everything = false): void {
  if (!everything && kept()?.hash !== place()) return;
  try {
    sessionStorage.removeItem(KEPT);
  } catch {
    // See `keepPlace`.
  }
}

/**
 * Takes `?signin_error=` out of the address and says what it meant, or null without one. The
 * server sends a failed sign-in to the start page, so the place that was kept is put back.
 */
export function takeSignInError(): string | null {
  const url = new URL(globalThis.location.href);
  const reason = url.searchParams.get("signin_error");
  if (reason === null) return null;
  url.searchParams.delete("signin_error");
  url.hash = kept()?.hash ?? url.hash;
  history.replaceState(history.state, "", url);
  return reasonSaid(reason);
}

// ---------------------------------------------------------------------------- the admin page

const HELD = "singletree.admin.held";

/**
 * After a sign-out of the admin page its gate does not sign the person in again by itself,
 * until they ask to or sign in anew.
 */
export function holdAdmin(held: boolean): void {
  try {
    if (held) localStorage.setItem(HELD, "1");
    else localStorage.removeItem(HELD);
  } catch {
    // Storage is blocked: nothing is remembered, and nothing of the sign-in either.
  }
}

export function adminHeld(): boolean {
  try {
    return localStorage.getItem(HELD) !== null;
  } catch {
    return false;
  }
}
