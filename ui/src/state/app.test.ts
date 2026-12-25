import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Check, SessionRecord } from "../api/types";
import { useApp } from "./app";
import { ev } from "./fixtures.test-util";

/**
 * The browser the store runs in, as far as it uses one: storage, the address, and a server
 * that answers the requests named in `answers` ("METHOD path") and 404 to the rest. It is in
 * place before the store's module is loaded, since the store reads its settings there.
 */
const server = vi.hoisted(() => {
  const requests: { method: string; path: string; body: unknown }[] = [];
  const answers = new Map<string, () => Response>();
  const stored = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => void stored.set(key, value),
    removeItem: (key: string) => void stored.delete(key),
  });
  vi.stubGlobal("location", { hash: "" });
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const { pathname: path } = new URL(String(input), "http://srv");
    const method = init?.method ?? "GET";
    const body: unknown = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    requests.push({ method, path, body });
    const answer = answers.get(`${method} ${path}`);
    if (answer) return answer();
    return new Response(JSON.stringify({ error: { kind: "not_found", message: "not there" } }), {
      status: 404,
    });
  });
  return { requests, answers, stored };
});

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const refusal = (status: number, kind: string) =>
  json(status, { error: { kind, message: "the server's own words" } });

function record(id: string, parentId: string | null = null): SessionRecord {
  const created = ev.created();
  if (created.type !== "session.created") throw new Error("the fixture changed");
  return {
    id,
    tenant_id: "tenant_1",
    title: "Fix the date parser",
    status: "idle",
    config: created.config,
    head_seq: 7,
    created_at: "2026-01-01T12:00:00Z",
    updated_at: "2026-01-01T12:00:00Z",
    parent_id: parentId,
    forked_at_seq: parentId === null ? null : 7,
  };
}

const app = () => useApp.getState();
const posted = (path: string) =>
  server.requests.filter((request) => request.method === "POST" && request.path === path);

beforeEach(() => {
  app().navigate({ view: "new" });
  useApp.setState({
    sessions: [],
    notice: null,
    files: { open: false, at: null, tab: "changes", path: null },
  });
  server.requests.length = 0;
  server.answers.clear();
  server.stored.clear();
  app().navigate({ view: "session", id: "ses_1" });
});

describe("the files panel", () => {
  it("opens on the files of a point, on the tab it was last on", () => {
    app().showFiles(12);
    expect(app().files).toEqual({ open: true, at: 12, tab: "changes", path: null });
    app().setFilesTab("all");
    app().showFiles(null);
    expect(app().files).toEqual({ open: true, at: null, tab: "all", path: null });
  });

  it("opens a changed file on the changes tab", () => {
    app().setFilesTab("all");
    app().showFiles(12, "parser.py");
    expect(app().files).toEqual({ open: true, at: 12, tab: "changes", path: "parser.py" });
  });

  it("keeps the open file when it is closed and opened again, and when the point moves", () => {
    app().showFiles(12, "parser.py");
    app().closeFiles();
    expect(app().files).toMatchObject({ open: false, at: 12, path: "parser.py" });
    app().showFiles(12);
    expect(app().files).toMatchObject({ open: true, path: "parser.py" });
    app().showFiles(20);
    expect(app().files).toMatchObject({ at: 20, path: "parser.py" });
    app().showFiles(null);
    expect(app().files).toMatchObject({ at: null, path: "parser.py" });
  });

  it("closes the open file when the tab changes, and on request", () => {
    app().showFiles(12, "parser.py");
    app().setFilesTab("changes");
    expect(app().files.path).toBe("parser.py");
    app().setFilesTab("all");
    expect(app().files).toMatchObject({ tab: "all", path: null });
    app().selectFile("README.md");
    expect(app().files.path).toBe("README.md");
    app().selectFile(null);
    expect(app().files.path).toBeNull();
  });

  it("goes back to the latest files when another session is opened, and stays open", () => {
    app().setFilesTab("all");
    app().showFiles(12);
    app().selectFile("parser.py");
    app().navigate({ view: "session", id: "ses_2" });
    expect(app().files).toEqual({ open: true, at: null, tab: "all", path: null });
  });
});

