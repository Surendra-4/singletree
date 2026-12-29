// The calls of the admin page. They always go to the server the page came from: a sign-in link is
// made on that server, so the server saved under Connection for the chat has no say here. They are
// kept apart from api/client.ts so that the chat does not download them.

import { errorOf } from "../api/client";
import type { Overview, Series, SignedIn, UserDetail, UsersPage, UsersQuery } from "./types";

/** No answer came back at all. */
export class Unreachable extends Error {
  constructor(cause: unknown) {
    super("The server cannot be reached.", { cause });
    this.name = "Unreachable";
  }
}

const ANSWER_WITHIN_MS = 30_000;

interface Request {
  method?: "GET" | "POST";
  token?: string;
  body?: unknown;
  signal?: AbortSignal;
}

async function call(path: string, { method = "GET", token, body, signal }: Request) {
  const headers: Record<string, string> = {};
  if (token !== undefined) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const late = AbortSignal.timeout(ANSWER_WITHIN_MS);
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, late]) : late,
      cache: "no-store",
    });
  } catch (cause) {
    // The caller stopped the request itself and knows it.
    if (signal?.aborted) throw cause;
    throw new Unreachable(cause);
  }
  if (!response.ok) throw await errorOf(response);
  return response;
}

const json = async <T>(path: string, request: Request): Promise<T> =>
  (await (await call(path, request)).json()) as T;

/** Without a code, the way in is the cookie of a sign-in through an identity provider. */
export const login = (code?: string) =>
  json<SignedIn>("/v1/admin/login", { method: "POST", body: { code } });

export const me = (token: string) =>
  json<{ email: string; expires_at: string }>("/v1/admin/me", { token });

export const logout = async (token: string) => {
  await call("/v1/admin/logout", { method: "POST", token });
};

export type AdminApi = ReturnType<typeof adminApi>;

export function adminApi(token: string) {
  const read = <T>(path: string, signal: AbortSignal) => json<T>(path, { token, signal });
  return {
    overview: (signal: AbortSignal) => read<Overview>("/v1/admin/overview", signal),
    series: (days: number, signal: AbortSignal) =>
      read<Series>(`/v1/admin/series?days=${days}`, signal),
    users: (
      query: UsersQuery & { limit: number; cursor?: string | undefined },
      signal: AbortSignal,
    ) => {
      const search = new URLSearchParams({
        sort: query.sort,
        order: query.order,
        limit: String(query.limit),
      });
      if (query.q) search.set("q", query.q);
      if (query.cursor) search.set("cursor", query.cursor);
      return read<UsersPage>(`/v1/admin/users?${search}`, signal);
    },
    user: (id: string, signal: AbortSignal) =>
      read<UserDetail>(`/v1/admin/users/${encodeURIComponent(id)}`, signal),
  };
}
