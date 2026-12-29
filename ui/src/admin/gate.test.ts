import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { offersAccounts, reasonSaid } from "../state/signin";
import { createGate } from "./gate";

const SESSION = { token: "adm_1", email: "owner@example.com", expiresAt: "2026-12-29T18:00:00Z" };
const UNTIL = "2026-12-30T06:00:00Z";
const ME = { email: "owner@example.com", expires_at: UNTIL };
const SIGNED_IN = { token: "adm_2", ...ME };

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers });
const refusal = (status: number, kind: string, headers: Record<string, string> = {}) =>
  json(status, { error: { kind, message: "the server's own words" } }, headers);

/** The browser as far as the gate uses one, and the requests it was sent. */
function browser(hash = "", stored?: unknown) {
  const data = new Map<string, string>();
  if (stored !== undefined) data.set("singletree.admin", JSON.stringify(stored));
  const location = { hash, pathname: "/admin", search: "" };
  const replaced: string[] = [];
  const requests: { method: string; path: string; key: string | undefined; body: unknown }[] = [];
  const answers = new Map<string, () => Response | Promise<Response>>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
  });
  vi.stubGlobal("location", location);
  vi.stubGlobal("history", {
    state: null,
    replaceState: (_: unknown, __: string, url: string) => {
      replaced.push(url);
      location.hash = "";
    },
  });
  vi.stubGlobal("fetch", async (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const headers = init?.headers as Record<string, string> | undefined;
    requests.push({
      method,
      path,
      key: headers?.Authorization,
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    });
    const answer = answers.get(`${method} ${path}`);
    if (!answer) throw new TypeError("no connection");
    return answer();
  });
  return {
    location,
    replaced,
    requests,
    answers,
    stored: () => data.get("singletree.admin") ?? null,
  };
}

const gateOf = () => {
  const gate = createGate();
  return { actions: () => gate.getState(), now: () => gate.getState().gate };
};

beforeEach(() => vi.unstubAllGlobals());
afterEach(() => vi.unstubAllGlobals());

describe("signing in", () => {
  it("shows what the page is when there is no link and no session", async () => {
    const at = browser();
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({ at: "out", reason: "none", resume: false, sso: null }),
    );
    // Only how one signs in here is asked, which is open to everybody.
    expect(at.requests.map((request) => request.path)).toEqual(["/v1/auth/config"]);
  });

  it("exchanges the code of a link for a token, and takes the code out of the address", async () => {
    const at = browser("#code=abc-123");
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    expect(at.replaced).toEqual(["/admin"]);
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.requests).toEqual([
      { method: "POST", path: "/v1/admin/login", key: undefined, body: { code: "abc-123" } },
    ]);
    expect(at.stored()).toContain("adm_2");
  });

  it("sends the code once however often the page boots", async () => {
    const at = browser("#code=abc");
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.requests).toHaveLength(1);
  });

  it.each([
    ["a code that is wrong, used or expired", refusal(401, "invalid_code"), "bad_code"],
    ["a code the server cannot read", refusal(422, "invalid_request"), "bad_code"],
    ["an admin page that is turned off", refusal(404, "not_found"), "off"],
    ["a server that fails", refusal(500, "internal"), "failed"],
  ])("says so for %s", async (_, answer, reason) => {
    const at = browser("#code=abc");
    at.answers.set("POST /v1/admin/login", () => answer);
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ at: "out", reason }));
    expect(at.stored()).toBeNull();
  });

  it("says how long to wait after too many tries", async () => {
    const at = browser("#code=abc");
    at.answers.set("POST /v1/admin/login", () =>
      refusal(429, "auth_rate_limited", { "Retry-After": "120" }),
    );
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({ reason: "throttled", retryAfter: 120 }),
    );
  });

  it("keeps the code when the server cannot be reached, for another try", async () => {
    const at = browser("#code=abc");
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ reason: "unreachable" }));
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    gate.actions().retry();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.requests.map((request) => request.body)).toEqual([{ code: "abc" }, { code: "abc" }]);
  });

  it("takes a link that arrives in a tab that is open already", async () => {
    const at = browser();
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    at.location.hash = "#code=later";
    gate.actions().follow();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.replaced).toEqual(["/admin"]);
  });
});

describe("a session from before", () => {
  it("is checked before the dashboard opens", async () => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    expect(gate.now().at).toBe("checking");
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.requests[0]?.key).toBe("Bearer adm_1");
  });

  it("is dropped when the server no longer knows it", async () => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => refusal(401, "unauthorized"));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ reason: "ended" }));
    expect(at.stored()).toBeNull();
  });

  it("can be gone back to when a new link does not work", async () => {
    const at = browser("#code=used", SESSION);
    at.answers.set("POST /v1/admin/login", () => refusal(401, "invalid_code"));
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ reason: "bad_code", resume: true }));
    gate.actions().resume();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
  });

  it("ends when a request of the dashboard is refused, and not for another failure", async () => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    gate.actions().fail(new ApiError(503, "overloaded", "busy"));
    gate.actions().fail(new TypeError("offline"));
    expect(gate.now().at).toBe("in");
    gate.actions().fail(new ApiError(401, "unauthorized", "no"));
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ reason: "ended" }));
    expect(at.stored()).toBeNull();
  });

  it("ends with the admin page being turned off under it", async () => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    gate.actions().fail(new ApiError(404, "not_found", "no"));
    expect(gate.now()).toMatchObject({ reason: "off" });
    expect(at.stored()).toBeNull();
  });

  it("leaves a newer sign-in of this browser alone when an older one ends", async () => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    // Another tab signed in while this one stood open.
    localStorage.setItem("singletree.admin", JSON.stringify({ ...SESSION, token: "adm_9" }));
    gate.actions().fail(new ApiError(401, "unauthorized", "no"));
    await vi.waitFor(() => expect(gate.now()).toMatchObject({ reason: "ended" }));
    expect(at.stored()).toContain("adm_9");
  });

  it.each([
    ["the server takes it", new Response(null, { status: 204 }), "signed_out"],
    ["it had ended", refusal(401, "unauthorized"), "signed_out"],
    ["the server cannot be told", null, "signed_out_here"],
  ])("is forgotten on signing out when %s", async (_, answer, reason) => {
    const at = browser("", SESSION);
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    if (answer) at.answers.set("POST /v1/admin/logout", () => answer);
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    await gate.actions().signOut();
    expect(gate.now()).toMatchObject({ at: "out", reason });
    expect(at.stored()).toBeNull();
  });
});

