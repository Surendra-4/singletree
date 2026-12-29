import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApi, describeError } from "./client";

/** An API client whose fetch is `respond`, with every request it made. */
function client(respond: () => Response | Promise<Response>) {
  const requests: {
    url: string;
    method?: string;
    headers: Record<string, string>;
    body?: string;
  }[] = [];
  const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    requests.push({
      url: String(input),
      method: init?.method,
      headers: init?.headers as Record<string, string>,
      body: init?.body as string | undefined,
    });
    return respond();
  }) as typeof fetch;
  // Waits are recorded, not sat through.
  const waits: number[] = [];
  const busy: boolean[] = [];
  const api = createApi(() => ({ baseUrl: "http://srv/", apiKey: "k1" }), {
    fetchImpl,
    sleep: async (ms) => void waits.push(ms),
    onBusy: (waiting) => void busy.push(waiting),
  });
  return { api, requests, waits, busy };
}

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers });

const failure = async (run: () => Promise<unknown>): Promise<string> => {
  try {
    await run();
  } catch (error) {
    return describeError(error);
  }
  throw new Error("the call did not fail");
};

describe("requests", () => {
  it("sends the key, the query and a JSON body to the configured server", async () => {
    const { api, requests } = client(() => json(200, { sessions: [], next_before: null }));
    await api.listSessions("ses_9");
    expect(requests[0]).toMatchObject({
      url: "http://srv/v1/sessions?limit=100&before=ses_9",
      method: "GET",
      headers: { Authorization: "Bearer k1" },
    });

    await api.approve("ses 1", { call_id: "c1", decision: "allow", scope: "session" });
    expect(requests[1]).toMatchObject({
      url: "http://srv/v1/sessions/ses%201/approvals",
      method: "POST",
      headers: { Authorization: "Bearer k1", "Content-Type": "application/json" },
      body: '{"call_id":"c1","decision":"allow","scope":"session"}',
    });
  });

  it("sends no Authorization header when there is no key", async () => {
    const requests: Record<string, string>[] = [];
    const fetchImpl = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      requests.push(init?.headers as Record<string, string>);
      return json(200, {});
    }) as typeof fetch;
    const api = createApi(() => ({ baseUrl: "", apiKey: "" }), { fetchImpl });
    await api.meta();
    expect(requests[0]).toEqual({});
  });

  it("says whether a note that was added is new or was kept already", async () => {
    let status = 201;
    const { api, requests } = client(() => json(status, { id: "note_1", text: "Tabs." }));
    expect(await api.addMemory("Tabs.")).toMatchObject({ kept: false, note: { id: "note_1" } });
    status = 200;
    expect(await api.addMemory("Tabs.")).toMatchObject({ kept: true });
    expect(requests[0]).toMatchObject({
      url: "http://srv/v1/memories",
      method: "POST",
      body: '{"text":"Tabs."}',
    });
  });

  it("reads notes a page at a time and deletes one or all of them", async () => {
    const { api, requests } = client(() => json(200, { memories: [], next_before: null }));
    await api.memories(50, "note_2");
    await api.deleteMemory("note_1");
    await api.deleteMemories();
    expect(requests.map(({ method, url }) => `${method} ${url}`)).toEqual([
      "GET http://srv/v1/memories?limit=50&before=note_2",
      "DELETE http://srv/v1/memories/note_1",
      "DELETE http://srv/v1/memories",
    ]);
  });

  it("returns a file's bytes as they are", async () => {
    const { api } = client(() => new Response(new Uint8Array([0, 255, 10])));
    expect([...(await api.fileContent("s", "a.bin", "snap"))]).toEqual([0, 255, 10]);
  });
});