describe("a fork", () => {
  const checks: Check[] = [{ name: "tests", command: "pytest -q" }];
  const forks = () =>
    server.answers.set("POST /v1/sessions/ses_1/fork", () => json(201, record("ses_2", "ses_1")));

  it("opens the new session, which keeps the completion checks", async () => {
    forks();
    app().setChecks(checks);
    expect(await app().forkAt(7)).toBeNull();
    expect(posted("/v1/sessions/ses_1/fork")[0]?.body).toEqual({ at_seq: 7 });
    expect(app().route).toEqual({ view: "session", id: "ses_2" });
    expect(app().open).toMatchObject({ id: "ses_2", checks });
    expect(app().sessions.map((session) => session.id)).toEqual(["ses_2"]);
    expect(app().notice).toBeNull();
  });

  it("stays where it is and says why when the point was not recorded", async () => {
    server.answers.set("POST /v1/sessions/ses_1/fork", () =>
      refusal(409, "workspace_not_recorded"),
    );
    const why =
      "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.";
    expect(await app().forkAt(7)).toBe(why);
    expect(app().notice).toBe(why);
    expect(app().route).toEqual({ view: "session", id: "ses_1" });
  });

  it("sends the edited message in the new session, with the checks it is given", async () => {
    forks();
    server.answers.set("POST /v1/sessions/ses_2/messages", () =>
      json(202, { message_id: "m", seq: 8 }),
    );
    expect(await app().forkAndSend(7, "Accept dotted dates too.", checks)).toBeNull();
    expect(app().open).toMatchObject({ id: "ses_2", checks });
    await vi.waitFor(() => expect(posted("/v1/sessions/ses_2/messages")).toHaveLength(1));
    expect(posted("/v1/sessions/ses_2/messages")[0]?.body).toMatchObject({
      text: "Accept dotted dates too.",
      delivery: "after_turn",
      checks,
    });
    expect(app().open?.outbox).toMatchObject([{ text: "Accept dotted dates too.", failed: null }]);
  });

  it("sends nothing when there is no fork", async () => {
    server.answers.set("POST /v1/sessions/ses_1/fork", () =>
      refusal(409, "workspace_not_recorded"),
    );
    expect(await app().forkAndSend(7, "Accept dotted dates too.")).toMatch(/was not recorded/);
    expect(app().open).toMatchObject({ id: "ses_1", outbox: [] });
    expect(server.requests.some((request) => request.path.endsWith("/messages"))).toBe(false);
  });

  it("keeps the text in the new session's outbox when sending it fails, to be sent again", async () => {
    forks();
    server.answers.set("POST /v1/sessions/ses_2/messages", () => refusal(500, "internal"));
    expect(await app().forkAndSend(7, "Accept dotted dates too.")).toBeNull();
    await vi.waitFor(() => expect(app().open?.outbox[0]?.failed).toBe("The server's own words."));
    expect(app().route).toEqual({ view: "session", id: "ses_2" });
    expect(app().open).toMatchObject({
      id: "ses_2",
      outbox: [{ text: "Accept dotted dates too." }],
    });

    server.answers.set("POST /v1/sessions/ses_2/messages", () =>
      json(202, { message_id: "m", seq: 8 }),
    );
    app().retrySend(app().open?.outbox[0]?.messageId ?? "");
    await vi.waitFor(() => expect(posted("/v1/sessions/ses_2/messages")).toHaveLength(2));
    const [first, second] = posted("/v1/sessions/ses_2/messages");
    expect(second?.body).toEqual(first?.body);
    expect(app().open?.outbox).toMatchObject([{ failed: null }]);
  });
});

describe("a refused key", () => {
  it("is remembered from any request, and forgotten when the server answers the list again", async () => {
    server.answers.set("GET /v1/sessions", () => refusal(401, "unauthorized"));
    await app().refreshSessions();
    expect(app().keyRefused).toBe(true);
    expect(app().sessionsLoad).toEqual({
      state: "error",
      message: "The server refused the API key. Check it in Connection.",
    });

    server.answers.set("GET /v1/sessions", () => json(200, { sessions: [], next_before: null }));
    await app().refreshSessions();
    expect(app()).toMatchObject({ keyRefused: false, sessionsLoad: { state: "ready" } });
  });

  it("is what an address is told after many requests without a valid key", async () => {
    server.answers.set("GET /v1/sessions", () => refusal(429, "auth_rate_limited"));
    await app().refreshSessions();
    expect(app().keyRefused).toBe(true);
    expect(server.requests.filter((request) => request.path === "/v1/sessions")).toHaveLength(1);
    useApp.setState({ keyRefused: false });
  });
});
