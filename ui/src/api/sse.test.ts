import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createFrameParser, openEventStream, type StreamState } from "./sse";
import type { Delta, SessionEvent } from "./types";

const eventFrame = (seq: number) =>
  `id: ${seq}\nevent: event\ndata: ${JSON.stringify({ session_id: "s", seq, ts: "", data: { type: "run.started", run_id: `r${seq}` } })}\n\n`;
const deltaFrame = (text: string) =>
  `event: delta\ndata: ${JSON.stringify({ type: "delta", kind: "text", call_id: "c1", text })}\n\n`;

describe("frame parser", () => {
  const collect = () => {
    const frames: { id: string | null; event: string; data: string }[] = [];
    return { frames, feed: createFrameParser((frame) => frames.push(frame)) };
  };

  it("reads id, event and data", () => {
    const { frames, feed } = collect();
    feed('id: 7\nevent: event\ndata: {"a":1}\n\n');
    expect(frames).toEqual([{ id: "7", event: "event", data: '{"a":1}' }]);
  });

  it("joins frames split across chunks at any byte", () => {
    const text = `${eventFrame(1)}: ping\n\n${deltaFrame("hi")}${eventFrame(2)}`;
    for (let cut = 1; cut < text.length; cut += 1) {
      const { frames, feed } = collect();
      feed(text.slice(0, cut));
      feed(text.slice(cut));
      expect(frames.map((f) => f.event)).toEqual(["event", "delta", "event"]);
      expect(frames[1]?.id).toBeNull();
    }
  });

  it("skips comments, accepts CRLF and joins multi-line data", () => {
    const { frames, feed } = collect();
    feed(": ping\r\n\r\nevent: delta\r\ndata: one\r\ndata: two\r\n\r\n");
    expect(frames).toEqual([{ id: null, event: "delta", data: "one\ntwo" }]);
  });

  it("reports a retry field, which carries no data and makes no frame", () => {
    const frames: unknown[] = [];
    const delays: number[] = [];
    const feed = createFrameParser(
      (frame) => frames.push(frame),
      (ms) => delays.push(ms),
    );
    feed("retry: 2500\n\nretry: soon\n\n");
    expect(delays).toEqual([2500]);
    expect(frames).toEqual([]);
  });

  it("does not carry an id over to the next frame", () => {
    const { frames, feed } = collect();
    feed(`${eventFrame(3)}${deltaFrame("x")}`);
    expect(frames.map((f) => f.id)).toEqual(["3", null]);
  });
});

/** A fake server: each call to fetch gets the next scripted response. */
function fakeServer() {
  const encoder = new TextEncoder();
  const requests: { url: string; headers: Record<string, string> }[] = [];
  const controllers: ReadableStreamDefaultController<Uint8Array>[] = [];
  const queue: (() => Response | Promise<Response>)[] = [];

  const stream = () =>
    new Response(new ReadableStream<Uint8Array>({ start: (c) => void controllers.push(c) }), {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });

  const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    requests.push({
      url: String(input),
      headers: { ...(init?.headers as Record<string, string>) },
    });
    const next = queue.shift() ?? stream;
    const response = await next();
    init?.signal?.addEventListener("abort", () => {
      try {
        controllers.at(-1)?.error(new DOMException("aborted", "AbortError"));
      } catch {
        // The stream had already ended.
      }
    });
    return response;
  }) as typeof fetch;

  return {
    fetchImpl,
    requests,
    queue,
    send: (text: string) => controllers.at(-1)?.enqueue(encoder.encode(text)),
    drop: () => controllers.at(-1)?.close(),
  };
}