describe("failures, in words for the user", () => {
  it("uses the server's own message, as a sentence", async () => {
    const { api } = client(() =>
      json(409, { error: { kind: "conflict", message: "the session kept changing; try again" } }),
    );
    expect(await failure(() => api.cancel("s"))).toBe("The session kept changing; try again.");
  });

  it("says how many completion checks a message may bring without naming the field", async () => {
    const message = "body.checks: 9 checks are over this server's limit of 8";
    const { api } = client(() => json(422, { error: { kind: "invalid_request", message } }));
    expect(await failure(() => api.cancel("s"))).toBe(
      "9 checks are over this server's limit of 8.",
    );
  });

  it("words the server's refusals about notes and tools without naming fields", async () => {
    const refusals: [status: number, kind: string, message: string, sentence: string][] = [
      [
        413,
        "note_too_large",
        "the note has 412 characters; the limit is 400",
        "The note has 412 characters; the limit is 400.",
      ],
      [422, "invalid_request", "text: the note is empty", "The note is empty."],
      [
        409,
        "memory_off",
        "memory is off on this server, so it takes no notes",
        "Memory is off on this server, so it takes no new notes.",
      ],
      [
        429,
        "too_many_notes",
        "this tenant already keeps 200 notes; delete one to make room",
        "The server keeps as many notes for you as it allows. Delete one, then add this one again.",
      ],
      [
        422,
        "invalid_request",
        "config.features.memory: memory is off on this server",
        "Memory is off on this server.",
      ],
    ];
    for (const [status, kind, message, sentence] of refusals) {
      const { api, requests } = client(() =>
        json(status, { error: { kind, message } }, { "Retry-After": "60" }),
      );
      expect(await failure(() => api.addMemory("x"))).toBe(sentence);
      // No wait makes room among the notes, so none of these is asked for again.
      expect(requests).toHaveLength(1);
    }
  });

  it("points at the connection settings when the key is refused, and says so once", async () => {
    const refusals: [status: number, kind: string][] = [
      [401, "unauthorized"],
      // What a client stuck on a bad key is told after many requests: waiting does not help.
      [429, "auth_rate_limited"],
    ];
    for (const [status, kind] of refusals) {
      let refused = 0;
      const requests: unknown[] = [];
      const fetchImpl = (async (input: RequestInfo | URL) => {
        requests.push(input);
        return json(status, { error: { kind, message: "no key" } }, { "Retry-After": "9" });
      }) as typeof fetch;
      const api = createApi(() => ({ baseUrl: "", apiKey: "k" }), {
        fetchImpl,
        onRefused: () => {
          refused += 1;
        },
      });
      expect(await failure(() => api.meta())).toBe(
        "The server refused the API key. Check it in Connection.",
      );
      expect(requests).toHaveLength(1);
      expect(refused).toBe(1);
    }
  });

  it("passes on how long the server asked to wait, once its own retries are used up", async () => {
    const { api, requests, waits } = client(() =>
      json(
        429,
        { error: { kind: "too_many_active_sessions", message: "8 sessions are already working" } },
        { "Retry-After": "5" },
      ),
    );
    expect(await failure(() => api.meta())).toBe(
      "As many of your sessions are working as the server allows at once. This one can start when another finishes. Try again in 5 s.",
    );
    expect(requests).toHaveLength(4);
    expect(waits).toEqual([5000, 5000, 5000]);
  });

  it("has its own sentence for each failure the server names", async () => {
    const named: [status: number, kind: string, sentence: string][] = [
      [
        409,
        "session_full",
        "This session's log has reached the server's limit on events, so it takes no more messages. Start a new session to go on.",
      ],
      [
        429,
        "too_many_sessions",
        "The server keeps as many sessions for you as it allows. Delete one you no longer need, then try again.",
      ],
      [
        429,
        "too_many_streams",
        "The server has as many of your sessions open as it allows at once. Close a tab that shows one.",
      ],
      [
        503,
        "sandbox_busy",
        "The server is running as many sandboxes as it may at once, so it cannot read this session's files right now. Try again in 3 s.",
      ],
      [503, "overloaded", "The server is busy. Try again in 3 s."],
      [429, "rate_limited", "Requests are coming faster than the server allows. Try again in 3 s."],
      [
        421,
        "host_not_allowed",
        "The server does not answer to this host name. Use one of its own addresses, or add this name to its allowed_hosts.",
      ],
      [
        403,
        "cross_origin",
        "This server asks for no key, so it takes requests only from its own pages. Open the interface at the server's own address, or add this page's origin to its cors_origins.",
      ],
      [
        409,
        "workspace_not_recorded",
        "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.",
      ],
      [409, "not_pending", "That call is no longer waiting for approval."],
    ];
    for (const [status, kind, sentence] of named) {
      const { api } = client(() =>
        json(
          status,
          { error: { kind, message: "the server's own words" } },
          { "Retry-After": "3" },
        ),
      );
      expect(await failure(() => api.fork("s", 3))).toBe(sentence);
    }
  });

  it("says to a sign-in's cookie what it was refused for, not what a keyless server would", async () => {
    const said =
      "a request signed in by cookie may only change something from this deployment's own pages";
    const { api } = client(() => json(403, { error: { kind: "cross_origin", message: said } }));
    expect(await failure(() => api.fork("s", 3))).toBe(
      "You are signed in, and the server takes changes only from pages at the address it is set up for. Open the interface there.",
    );
  });

  it("does not ask again for a limit that only the user can lift", async () => {
    const { api, requests, busy } = client(() =>
      json(
        429,
        { error: { kind: "too_many_sessions", message: "50 sessions" } },
        { "Retry-After": "5" },
      ),
    );
    await failure(() => api.listSessions());
    expect(requests).toHaveLength(1);
    expect(busy).toEqual([]);
  });

  it("says at once that the quota of the day is used, in the server's own words", async () => {
    const used =
      "this tenant has used 5,000 tokens today and may use 5,000 a day; it can send messages again from 2026-12-27 00:00 UTC";
    const { api, requests, busy } = client(() =>
      json(429, { error: { kind: "daily_quota_used", message: used } }, { "Retry-After": "9000" }),
    );
    const message = { text: "hi", message_id: "m1", delivery: "after_turn" as const };
    expect(await failure(() => api.postMessage("s", message))).toBe(`T${used.slice(1)}.`);
    expect(requests).toHaveLength(1);
    expect(busy).toEqual([]);
  });

  it("falls back to the status when the body is not the API's error format", async () => {
    const { api } = client(() => new Response("<html>Bad Gateway</html>", { status: 502 }));
    expect(await failure(() => api.meta())).toBe("The server answered 502.");
  });

  it("says the server could not be reached only when fetch itself failed", async () => {
    const { api } = client(() => Promise.reject(new TypeError("fetch failed")));
    expect(await failure(() => api.meta())).toBe(
      "Could not reach the server. Check the URL in Connection.",
    );
    expect(describeError(new TypeError("x is not a function"))).toBe("x is not a function");
  });
});

