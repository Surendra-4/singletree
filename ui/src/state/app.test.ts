import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Check, Delta, FamilyMember, SessionRecord } from "../api/types";
import { liveStatus, useApp } from "./app";
import { ev, foldEvents, log } from "./fixtures.test-util";
import { applyDeltas, applyEvents, slotWait } from "./transcript";

/**
 * The browser the store runs in, as far as it uses one: storage, the address, and a server
 * that answers the requests named in `answers` ("METHOD path") and 404 to the rest. It is in
 * place before the store's module is loaded, since the store reads its settings there.
 */
const server = vi.hoisted(() => {
  const requests: { method: string; path: string; body: unknown }[] = [];
  const answers = new Map<string, () => Response>();
  const stored = new Map<string, string>();
  const kept = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
    removeItem: (key: string) => void kept.delete(key),
  });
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
  return { requests, answers, stored, kept };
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

/** A session whose model call has been asked for and has not answered. */
const calling = log(
  ev.created(),
  ev.user("m1", "go"),
  ev.runStarted("r1"),
  ev.delivered("m1"),
  ev.modelRequested("c1", "r1", 1),
);

/** The session as its family has it, before anything was said in it. */
function member(id: string, parent: string | null = null): FamilyMember {
  const { tenant_id: _tenant, config: _config, ...kept } = record(id, parent);
  const silent = { first_message: null, first_message_seq: null, first_run: null };
  return { ...kept, ...silent, left_run: null };
}

const app = () => useApp.getState();
const posted = (path: string) =>
  server.requests.filter((request) => request.method === "POST" && request.path === path);

