import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  adminHeld,
  dropKept,
  holdAdmin,
  keepPlace,
  keptText,
  offerAccounts,
  offersAccounts,
  reasonSaid,
  takeSignInError,
  typing,
} from "./signin";

/** The reasons of docs/ARCHITECTURE.md, "Sign-in through an identity provider". */
const REASONS = [
  "cancelled",
  "email_not_verified",
  "invalid_state",
  "invalid_token",
  "no_email",
  "not_allowed",
  "provider_error",
  "provider_unavailable",
  "rate_limited",
  "server_busy",
];

const storage = () => {
  const data = new Map<string, string>();
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
  };
};

/** A browser at `address`, which `history.replaceState` moves. */
function browser(address: string) {
  const location = new URL(address, "http://srv");
  vi.stubGlobal("location", location);
  vi.stubGlobal("history", {
    state: null,
    replaceState: (_: unknown, __: string, url: URL | string) => {
      location.href = new URL(url, location).href;
    },
  });
  vi.stubGlobal("sessionStorage", storage());
  vi.stubGlobal("localStorage", storage());
  return location;
}

beforeEach(() => void browser("/#/s/ses_1"));
afterEach(() => vi.unstubAllGlobals());

describe("why a sign-in did not work", () => {
  it("is a sentence of its own for every reason the server gives", () => {
    const sentences = REASONS.map(reasonSaid);
    expect(new Set(sentences).size).toBe(REASONS.length);
    for (const sentence of sentences) expect(sentence).toMatch(/^[A-Z].+\.$/);
  });

  it("is said in general words for a reason this page does not know", () => {
    for (const reason of ["something_new", "constructor", ""]) {
      expect(reasonSaid(reason)).toBe("The sign-in did not work. Try again.");
    }
  });

  it("is taken out of the address, and the place that was kept is put back", () => {
    keepPlace([]);
    // The server sends a failed sign-in to the start page.
    history.replaceState(null, "", "/?signin_error=cancelled&x=1");
    expect(takeSignInError()).toBe(reasonSaid("cancelled"));
    expect(`${location.pathname}${location.search}${location.hash}`).toBe("/?x=1#/s/ses_1");
  });

  it("leaves the place the server sends back, whatever was kept", () => {
    keepPlace([]);
    history.replaceState(null, "", "/?signin_error=cancelled#/s/ses_2");
    takeSignInError();
    expect(`${location.pathname}${location.search}${location.hash}`).toBe("/#/s/ses_2");
  });

  it("puts no place of the chat on the admin page", () => {
    keepPlace([]);
    history.replaceState(null, "", "/admin?signin_error=cancelled");
    takeSignInError();
    expect(`${location.pathname}${location.search}${location.hash}`).toBe("/admin");
  });

  it("has the next sign-in offer the accounts where another one can help, and only there", () => {
    const offered = REASONS.filter((reason) => {
      offerAccounts(false);
      history.replaceState(null, "", `/?signin_error=${reason}`);
      takeSignInError();
      return offersAccounts();
    });
    expect(offered).toEqual(["email_not_verified", "no_email", "not_allowed"]);
  });

  it("stops asking for the accounts when the provider fails, and only then", () => {
    const after = (reason: string) => {
      offerAccounts(true);
      history.replaceState(null, "", `/?signin_error=${reason}`);
      takeSignInError();
      return offersAccounts();
    };
    expect(after("cancelled")).toBe(true);
    expect(after("provider_error")).toBe(false);
  });

  it("is nothing without the parameter, and the address is left alone", () => {
    expect(takeSignInError()).toBeNull();
    expect(location.hash).toBe("#/s/ses_1");
  });
});

describe("what was typed when a sign-in ended", () => {
  it("is what the boxes hold and what was sent and is not in the log, once each", () => {
    const first = typing("half a thought ");
    const second = typing("");
    keepPlace(["not sent", "half a thought"]);
    first();
    second();
    expect(keptText()).toBe("not sent\n\nhalf a thought");
  });

  it("is for the box of the place it was typed at only, until that box has it", () => {
    const box = typing("here");
    keepPlace([]);
    box();
    location.hash = "#/s/ses_2";
    expect(keptText()).toBe("");
    dropKept();
    location.hash = "#/s/ses_1";
    expect(keptText()).toBe("here");
    dropKept();
    expect(keptText()).toBe("");
  });

  it("is not kept from a box that is gone", () => {
    typing("gone with its box")();
    keepPlace([]);
    expect(keptText()).toBe("");
  });

  it("can be dropped from any place", () => {
    const box = typing("here");
    keepPlace([]);
    box();
    location.hash = "#/new";
    dropKept(true);
    location.hash = "#/s/ses_1";
    expect(keptText()).toBe("");
  });

  it("takes a new-session screen for one place, however its address is written", () => {
    location.hash = "";
    const box = typing("a task");
    keepPlace([]);
    box();
    location.hash = "#/new";
    expect(keptText()).toBe("a task");
  });
});

describe("after a sign-out of the admin page", () => {
  it("is remembered until it is taken back", () => {
    expect(adminHeld()).toBe(false);
    holdAdmin(true);
    expect(adminHeld()).toBe(true);
    holdAdmin(false);
    expect(adminHeld()).toBe(false);
  });
});
