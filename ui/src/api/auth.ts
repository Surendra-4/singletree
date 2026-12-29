// Signing in through an identity provider: the calls under /v1/auth. The session is a cookie
// that scripts never see, so they carry no header, and they go to the server the page came from,
// which is the only one a browser sends the cookie to.

import { ApiError, errorOf } from "./client";

interface AuthConfig {
  auth: "api_key" | "none" | "oidc";
  provider: string | null;
}

interface SignedInUser {
  email: string;
  name: string;
  tenant_id: string;
  expires_at: string;
}

/** A server with an identity provider, and whom its cookie stands for, if anybody. */
export interface Visitor {
  provider: string;
  user: SignedInUser | null;
}

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, cache: "no-store" });
  } catch (cause) {
    throw new Error("Could not reach the server.", { cause });
  }
  if (!response.ok) throw await errorOf(response);
  return response;
}

const get = async <T>(path: string, signal: AbortSignal): Promise<T> =>
  (await (await call(path, { signal })).json()) as T;

/**
 * Null where there is no signing in: the server has no identity provider, or does not say within
 * `withinMs`, and then the requests that follow tell.
 */
export async function askVisitor(withinMs: number): Promise<Visitor | null> {
  const signal = AbortSignal.timeout(withinMs);
  let provider = "single sign-on";
  try {
    const config = await get<AuthConfig>("/v1/auth/config", signal);
    if (config.auth !== "oidc") return null;
    provider = config.provider ?? provider;
    return { provider, user: await get<SignedInUser>("/v1/auth/me", signal) };
  } catch (error) {
    // Only /v1/auth/me answers 401: the config is open to everybody.
    if (error instanceof ApiError && error.status === 401) return { provider, user: null };
    return null;
  }
}

export async function endSignIn(): Promise<void> {
  await call("/v1/auth/logout", { method: "POST" });
}

/**
 * A page to go to, not a request to make: it leads to the provider and back to `returnTo`. With
 * `choose`, the provider is asked to offer its accounts.
 */
export const loginUrl = (returnTo: string, choose: boolean) =>
  `/v1/auth/login?return_to=${encodeURIComponent(returnTo)}${choose ? "&choose=1" : ""}`;
