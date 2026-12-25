// The session stream: `GET /v1/sessions/{id}/stream` read with fetch, because the browser's
// EventSource cannot send the Authorization header.
//
// Durable events carry `id: <seq>`; the client remembers the highest seq it has passed on and
// reconnects with `?after=<seq>`, so a dropped connection never loses or repeats an event. Live
// deltas carry no id and are simply passed through.

import { errorOf } from "./client";
import type { Delta, SessionEvent } from "./types";

type StreamPhase = "connecting" | "open" | "reconnecting" | "failed" | "closed";

export interface StreamState {
  phase: StreamPhase;
  /** Consecutive failed attempts since the stream was last open. */
  attempt: number;
  /** Why the stream is reconnecting or failed, in words for the user. */
  reason: string | null;
  /** Reconnecting because the server said it is busy and when to come back: not a fault. */
  busy?: boolean;
}

export interface StreamOptions {
  url: string;
  headers: () => Record<string, string>;
  afterSeq: number;
  onEvent: (event: SessionEvent) => void;
  onDelta: (delta: Delta) => void;
  /** Called on every state change; `open` fires once per successful connection. */
  onState: (state: StreamState) => void;
  fetchImpl?: typeof fetch;
  /** Milliseconds without any byte (the server pings every 15 s) before the link is presumed dead. */
  idleTimeoutMs?: number;
  /** Delay before reconnect attempt `n` (1-based). */
  backoffMs?: (attempt: number) => number;
}

export interface StreamHandle {
  close: () => void;
}

interface Frame {
  id: string | null;
  event: string;
  data: string;
}

/**
 * Incremental parser for the text/event-stream format. Feed it chunks as they arrive.
 * `onRetry` gets the delay of a `retry:` field, in milliseconds.
 */
export function createFrameParser(
  onFrame: (frame: Frame) => void,
  onRetry?: (ms: number) => void,
): (chunk: string) => void {
  let buffer = "";
  let id: string | null = null;
  let event = "message";
  let data: string[] = [];

  const line = (text: string) => {
    if (text === "") {
      if (data.length > 0) onFrame({ id, event, data: data.join("\n") });
      id = null;
      event = "message";
      data = [];
      return;
    }
    if (text.startsWith(":")) return;
    const colon = text.indexOf(":");
    const field = colon === -1 ? text : text.slice(0, colon);
    let value = colon === -1 ? "" : text.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "id") id = value;
    else if (field === "event") event = value;
    else if (field === "data") data.push(value);
    else if (field === "retry" && /^\d+$/.test(value)) onRetry?.(Number(value));
  };

  return (chunk) => {
    buffer += chunk;
    let start = 0;
    for (;;) {
      const end = buffer.indexOf("\n", start);
      if (end === -1) break;
      const raw = buffer.slice(start, end);
      line(raw.endsWith("\r") ? raw.slice(0, -1) : raw);
      start = end + 1;
    }
    buffer = buffer.slice(start);
  };
}

const defaultBackoff = (attempt: number) =>
  Math.min(10_000, 400 * 2 ** (attempt - 1)) * (0.75 + Math.random() * 0.5);

class UnreadableFrame extends Error {}

/** How many frames that are not JSON a stream may send before the client gives up on it. */
const MAX_UNREADABLE = 3;

const BUSY = "The server is busy.";
/** The longest the client stays away because the server asked it to. */
const MAX_ASKED_WAIT_MS = 30_000;

/** HTTP statuses that will not get better by asking again. */
const FATAL = new Set([400, 401, 403, 404, 421, 422]);

