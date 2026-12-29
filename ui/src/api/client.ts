// Every HTTP call the interface makes, in one module. Routes and bodies follow the "Server"
// table in docs/ARCHITECTURE.md; switching from the mock to a real server is a base-URL change.

import { sentence } from "../format";
import type {
  ApiErrorBody,
  Check,
  Delivery,
  DirEntry,
  FileChange,
  Meta,
  Note,
  PartialSessionConfig,
  SessionFamily,
  SessionRecord,
} from "./types";

export interface Connection {
  /** Origin of the server, without a trailing slash. Empty means the page's own origin. */
  baseUrl: string;
  /** Bearer key. Empty when the server runs with `auth = "none"`. */
  apiKey: string;
}

/**
 * What the interface says about a failure the server names by `kind`, where the server's own
 * message would not tell the user what to do. A kind that is not here is reported with the
 * server's message.
 */
const NOTICES: ReadonlyMap<string, string> = new Map([
  ["overloaded", "The server is busy."],
  ["rate_limited", "Requests are coming faster than the server allows."],
  [
    "sandbox_busy",
    "The server is running as many sandboxes as it may at once, so it cannot read this session's files right now.",
  ],
  [
    "too_many_active_sessions",
    "As many of your sessions are working as the server allows at once. This one can start when another finishes.",
  ],
  [
    "session_full",
    "This session's log has reached the server's limit on events, so it takes no more messages. Start a new session to go on.",
  ],
  [
    "too_many_sessions",
    "The server keeps as many sessions for you as it allows. Delete one you no longer need, then try again.",
  ],
  [
    "too_many_streams",
    "The server has as many of your sessions open as it allows at once. Close a tab that shows one.",
  ],
  [
    "host_not_allowed",
    "The server does not answer to this host name. Use one of its own addresses, or add this name to its allowed_hosts.",
  ],
  [
    "cross_origin",
    "This server asks for no key, so it takes requests only from its own pages. Open the interface at the server's own address, or add this page's origin to its cors_origins.",
  ],
  [
    "workspace_not_recorded",
    "The workspace was not recorded at that point, so a fork cannot start there. Fork from another step.",
  ],
  ["not_pending", "That call is no longer waiting for approval."],
  ["memory_off", "Memory is off on this server, so it takes no new notes."],
  [
    "too_many_notes",
    "The server keeps as many notes for you as it allows. Delete one, then add this one again.",
  ],
]);

const SIGNED_IN_ELSEWHERE =
  "You are signed in, and the server takes changes only from pages at the address it is set up for. Open the interface there.";

/** Limits that no short wait lifts: the user has to free something, or the day has to end. */
const HELD = new Set([
  "too_many_sessions",
  "too_many_streams",
  "too_many_notes",
  "daily_quota_used",
]);

export const KEY_REFUSED = "The server refused the API key. Check it in Connection.";

export class ApiError extends Error {
  readonly status: number;
  /** The server's machine-readable name for the failure, e.g. "overloaded". */
  readonly kind: string;
  /** Seconds the server asked the client to wait (429, 503), when it said. */
  readonly retryAfter: number | null;

  constructor(status: number, kind: string, message: string, retryAfter: number | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.kind = kind;
    this.retryAfter = retryAfter;
  }

  /**
   * The request carried no API key the server accepts. The server answers 401, and 429 once an
   * address has sent many such requests; a request with a valid key gets neither.
   */
  get refused(): boolean {
    return this.status === 401 || this.kind === "auth_rate_limited";
  }

  /** The server has too much to do right now and the same request can work a little later. */
  get busy(): boolean {
    if (this.refused || HELD.has(this.kind)) return false;
    if (this.status === 429) return true;
    return this.status === 503 && (this.kind === "overloaded" || this.kind === "sandbox_busy");
  }

  /** The interface's own sentence for this kind of failure, when it has one. */
  get notice(): string | null {
    // The server says the same kind to a sign-in's cookie, where the notice would be untrue.
    if (this.kind === "cross_origin" && this.message.includes("signed in by cookie")) {
      return SIGNED_IN_ELSEWHERE;
    }
    return NOTICES.get(this.kind) ?? null;
  }
}