/** A server that signs people in through a provider, which has this person signed in. */
function provider(at: ReturnType<typeof browser>, email: string | null) {
  at.answers.set("GET /v1/auth/config", () => json(200, { auth: "oidc", provider: "Example ID" }));
  at.answers.set("GET /v1/auth/me", () =>
    email === null
      ? refusal(401, "unauthorized")
      : json(200, { email, name: "Sam", tenant_id: "ten_1", expires_at: UNTIL }),
  );
}

const logins = (at: ReturnType<typeof browser>) =>
  at.requests.filter((request) => request.path === "/v1/admin/login");

describe("with an identity provider", () => {
  it("offers to sign in with it, and asks for no admin session", async () => {
    const at = browser();
    provider(at, null);
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({
        reason: "none",
        sso: { provider: "Example ID", email: null },
      }),
    );
    expect(logins(at)).toEqual([]);
  });

  it("opens the dashboard by itself for a person who is signed in, with no code", async () => {
    const at = browser();
    provider(at, "owner@example.com");
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(logins(at)).toEqual([
      { method: "POST", path: "/v1/admin/login", key: undefined, body: {} },
    ]);
  });

  it("says which account may not open the page, and signs it out on request", async () => {
    const at = browser();
    provider(at, "guest@example.com");
    at.answers.set("POST /v1/admin/login", () => refusal(403, "not_admin"));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({
        reason: "not_admin",
        sso: { email: "guest@example.com" },
      }),
    );
    provider(at, null);
    at.answers.set("POST /v1/auth/logout", () => new Response(null, { status: 204 }));
    await gate.actions().leaveProvider();
    expect(gate.now()).toMatchObject({ reason: "signed_out", sso: { email: null } });
    expect(logins(at)).toHaveLength(1);
    expect(offersAccounts()).toBe(true);
  });

  it("says why a sign-in that was begun here did not work, and takes that out of the address", async () => {
    const at = browser();
    at.location.search = "?signin_error=not_allowed";
    provider(at, null);
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({
        reason: "none",
        message: reasonSaid("not_allowed"),
        sso: { email: null },
      }),
    );
    expect(at.replaced).toEqual(["/admin"]);
    expect(offersAccounts()).toBe(true);
  });

  it("does not sign a person back in by itself after they signed out, until they ask", async () => {
    const at = browser("", SESSION);
    provider(at, "owner@example.com");
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    at.answers.set("POST /v1/admin/logout", () => new Response(null, { status: 204 }));
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    await gate.actions().signOut();
    expect(gate.now()).toMatchObject({ reason: "signed_out" });

    // The page is opened again, in this visit or the next.
    const later = gateOf();
    later.actions().boot();
    await vi.waitFor(() =>
      expect(later.now()).toMatchObject({
        reason: "signed_out",
        sso: { email: "owner@example.com" },
      }),
    );
    expect(logins(at)).toEqual([]);
    later.actions().openSignedIn();
    await vi.waitFor(() => expect(later.now().at).toBe("in"));
    expect(logins(at)).toHaveLength(1);
  });

  it("opens again by itself when an admin session has run out before the page is opened", async () => {
    const at = browser("", SESSION);
    provider(at, "owner@example.com");
    at.answers.set("GET /v1/admin/me", () => refusal(401, "unauthorized"));
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    expect(at.stored()).toContain("adm_2");
  });

  it("does not sign in again by itself under a page whose session ends", async () => {
    const at = browser("", SESSION);
    provider(at, "owner@example.com");
    at.answers.set("GET /v1/admin/me", () => json(200, ME));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    gate.actions().fail(new ApiError(401, "unauthorized", "no"));
    await vi.waitFor(() =>
      expect(gate.now()).toMatchObject({ reason: "ended", sso: { email: "owner@example.com" } }),
    );
    expect(logins(at)).toEqual([]);
  });

  it("takes a link that arrives while it is still asking who is signed in", async () => {
    const at = browser();
    let answer: (response: Response) => void = () => undefined;
    at.answers.set(
      "GET /v1/auth/config",
      () =>
        new Promise((done) => {
          answer = done;
        }),
    );
    at.answers.set("POST /v1/admin/login", () => json(200, SIGNED_IN));
    const gate = gateOf();
    gate.actions().boot();
    await vi.waitFor(() => expect(at.requests).toHaveLength(1));
    at.location.hash = "#code=later";
    gate.actions().follow();
    await vi.waitFor(() => expect(gate.now().at).toBe("in"));
    answer(json(200, { auth: "none", provider: null }));
    await new Promise((done) => setTimeout(done, 0));
    expect(gate.now().at).toBe("in");
  });
});