export function openEventStream(options: StreamOptions): StreamHandle {
  const fetchImpl = options.fetchImpl ?? fetch;
  const idleTimeoutMs = options.idleTimeoutMs ?? 45_000;
  const backoffMs = options.backoffMs ?? defaultBackoff;

  let lastSeq = options.afterSeq;
  let closed = false;
  let attempt = 0;
  let abort: AbortController | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | undefined;

  let unreadable = 0;

  const parse = <T>(data: string): T => {
    try {
      return JSON.parse(data) as T;
    } catch {
      unreadable += 1;
      throw new UnreadableFrame();
    }
  };

  const dispatch = (frame: Frame) => {
    if (frame.event === "delta") {
      options.onDelta(parse<Delta>(frame.data));
    } else if (frame.event === "event") {
      const event = parse<SessionEvent>(frame.data);
      if (event.seq > lastSeq) lastSeq = event.seq;
      options.onEvent(event);
    }
  };

  /** Try again after the usual backoff, or after `askedMs` when the server named a delay. */
  const retry = (reason: string, askedMs: number | null = null) => {
    if (closed) return;
    attempt += 1;
    options.onState({ phase: "reconnecting", attempt, reason, busy: reason === BUSY });
    const wait = askedMs === null ? backoffMs(attempt) : Math.min(askedMs, MAX_ASKED_WAIT_MS);
    retryTimer = setTimeout(connect, wait);
  };

  async function connect(): Promise<void> {
    if (closed) return;
    const controller = new AbortController();
    abort = controller;
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    let idledOut = false;
    const armIdle = () => {
      clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        idledOut = true;
        controller.abort();
      }, idleTimeoutMs);
    };

    try {
      const url = new URL(options.url, globalThis.location?.href ?? "http://localhost");
      url.searchParams.set("after", String(lastSeq));
      const headers = { ...options.headers(), Accept: "text/event-stream" };
      armIdle();
      const response = await fetchImpl(url.toString(), { headers, signal: controller.signal });
      if (!response.ok) {
        const error = await errorOf(response);
        clearTimeout(idleTimer);
        if (closed) return;
        if (FATAL.has(response.status)) {
          closed = true;
          const reason =
            error.notice ??
            (response.status === 404
              ? "This session no longer exists on the server."
              : response.status === 400 || response.status === 422
                ? "The server rejected the stream request."
                : "The server refused the API key.");
          options.onState({ phase: "failed", attempt, reason });
          return;
        }
        if (response.status === 429 || response.status === 503) {
          // A limit that waiting does not lift is named; anything else is the server being busy.
          const reason = error.busy || error.notice === null ? BUSY : error.notice;
          retry(reason, error.retryAfter === null ? null : error.retryAfter * 1000);
        } else retry(`The server answered ${response.status}.`);
        return;
      }
      if (!response.body) {
        clearTimeout(idleTimer);
        retry(`The server answered ${response.status}.`);
        return;
      }

      attempt = 0;
      options.onState({ phase: "open", attempt: 0, reason: null });
      // A `retry:` field before the stream ends is the server asking for room.
      let askedMs: number | null = null;
      const feed = createFrameParser(dispatch, (ms) => {
        askedMs = ms;
      });
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        armIdle();
        feed(decoder.decode(value, { stream: true }));
      }
      clearTimeout(idleTimer);
      if (askedMs === null) retry("The connection closed.");
      else retry(BUSY, askedMs);
    } catch (error) {
      clearTimeout(idleTimer);
      if (closed) return;
      if (error instanceof UnreadableFrame) {
        // A frame that is not JSON is the server breaking the contract, not a flaky network:
        // the same frame comes back on every replay, so stop after a few tries.
        controller.abort();
        const reason = "The server sent data that could not be read.";
        if (unreadable < MAX_UNREADABLE) retry(reason);
        else {
          closed = true;
          options.onState({ phase: "failed", attempt, reason });
        }
      } else if (idledOut) retry("The server went quiet.");
      else
        retry(
          error instanceof Error && error.name !== "AbortError"
            ? error.message
            : "The connection dropped.",
        );
    }
  }

  options.onState({ phase: "connecting", attempt: 0, reason: null });
  void connect();

  return {
    close: () => {
      if (closed) return;
      closed = true;
      clearTimeout(retryTimer);
      abort?.abort();
      options.onState({ phase: "closed", attempt: 0, reason: null });
    },
  };
}
