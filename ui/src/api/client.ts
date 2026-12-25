// Every HTTP call the interface makes, in one module. Routes and bodies follow the "Server"
// table in docs/ARCHITECTURE.md; switching from the mock to a real server is a base-URL change.

import type {
  ApiErrorBody,
  Check,
  Delivery,
  DirEntry,
  FileChange,
  Meta,
  PartialSessionConfig,
  SessionRecord,
} from "./types";

export interface Connection {
  /** Origin of the server, without a trailing slash. Empty means the page's own origin. */
  baseUrl: string;
  /** Bearer key. Empty when the server runs with `auth = "none"`. */
  apiKey: string;
}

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

  /** The server has too much to do right now and the same request can work a little later. */
  get busy(): boolean {
    return this.status === 429 || (this.status === 503 && this.kind === "overloaded");
  }
}

/** A sentence for the user: what went wrong and, where the status says so, what to do. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "The server refused the API key. Check it in Connection.";
    if (error.busy) {
      const wait = error.retryAfter ? ` Try again in ${Math.ceil(error.retryAfter)} s.` : "";
      return `${error.message || "The server is busy."}${wait}`;
    }
    return error.message || `The server answered ${error.status}.`;
  }
  return error instanceof Error ? error.message : String(error);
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
  sleep?: (ms: number) => Promise<void>;
}

/** How often a request the server was too busy for is tried again before the error is shown. */
const BUSY_RETRIES = 3;
/** The longest a single wait may be, whatever the server asks for. */
const MAX_WAIT_S = 30;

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

  async function attempt(method: string, target: string, body?: unknown): Promise<Response> {
    const headers: Record<string, string> = authHeaders();
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetchImpl(target, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    }).catch((cause: unknown) => {
      // fetch rejects only when no answer came back at all. Anything else that goes wrong in
      // this module is a bug and keeps its own message.
      throw new Error("Could not reach the server. Check the URL in Connection.", { cause });
    });
    if (response.ok) return response;
    let error: ApiErrorBody["error"] | undefined;
    try {
      error = ((await response.json()) as Partial<ApiErrorBody>).error;
    } catch {
      // Not our error body (a proxy page, an empty reply): the status has to speak for itself.
    }
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new ApiError(
      response.status,
      error?.kind ?? "",
      error?.message ?? "",
      Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
    );
  }

  /**
   * One request. A read, or a write that says it is safe to repeat, is tried again after the
   * wait a busy server asks for (429, or 503 "overloaded"), a bounded number of times.
   */
  async function send(
    method: string,
    target: string,
    body?: unknown,
    repeatable = method === "GET",
  ): Promise<Response> {
    let waited = false;
    try {
      for (let tries = 0; ; tries += 1) {
        try {
          return await attempt(method, target, body);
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

  const session = (id: string) => `/v1/sessions/${encodeURIComponent(id)}`;

  return {
    authHeaders,
    streamUrl: (id: string) => url(`${session(id)}/stream`),

    meta: () => json<Meta>("GET", url("/v1/meta")),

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
    deleteSession: async (id: string) => {
      await send("DELETE", url(session(id)));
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

    listFiles: (id: string, snapshot?: string) =>
      json<{ entries: DirEntry[] }>("GET", url(`${session(id)}/files`, { snapshot })),
    fileContent: async (id: string, path: string, snapshot?: string) =>
      new Uint8Array(
        await (
          await send("GET", url(`${session(id)}/files/content`, { path, snapshot }))
        ).arrayBuffer(),
      ),
    diff: (id: string, to: string, from?: string) =>
      json<{ changes: FileChange[] }>("GET", url(`${session(id)}/diff`, { from, to })),
  };
}