describe("a busy server", () => {
  const overloaded = () =>
    json(
      503,
      { error: { kind: "overloaded", message: "the server is overloaded" } },
      { "Retry-After": "2" },
    );

  /** Answers from a list, one per request; the last one repeats. */
  const answers = (...list: (() => Response)[]) => {
    let at = 0;
    return () => {
      const next = list[Math.min(at, list.length - 1)];
      at += 1;
      if (!next) throw new Error("no answer scripted");
      return next();
    };
  };

  it("waits as long as the server asks and tries a read again, quietly", async () => {
    const { api, requests, waits, busy } = client(
      answers(overloaded, overloaded, () => json(200, { sessions: [], next_before: null })),
    );
    expect(await api.listSessions()).toEqual({ sessions: [], next_before: null });
    expect(requests).toHaveLength(3);
    expect(waits).toEqual([2000, 2000]);
    expect(busy).toEqual([true, false]);
  });

  it("tries a message again, because its id makes a repeat safe", async () => {
    const { api, requests } = client(
      answers(overloaded, () => json(202, { message_id: "m1", seq: 7 })),
    );
    const message = { text: "hi", message_id: "m1", delivery: "after_turn" as const };
    expect(await api.postMessage("s", message)).toEqual({ message_id: "m1", seq: 7 });
    expect(requests.map((r) => r.body)).toEqual([JSON.stringify(message), JSON.stringify(message)]);
  });

  it("does not repeat a write that is not safe to repeat", async () => {
    const { api, requests, busy } = client(overloaded);
    expect(await failure(() => api.fork("s", 3))).toBe("The server is busy. Try again in 2 s.");
    expect(requests).toHaveLength(1);
    expect(busy).toEqual([]);
  });

  it("stops after three more tries and reports it", async () => {
    const { api, requests, busy } = client(overloaded);
    expect(await failure(() => api.meta())).toBe("The server is busy. Try again in 2 s.");
    expect(requests).toHaveLength(4);
    expect(busy).toEqual([true, false]);
  });

  it("waits for a busy sandbox the same way", async () => {
    const { api, requests, waits } = client(
      answers(
        () => json(503, { error: { kind: "sandbox_busy", message: "" } }, { "Retry-After": "1" }),
        () => json(200, { entries: [] }),
      ),
    );
    expect(await api.listFiles("s")).toEqual({ entries: [] });
    expect(requests).toHaveLength(2);
    expect(waits).toEqual([1000]);
  });

  it("does not treat another 503 as busy", async () => {
    const { api, requests } = client(() =>
      json(503, {
        error: { kind: "sandbox_unavailable", message: "the sandbox is not available" },
      }),
    );
    expect(await failure(() => api.listFiles("s"))).toBe("The sandbox is not available.");
    expect(requests).toHaveLength(1);
  });
});

describe("a request that is given up", () => {
  /** An API client whose server takes every request and answers none, as `fetch` reports that. */
  const silent = () => {
    const signals: AbortSignal[] = [];
    const fetchImpl = ((_input: RequestInfo | URL, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        const { signal } = init ?? {};
        if (!signal) return;
        signals.push(signal);
        signal.addEventListener("abort", () => reject(signal.reason));
      })) as typeof fetch;
    return { api: createApi(() => ({ baseUrl: "", apiKey: "" }), { fetchImpl }), signals };
  };

  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it("is stopped by its caller, who gets the abort as it is", async () => {
    const { api, signals } = silent();
    const stop = new AbortController();
    const pending = api.diff("s", "snap_2", "snap_1", stop.signal);
    stop.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(signals.map((signal) => signal.aborted)).toEqual([true]);
  });

  it("ends after 30 seconds without an answer, in words that say so", async () => {
    for (const ask of ["read", "write"] as const) {
      const { api, signals } = silent();
      const said = failure(() => (ask === "read" ? api.meta() : api.cancel("s")));
      await vi.advanceTimersByTimeAsync(29_000);
      expect(signals[0]?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(1_000);
      expect(await said).toBe(
        "The server did not answer within 30 seconds. It may be busy, or the network slow.",
      );
    }
  });

  it("is not given up any more once the answer has begun", async () => {
    const signals: (AbortSignal | null | undefined)[] = [];
    const fetchImpl = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      signals.push(init?.signal);
      return new Response("a large file");
    }) as typeof fetch;
    const api = createApi(() => ({ baseUrl: "", apiKey: "" }), { fetchImpl });
    await api.fileContent("s", "big.log");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(signals[0]?.aborted).toBe(false);
  });
});