/** The failure that a response which is not ok stands for. */
export async function errorOf(response: Response): Promise<ApiError> {
  let error: ApiErrorBody["error"] | undefined;
  try {
    error = ((await response.json()) as Partial<ApiErrorBody>).error;
  } catch {
    // Not our error body (a proxy page, an empty reply): the status has to speak for itself.
  }
  const retryAfter = Number(response.headers.get("Retry-After"));
  return new ApiError(
    response.status,
    error?.kind ?? "",
    error?.message ?? "",
    Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
  );
}

/**
 * The server writes its messages as clauses: "no session ses_1". Some name the field before they
 * say in words what is wrong with it, and only the words are kept.
 */
const ownWords = (message: string): string | null => {
  const field = /^(body\.checks|text|config\.features\.(web|memory|mcp)): /;
  const text = sentence(message.replace(field, ""));
  return text === "." ? null : text.charAt(0).toUpperCase() + text.slice(1);
};

/** A sentence for the user: what went wrong and, where the failure says so, what to do. */
export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : String(error);
  if (error.refused) return KEY_REFUSED;
  const said = error.notice ?? ownWords(error.message);
  if (error.busy) {
    const wait = error.retryAfter ? ` Try again in ${Math.ceil(error.retryAfter)} s.` : "";
    return `${said ?? "The server is busy."}${wait}`;
  }
  return said ?? `The server answered ${error.status}.`;
}

export interface MessageInput {
  text: string;
  message_id: string;
  delivery: Delivery;
  checks?: Check[];
}

export interface ApprovalInput {
  call_id: string;
  decision: "allow" | "deny";
  scope: "once" | "session";
}

export type Api = ReturnType<typeof createApi>;

export interface ApiOptions {
  fetchImpl?: typeof fetch;
  /** Called with true while a request waits to be tried again on a busy server, then false. */
  onBusy?: (waiting: boolean) => void;
  /** Called when the server refuses the API key of a request. */
  onRefused?: () => void;
  sleep?: (ms: number) => Promise<void>;
}

/** How often a request the server was too busy for is tried again before the error is shown. */
const BUSY_RETRIES = 3;
/** The longest a single wait may be, whatever the server asks for. */
const MAX_WAIT_S = 30;
/** How long the server has to begin its answer. The stream has a limit of its own: see sse.ts. */
const ANSWER_WITHIN_S = 30;