beforeEach(() => {
  // The page has found its way in, as it has before anything can be done in it.
  useApp.setState({ signIn: { at: "none" } });
  app().navigate({ view: "new" });
  useApp.setState({
    sessions: [],
    visited: [],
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

describe("stepping to another attempt", () => {
  const landing = { seq: 7, bottom: 240, by: "next" } as const;
  /** The log of ses_2, on a stream that stays open, once `head` says how long it is. */
  function logOf(head: number) {
    const frames: (() => void)[] = [];
    vi.stubGlobal("requestAnimationFrame", (frame: () => void) => frames.push(frame));
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
    server.answers.set("GET /v1/sessions/ses_2", () =>
      json(200, { ...record("ses_2", "ses_1"), head_seq: head }),
    );
    server.answers.set("GET /v1/sessions/ses_2/stream", () => {
      const events = calling.map((event) => `event: event\ndata: ${JSON.stringify(event)}\n\n`);
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => controller.enqueue(new TextEncoder().encode(events.join(""))),
      });
      return new Response(body, { status: 200 });
    });
    return () => {
      for (const frame of frames.splice(0)) frame();
    };
  }

  it("leaves what is on screen there until the log of the other session is here", async () => {
    const draw = logOf(calling.length);
    app().showFiles(12);
    app().stepTo("ses_2", landing);
    expect(app().route).toEqual({ view: "session", id: "ses_2" });
    expect(app()).toMatchObject({ open: { id: "ses_1" }, files: { at: 12 }, arriving: "ses_2" });
    await vi.waitFor(() => {
      draw();
      expect(app().open?.id).toBe("ses_2");
    });
    expect(app().open).toMatchObject({ landing, transcript: { lastSeq: calling.length } });
    expect(app().arriving).toBeNull();
    expect(app().files).toMatchObject({ open: true, at: null });
  });

  it("shows the other session without a log when there is none to read", async () => {
    app().stepTo("ses_2", landing);
    await vi.waitFor(() => expect(app().open?.id).toBe("ses_2"));
    expect(app().open?.stream).toMatchObject({ phase: "failed", cause: "gone" });
  });

  it("is forgotten when the user goes somewhere else meanwhile", async () => {
    const draw = logOf(calling.length);
    app().stepTo("ses_2", landing);
    app().navigate({ view: "session", id: "ses_3" });
    expect(app().open?.id).toBe("ses_3");
    await vi.waitFor(() => expect(app().open?.stream.phase).toBe("failed"));
    draw();
    expect(app().open).toMatchObject({ id: "ses_3", landing: null });
  });
});

describe("the family of the open session", () => {
  const answer = (id: string, ...sessions: FamilyMember[]) =>
    server.answers.set(`GET /v1/sessions/${id}/family`, () =>
      json(200, { root_id: "ses_1", truncated: false, sessions }),
    );
  const ids = () => app().family?.sessions.map((session) => session.id);

  it("is read when a session opens, and stays while the next one is in it too", async () => {
    answer("ses_4", member("ses_1"), member("ses_4", "ses_1"));
    app().navigate({ view: "session", id: "ses_4" });
    await vi.waitFor(() => expect(ids()).toEqual(["ses_1", "ses_4"]));
    app().navigate({ view: "session", id: "ses_1" });
    expect(ids()).toEqual(["ses_1", "ses_4"]);
    app().navigate({ view: "session", id: "ses_9" });
    expect(app().family).toBeNull();
  });

  it("has a fork with its message as soon as the server has made it", async () => {
    answer("ses_1", member("ses_1"));
    await app().refreshFamily();
    server.answers.set("POST /v1/sessions/ses_1/fork", () => json(201, record("ses_2", "ses_1")));
    await app().forkAndSend(7, "Once more.");
    expect(app().family?.sessions).toMatchObject([
      { id: "ses_1" },
      { id: "ses_2", forked_at_seq: 7, first_message: "Once more." },
    ]);
  });

  it("stays as it was read when it cannot be read again, which is said and forgotten", async () => {
    answer("ses_1", member("ses_1"), member("ses_2", "ses_1"));
    await app().refreshFamily();
    server.answers.set("GET /v1/sessions/ses_1/family", () => refusal(500, "internal"));
    await app().refreshFamily();
    expect(ids()).toEqual(["ses_1", "ses_2"]);
    expect(app()).toMatchObject({ familyError: "The server's own words.", notice: null });
    answer("ses_1", member("ses_1"));
    await app().refreshFamily();
    expect(app().familyError).toBeNull();
    expect(ids()).toEqual(["ses_1"]);
  });
});

describe("deleting a session with its forks", () => {
  /** The first session, two forks of it, and a fork of the second, as the server lists them. */
  const tree = [
    member("ses_1", null),
    member("ses_2", "ses_1"),
    member("ses_3", "ses_1"),
    member("ses_4", "ses_2"),
  ];
  const listed = ["ses_4", "ses_3", "ses_2", "ses_1", "ses_0"];
  const answers = (truncated: boolean) =>
    server.answers.set("GET /v1/sessions/ses_3/family", () =>
      json(200, { root_id: "ses_1", truncated, sessions: tree }),
    );
  const deletions = () =>
    server.requests.filter(({ method }) => method === "DELETE").map(({ path }) => path.slice(13));
  const gone = (...ids: string[]) => {
    for (const id of ids) {
      server.answers.set(`DELETE /v1/sessions/${id}`, () => new Response(null, { status: 204 }));
    }
  };

  beforeEach(() => {
    const parents = new Map(tree.map((one) => [one.id, one.parent_id]));
    useApp.setState({ sessions: listed.map((id) => record(id, parents.get(id) ?? null)) });
  });

  it("takes each fork before the session it came from, and the first session last", async () => {
    answers(false);
    gone(...listed);
    const ids = await app().wholeFamily("ses_3");
    expect(ids).toEqual(["ses_4", "ses_3", "ses_2", "ses_1"]);
    const done = app().deleteSessions(ids);
    // The open session was one of them, and none of them is listed from here on.
    expect(app().route).toEqual({ view: "new" });
    expect([...app().deleting]).toEqual(ids);
    await done;
    expect(deletions()).toEqual(ids);
    expect(app().sessions.map((session) => session.id)).toEqual(["ses_0"]);
    expect(app()).toMatchObject({ notice: null });
    expect(app().deleting.size).toBe(0);
  });

  it("reads the whole session list when the server's family is cut short", async () => {
    answers(true);
    const pages = [
      { sessions: [record("ses_5", "ses_4"), record("ses_4", "ses_2")], next_before: "ses_4" },
      {
        sessions: [record("ses_3", "ses_1"), record("ses_2", "ses_1"), record("ses_1")],
        next_before: null,
      },
    ];
    server.answers.set("GET /v1/sessions", () => json(200, pages.shift()));
    expect(await app().wholeFamily("ses_3")).toEqual(["ses_5", "ses_4", "ses_3", "ses_2", "ses_1"]);
  });

  it("ends at the first one that cannot be deleted, and lists the rest again", async () => {
    gone("ses_4", "ses_1");
    // The third was deleted somewhere else already.
    server.answers.set("DELETE /v1/sessions/ses_2", () => refusal(500, "internal"));
    await app().deleteSessions(["ses_4", "ses_3", "ses_2", "ses_1"]);
    expect(deletions()).toEqual(["ses_4", "ses_3", "ses_2"]);
    expect(app().sessions.map((session) => session.id)).toEqual(["ses_2", "ses_1", "ses_0"]);
    expect(app().deleting.size).toBe(0);
    expect(app().notice).toBe("Only 2 of 4 sessions could be deleted. The server's own words.");
    await app().deleteSessions(["ses_2"]);
    expect(app().notice).toBe("No session was deleted. The server's own words.");
  });
});

describe("the sessions that have been open", () => {
  it("are remembered with the last one first", () => {
    app().navigate({ view: "session", id: "ses_2" });
    app().navigate({ view: "session", id: "ses_3" });
    app().navigate({ view: "session", id: "ses_2" });
    app().navigate({ view: "new" });
    expect(app().visited).toEqual(["ses_2", "ses_3", "ses_1"]);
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

describe("a person signed in through the identity provider", () => {
  const email = "ada@example.com";
  const person = { at: "in", provider: "Example ID", email, name: "Ada" } as const;
  const kept = () => JSON.parse(server.kept.get("singletree.kept") ?? "null") as unknown;

  beforeEach(() => {
    server.kept.clear();
    useApp.setState({ signIn: person, keyRefused: false });
  });

  it("is sent to the sign-in screen by a refused request, with nothing of theirs left", async () => {
    useApp.setState({ sessions: [record("ses_1")] });
    server.answers.set("GET /v1/sessions", () => refusal(401, "unauthorized"));
    await app().refreshSessions();
    expect(app().signIn).toEqual({
      at: "out",
      provider: "Example ID",
      why: "Your sign-in has ended. Sign in again to go on where you were.",
    });
    expect(app()).toMatchObject({ keyRefused: false, sessions: [], open: null });
  });

  it("keeps a message the server refused, for the box it was sent from", async () => {
    server.answers.set("POST /v1/sessions/ses_1/messages", () => refusal(401, "unauthorized"));
    app().send("do not lose this", "after_turn");
    await vi.waitFor(() => expect(app().signIn.at).toBe("out"));
    expect(kept()).toEqual({ hash: "#/s/ses_1", text: "do not lose this" });
  });

  it("has nothing asked for while the sign-in screen is shown", async () => {
    server.answers.set("GET /v1/sessions", () => refusal(401, "unauthorized"));
    await app().refreshSessions();
    server.requests.length = 0;
    app().navigate({ view: "session", id: "ses_2" });
    expect(app().open).toBeNull();
    expect(server.requests).toEqual([]);
  });
});

const queued: Delta = { type: "delta", kind: "status", call_id: "c1", text: "queued", ahead: 2 };
const wrote = (text: string): Delta => ({ type: "delta", kind: "text", call_id: "c1", text });

describe("the status of a session in the list", () => {
  const running: SessionRecord = { ...record("ses_1"), status: "running" };
  const status = (transcript: ReturnType<typeof foldEvents>) => {
    const { open } = app();
    if (!open) throw new Error("no session is open");
    return liveStatus(running, { ...open, transcript });
  };

  it("is “queued” while the open session's model call waits for a slot", () => {
    const waiting = applyDeltas(foldEvents(calling), [queued]);
    expect(status(waiting)).toBe("queued");
    expect(status(applyDeltas(waiting, [{ ...queued, text: "started" }]))).toBe("running");
    expect(status(applyDeltas(waiting, [wrote("Hi")]))).toBe("running");
  });

  it("is “queued” after the model server's queue was full, until the harness calls again", () => {
    const bodies = [...calling.map((event) => event.data), ev.modelFailed("c1", "queue_full")];
    const refused = foldEvents(log(...bodies));
    expect(status(refused)).toBe("queued");
    const again = applyEvents(refused, log(...bodies, ev.modelRequested("c2", "r1", 1)));
    expect(status(again)).toBe("running");
  });

  it("is “queued” while the run waits for a model server that is away", () => {
    const bodies = [...calling.map((event) => event.data), ev.modelFailed("c1", "connection")];
    expect(status(foldEvents(log(...bodies)))).toBe("queued");
  });

  it("is the server's for a session that is not the open one, or not read yet", () => {
    expect(liveStatus(running, null)).toBe("running");
    expect(liveStatus({ ...running, id: "ses_2" }, app().open)).toBe("running");
    expect(liveStatus({ ...running, status: "queued" }, app().open)).toBe("queued");
  });
});

describe("a stream that comes back in a tab that is out of sight", () => {
  /**
   * The transcript once such a tab is looked at again. A browser runs no animation frame in it,
   * so nothing that arrives is applied: neither `before` the connection dropped nor `after`.
   */
  async function lookedAt(before: Delta[], after: Delta[]) {
    const frames: (() => void)[] = [];
    vi.stubGlobal("requestAnimationFrame", (frame: () => void) => frames.push(frame));
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
    const encoder = new TextEncoder();
    const events = calling.map((event) => `event: event\ndata: ${JSON.stringify(event)}\n\n`);
    const deltas = (list: Delta[]) =>
      list.map((delta) => `event: delta\ndata: ${JSON.stringify(delta)}\n\n`);
    let connections = 0;
    server.answers.set("GET /v1/sessions/ses_9/stream", () => {
      connections += 1;
      const first = connections === 1;
      const frame = first
        ? [...events, ...deltas(before), "retry: 0\n\n"].join("")
        : deltas(after).join("");
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => {
          controller.enqueue(encoder.encode(frame));
          if (first) controller.close();
        },
      });
      return new Response(body, { status: 200 });
    });
    app().navigate({ view: "session", id: "ses_9" });
    await vi.waitFor(() => {
      expect(connections).toBe(2);
      expect(app().open?.stream.phase).toBe("open");
    });
    return () => {
      for (const frame of frames.splice(0)) frame();
      const transcript = app().open?.transcript;
      const step = transcript?.items.at(-1);
      if (!transcript || step?.kind !== "step") throw new Error("the log has not been applied");
      return { text: step.text, wait: slotWait(transcript) };
    };
  }

  it("does not show the live output twice", async () => {
    const look = await lookedAt([wrote("Hel")], [wrote("Hello")]);
    await vi.waitFor(() => expect(look()).toEqual({ text: "Hello", wait: null }));
  });

  it("does not go on waiting for a slot that the model call got meanwhile", async () => {
    const look = await lookedAt([queued], []);
    expect(look()).toEqual({ text: "", wait: null });
  });

  it("goes on waiting when the server says that the call still does", async () => {
    const look = await lookedAt([queued], [queued]);
    await vi.waitFor(() => expect(look()).toEqual({ text: "", wait: 2 }));
  });
});