describe("event stream", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  const open = (server: ReturnType<typeof fakeServer>, afterSeq = 0) => {
    const events: SessionEvent[] = [];
    const deltas: Delta[] = [];
    const states: StreamState[] = [];
    const handle = openEventStream({
      url: "http://srv/v1/sessions/s/stream",
      headers: () => ({ Authorization: "Bearer k" }),
      afterSeq,
      onEvent: (event) => events.push(event),
      onDelta: (delta) => deltas.push(delta),
      onState: (state) => states.push(state),
      fetchImpl: server.fetchImpl,
      idleTimeoutMs: 1000,
      backoffMs: () => 50,
    });
    return { events, deltas, states, handle, phases: () => states.map((s) => s.phase) };
  };

  const settle = () => vi.advanceTimersByTimeAsync(0);

  it("connects from the given seq with the key and passes events and deltas on", async () => {
    const server = fakeServer();
    const client = open(server, 4);
    await settle();
    expect(server.requests[0]?.url).toBe("http://srv/v1/sessions/s/stream?after=4");
    expect(server.requests[0]?.headers).toMatchObject({ Authorization: "Bearer k" });

    server.send(eventFrame(5) + deltaFrame("Hel") + deltaFrame("lo"));
    await settle();
    expect(client.events.map((e) => e.seq)).toEqual([5]);
    expect(client.deltas.map((d) => d.text)).toEqual(["Hel", "lo"]);
    expect(client.phases()).toEqual(["connecting", "open"]);
    client.handle.close();
  });

  it("reconnects after a drop from the last event it passed on", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    server.send(eventFrame(1) + eventFrame(2));
    await settle();
    server.drop();
    await settle();
    expect(client.states.at(-1)).toMatchObject({ phase: "reconnecting", attempt: 1 });

    await vi.advanceTimersByTimeAsync(50);
    expect(server.requests[1]?.url).toContain("after=2");
    server.send(eventFrame(3));
    await settle();
    expect(client.events.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(client.phases()).toEqual(["connecting", "open", "reconnecting", "open"]);
    client.handle.close();
  });

  it("does not move its cursor backwards when the server repeats an event", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    server.send(eventFrame(1) + eventFrame(2) + eventFrame(1));
    await settle();
    server.drop();
    await vi.advanceTimersByTimeAsync(50);
    expect(server.requests[1]?.url).toContain("after=2");
    client.handle.close();
  });

  it("keeps retrying with a growing attempt count while the server is down", async () => {
    const server = fakeServer();
    server.queue.push(
      () => Promise.reject(new TypeError("fetch failed")),
      () => new Response("", { status: 503 }),
    );
    const client = open(server);
    await settle();
    expect(client.states.at(-1)).toMatchObject({ phase: "reconnecting", attempt: 1 });
    await vi.advanceTimersByTimeAsync(50);
    expect(client.states.at(-1)).toMatchObject({ phase: "reconnecting", attempt: 2 });
    await vi.advanceTimersByTimeAsync(50);
    expect(client.states.at(-1)).toMatchObject({ phase: "open", attempt: 0 });
    client.handle.close();
  });

  it("stops for good when the key is refused or the session is gone", async () => {
    for (const status of [401, 404]) {
      const server = fakeServer();
      server.queue.push(() => new Response("", { status }));
      const client = open(server);
      await settle();
      expect(client.states.at(-1)?.phase).toBe("failed");
      await vi.advanceTimersByTimeAsync(5000);
      expect(server.requests).toHaveLength(1);
    }
  });

  it("reconnects when the server stops sending anything, pings included", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    server.send(": ping\n\n");
    await vi.advanceTimersByTimeAsync(900);
    expect(client.phases()).toEqual(["connecting", "open"]);
    await vi.advanceTimersByTimeAsync(120);
    expect(client.states.at(-1)).toMatchObject({
      phase: "reconnecting",
      reason: "The server went quiet.",
    });
    await vi.advanceTimersByTimeAsync(50);
    expect(server.requests).toHaveLength(2);
    client.handle.close();
  });

  it("gives up on a stream that keeps sending frames it cannot read", async () => {
    const server = fakeServer();
    const client = open(server);
    const reason = "The server sent data that could not be read.";
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await settle();
      server.send("event: event\ndata: {not json\n\n");
      await settle();
      if (attempt < 3) {
        expect(client.states.at(-1)).toMatchObject({ phase: "reconnecting", reason });
        await vi.advanceTimersByTimeAsync(50);
      }
    }
    expect(client.states.at(-1)).toMatchObject({ phase: "failed", reason });
    await vi.advanceTimersByTimeAsync(5000);
    expect(server.requests).toHaveLength(3);
    expect(client.events).toEqual([]);
  });

  it("stays away for as long as the stream's retry field asks, and says the server is busy", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    server.send(`${eventFrame(1)}retry: 700\n\n`);
    await settle();
    server.drop();
    await settle();
    expect(client.states.at(-1)).toMatchObject({
      phase: "reconnecting",
      reason: "The server is busy.",
    });

    await vi.advanceTimersByTimeAsync(650);
    expect(server.requests).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(100);
    expect(server.requests[1]?.url).toContain("after=1");
    expect(client.states.at(-1)).toMatchObject({ phase: "open" });
    client.handle.close();
  });

  it("waits for Retry-After when the server is too busy to open the stream", async () => {
    const server = fakeServer();
    server.queue.push(() => new Response("", { status: 503, headers: { "Retry-After": "2" } }));
    const client = open(server);
    await settle();
    expect(client.states.at(-1)).toMatchObject({
      phase: "reconnecting",
      reason: "The server is busy.",
    });
    await vi.advanceTimersByTimeAsync(1900);
    expect(server.requests).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(200);
    expect(client.states.at(-1)).toMatchObject({ phase: "open" });
    client.handle.close();
  });

  const refusal = (status: number, kind: string, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify({ error: { kind, message: "the server's own words" } }), {
      status,
      headers,
    });

  it("says why the server will not open the stream, for the refusals it names", async () => {
    const refusals = [
      { status: 403, kind: "cross_origin", reason: /only from its own pages/ },
      { status: 421, kind: "host_not_allowed", reason: /does not answer to this host name/ },
      { status: 403, kind: "forbidden", reason: /^The server rejected the stream request\.$/ },
    ];
    for (const { status, kind, reason } of refusals) {
      const server = fakeServer();
      server.queue.push(() => refusal(status, kind));
      const client = open(server);
      await settle();
      expect(client.states.at(-1)).toMatchObject({ phase: "failed" });
      expect(client.states.at(-1)?.reason).toMatch(reason);
      await vi.advanceTimersByTimeAsync(5000);
      expect(server.requests).toHaveLength(1);
    }
  });

  it("names the limit on open streams and comes back once there is room", async () => {
    const server = fakeServer();
    server.queue.push(() => refusal(429, "too_many_streams", { "Retry-After": "2" }));
    const client = open(server);
    await settle();
    expect(client.states.at(-1)).toMatchObject({
      phase: "reconnecting",
      reason:
        "The server has as many of your sessions open as it allows at once. Close a tab that shows one.",
    });
    await vi.advanceTimersByTimeAsync(2000);
    expect(client.states.at(-1)).toMatchObject({ phase: "open" });
    client.handle.close();
  });

  it("calls a busy sandbox busy, like a busy server", async () => {
    const server = fakeServer();
    server.queue.push(() => refusal(503, "sandbox_busy", { "Retry-After": "1" }));
    const client = open(server);
    await settle();
    expect(client.states.at(-1)).toMatchObject({
      phase: "reconnecting",
      reason: "The server is busy.",
    });
    client.handle.close();
  });

  it("stops for good when the server refuses the key, however it says so", async () => {
    const refused = { phase: "failed", cause: "refused" };
    for (const [status, kind] of [
      [401, "unauthorized"],
      [429, "auth_rate_limited"],
    ] as const) {
      const server = fakeServer();
      server.queue.push(() => refusal(status, kind, { "Retry-After": "2" }));
      const client = open(server);
      await settle();
      expect(client.states.at(-1)).toMatchObject(refused);
      await vi.advanceTimersByTimeAsync(5000);
      expect(server.requests).toHaveLength(1);
    }
  });

  it("stops for good when an open stream ends with the error frame of a revoked key", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    server.send(
      `${eventFrame(1)}event: error\ndata: {"error":{"kind":"unauthorized","message":"send a valid API key"}}\n\n`,
    );
    await settle();
    expect(client.events.map((event) => event.seq)).toEqual([1]);
    expect(client.states.at(-1)).toMatchObject({
      phase: "failed",
      cause: "refused",
      reason: "The server refused the API key. Check it in Connection.",
    });
    await vi.advanceTimersByTimeAsync(5000);
    expect(server.requests).toHaveLength(1);
  });

  it("says a session is gone when the server no longer has it", async () => {
    const server = fakeServer();
    server.queue.push(() => refusal(404, "not_found"));
    const client = open(server);
    await settle();
    expect(client.states.at(-1)).toMatchObject({
      phase: "failed",
      cause: "gone",
      reason: "This session no longer exists on the server.",
    });
  });

  it("makes no further requests after close", async () => {
    const server = fakeServer();
    const client = open(server);
    await settle();
    client.handle.close();
    await vi.advanceTimersByTimeAsync(5000);
    expect(server.requests).toHaveLength(1);
    expect(client.states.at(-1)?.phase).toBe("closed");
  });
});