export function createApi(connection: () => Connection, options: ApiOptions = {}) {
  const fetchImpl = options.fetchImpl ?? fetch;
  const sleep =
    options.sleep ?? ((ms: number) => new Promise<void>((done) => setTimeout(done, ms)));

  const url = (path: string, query?: Record<string, string | number | undefined>) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(query ?? {})) {
      if (value !== undefined) search.set(key, String(value));
    }
    const tail = search.size > 0 ? `?${search}` : "";
    return `${connection().baseUrl.replace(/\/+$/, "")}${path}${tail}`;
  };

  const authHeaders = (): Record<string, string> => {
    const key = connection().apiKey;
    return key ? { Authorization: `Bearer ${key}` } : {};
  };

  async function attempt(
    method: string,
    target: string,
    body: unknown,
    signal: AbortSignal | undefined,
  ): Promise<Response> {
    const headers: Record<string, string> = authHeaders();
    if (body !== undefined) headers["Content-Type"] = "application/json";
    // The limit ends where the answer begins: a large file may take longer to come over.
    const late = new AbortController();
    const limit = setTimeout(() => late.abort(), ANSWER_WITHIN_S * 1000);
    let response: Response;
    try {
      response = await fetchImpl(target, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: signal ? AbortSignal.any([signal, late.signal]) : late.signal,
      });
    } catch (cause) {
      // The caller stopped the request itself and knows it.
      if (signal?.aborted) throw cause;
      // Otherwise fetch rejects only when no answer came back at all. Anything else that goes
      // wrong in this module is a bug and keeps its own message.
      const why = late.signal.aborted
        ? `The server did not answer within ${ANSWER_WITHIN_S} seconds. It may be busy, or the network slow.`
        : "Could not reach the server. Check the URL in Connection.";
      throw new Error(why, { cause });
    } finally {
      clearTimeout(limit);
    }
    if (response.ok) return response;
    const error = await errorOf(response);
    if (error.refused) options.onRefused?.();
    throw error;
  }

  /**
   * One request. A read, or a write that says it is safe to repeat, is tried again after the
   * wait a busy server asks for (see `ApiError.busy`), a bounded number of times.
   */
  async function send(
    method: string,
    target: string,
    body?: unknown,
    repeatable = method === "GET",
    signal?: AbortSignal,
  ): Promise<Response> {
    let waited = false;
    try {
      for (let tries = 0; ; tries += 1) {
        try {
          return await attempt(method, target, body, signal);
        } catch (error) {
          const again =
            repeatable && error instanceof ApiError && error.busy && tries < BUSY_RETRIES;
          if (!again) throw error;
          if (!waited) options.onBusy?.(true);
          waited = true;
          await sleep(Math.min(error.retryAfter ?? 1, MAX_WAIT_S) * 1000);
        }
      }
    } finally {
      if (waited) options.onBusy?.(false);
    }
  }

  const json = async <T>(method: string, target: string, body?: unknown): Promise<T> =>
    (await (await send(method, target, body)).json()) as T;

  /** A read that the caller can stop. */
  const read = (target: string, signal?: AbortSignal) =>
    send("GET", target, undefined, true, signal);

  const session = (id: string) => `/v1/sessions/${encodeURIComponent(id)}`;

  return {
    authHeaders,
    streamUrl: (id: string) => url(`${session(id)}/stream`),

    meta: () => json<Meta>("GET", url("/v1/meta")),

    /** The tenant's notes, newest first. */
    memories: (limit: number, before?: string) =>
      json<{ memories: Note[]; next_before: string | null }>(
        "GET",
        url("/v1/memories", { limit, before }),
      ),
    // A note's text is kept once, so posting it again is safe. 200 says it was kept already.
    addMemory: async (text: string) => {
      const response = await send("POST", url("/v1/memories"), { text }, true);
      return { note: (await response.json()) as Note, kept: response.status === 200 };
    },
    deleteMemory: async (id: string) => {
      await send("DELETE", url(`/v1/memories/${encodeURIComponent(id)}`), undefined, true);
    },
    deleteMemories: async () => {
      await send("DELETE", url("/v1/memories"), undefined, true);
    },

    listSessions: (before?: string) =>
      json<{ sessions: SessionRecord[]; next_before: string | null }>(
        "GET",
        url("/v1/sessions", { limit: 100, before }),
      ),
    createSession: (title: string, config: PartialSessionConfig) =>
      json<SessionRecord>("POST", url("/v1/sessions"), { title, config }),
    getSession: (id: string) => json<SessionRecord>("GET", url(session(id))),
    renameSession: (id: string, title: string) =>
      json<SessionRecord>("PATCH", url(session(id)), { title }),
    // A busy server has not deleted anything, so asking again is safe.
    deleteSession: async (id: string) => {
      await send("DELETE", url(session(id)), undefined, true);
    },

    // The message id makes the server ignore a repeat, so posting again is safe.
    postMessage: async (id: string, message: MessageInput) =>
      (await (await send("POST", url(`${session(id)}/messages`), message, true)).json()) as {
        message_id: string;
        seq: number;
      },
    approve: async (id: string, approval: ApprovalInput) => {
      await send("POST", url(`${session(id)}/approvals`), approval);
    },
    cancel: async (id: string) => {
      await send("POST", url(`${session(id)}/cancel`));
    },
    fork: (id: string, atSeq: number) =>
      json<SessionRecord>("POST", url(`${session(id)}/fork`), { at_seq: atSeq }),
    family: (id: string) => json<SessionFamily>("GET", url(`${session(id)}/family`)),

    // The workspace as it is now, or as the snapshot recorded it.
    listFiles: async (id: string, snapshot?: string, signal?: AbortSignal) =>
      (await (await read(url(`${session(id)}/files`, { snapshot }), signal)).json()) as {
        entries: DirEntry[];
      },
    fileContent: async (id: string, path: string, snapshot?: string, signal?: AbortSignal) =>
      new Uint8Array(
        await (
          await read(url(`${session(id)}/files/content`, { path, snapshot }), signal)
        ).arrayBuffer(),
      ),
    /** What changed from snapshot `from` to snapshot `to`; without `from`, every file in `to`. */
    diff: async (id: string, to: string, from?: string, signal?: AbortSignal) =>
      (await (await read(url(`${session(id)}/diff`, { from, to }), signal)).json()) as {
        changes: FileChange[];
      },
  };
}
