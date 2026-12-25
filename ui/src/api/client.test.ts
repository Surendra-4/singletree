import { describe, expect, it } from "vitest";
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
  return { api: createApi(() => ({ baseUrl: "http://srv/", apiKey: "k1" }), fetchImpl), requests };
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
    const api = createApi(() => ({ baseUrl: "", apiKey: "" }), (async (
      _input: RequestInfo | URL,
      init?: RequestInit,
    ) => {
      requests.push(init?.headers as Record<string, string>);
      return json(200, {});
    }) as typeof fetch);
    await api.meta();
    expect(requests[0]).toEqual({});
  });

  it("returns a file's bytes as they are", async () => {
    const { api } = client(() => new Response(new Uint8Array([0, 255, 10])));
    expect([...(await api.fileContent("s", "a.bin", "snap"))]).toEqual([0, 255, 10]);
  });
});

describe("failures, in words for the user", () => {
  it("uses the server's own message", async () => {
    const { api } = client(() =>
      json(409, { error: { kind: "not_pending", message: "call c1 is not waiting for approval" } }),
    );
    expect(await failure(() => api.cancel("s"))).toBe("call c1 is not waiting for approval");
  });

  it("points at the connection settings when the key is refused", async () => {
    const { api } = client(() =>
      json(401, { error: { kind: "unauthorized", message: "send a key" } }),
    );
    expect(await failure(() => api.meta())).toBe(
      "The server refused the API key. Check it in Connection.",
    );
  });

  it("passes on how long the server asked to wait", async () => {
    const { api } = client(() =>
      json(
        429,
        { error: { kind: "too_many_active_sessions", message: "8 sessions are already working" } },
        { "Retry-After": "5" },
      ),
    );
    expect(await failure(() => api.meta())).toBe(
      "8 sessions are already working Try again in 5 s.",
    );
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
