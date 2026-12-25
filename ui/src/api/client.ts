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
  SessionEvent,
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
  readonly kind: string;
  /** Seconds the server asked the client to wait (429), when it said. */
  readonly retryAfter: number | null;

  constructor(status: number, kind: string, message: string, retryAfter: number | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.kind = kind;
    this.retryAfter = retryAfter;
  }
}

/** A sentence for the user: what went wrong and, where the status says so, what to do. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "The server refused the API key. Check it in Connection.";
    if (error.status === 429) {
      const wait = error.retryAfter ? ` Try again in ${Math.ceil(error.retryAfter)} s.` : "";
      return `${error.message || "The server is busy."}${wait}`;
    }
    return error.message || `The server answered ${error.status}.`;
  }
  if (error instanceof TypeError) return "Could not reach the server. Check the URL in Connection.";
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
  scope?: "once" | "session";
  note?: string;
}

export type Api = ReturnType<typeof createApi>;

export function createApi(connection: () => Connection, fetchImpl: typeof fetch = fetch) {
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

  async function send(method: string, target: string, body?: unknown): Promise<Response> {
    const headers: Record<string, string> = authHeaders();
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetchImpl(target, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.ok) return response;
    let kind = "http_error";
    let message = "";
    try {
      const parsed = (await response.json()) as Partial<ApiErrorBody>;
      kind = parsed.error?.kind ?? kind;
      message = parsed.error?.message ?? "";
    } catch {
      // Not our error body (a proxy page, an empty reply): the status has to speak for itself.
    }
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new ApiError(
      response.status,
      kind,
      message,
      Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
    );
  }

  const json = async <T>(method: string, target: string, body?: unknown): Promise<T> =>
    (await (await send(method, target, body)).json()) as T;

  const session = (id: string) => `/v1/sessions/${encodeURIComponent(id)}`;

  return {
    authHeaders,
    streamUrl: (id: string) => url(`${session(id)}/stream`),

    meta: () => json<Meta>("GET", url("/v1/meta")),

    listSessions: (limit = 100, before?: string) =>
      json<{ sessions: SessionRecord[]; next_before: string | null }>(
        "GET",
        url("/v1/sessions", { limit, before }),
      ),
    createSession: (title: string, config: PartialSessionConfig) =>
      json<SessionRecord>("POST", url("/v1/sessions"), { title, config }),
    getSession: (id: string) => json<SessionRecord>("GET", url(session(id))),
    renameSession: (id: string, title: string) =>
      json<SessionRecord>("PATCH", url(session(id)), { title }),
    deleteSession: async (id: string) => {
      await send("DELETE", url(session(id)));
    },

    postMessage: (id: string, message: MessageInput) =>
      json<{ message_id: string; seq: number }>("POST", url(`${session(id)}/messages`), message),
    listEvents: (id: string, after: number, limit = 500) =>
      json<{ events: SessionEvent[]; head_seq: number }>(
        "GET",
        url(`${session(id)}/events`, { after, limit }),
      ),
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
