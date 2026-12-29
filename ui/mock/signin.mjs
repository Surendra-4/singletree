// The mock's sign-in through an identity provider, as with `auth = "oidc"`: off until POST
// /__mock/oidc turns it on, with {provider, email, name} for what the provider is called and whom
// it knows. There is no provider page: the login route signs that person in at once, as a provider
// does that has them signed in already. A reset turns it off again.

const COOKIE = "singletree_session";
// What the server takes as a path of its own to come back to.
const OWN_PATH = /^\/(?!\/)[!-[\]-~]{0,2000}$/;

export function createSignIn(HttpError) {
  /** Null while the mock signs nobody in. */
  let config = null;
  let signIns = 0;
  /** The people signed in, by the token in their cookie. */
  const sessions = new Map();

  const token = (req) =>
    new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]*)`).exec(req.headers.cookie ?? "")?.[1];
  const cookie = (value, age) =>
    `${COOKIE}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${age}`;

  function reset() {
    config = null;
    sessions.clear();
  }

  function set({ provider = "Example ID", email = "owner@example.com", name = "Sam Owner" }) {
    config = { provider, person: { email, name } };
  }

  /** The person the request's cookie stands for, or null. */
  const who = (req) => sessions.get(token(req)) ?? null;

  /** A request under /v1/auth/: its status, body and headers. */
  function answer(method, path, query, req) {
    const route = `${method} ${path.slice("/v1/auth".length)}`;
    if (config && route === "GET /login") {
      const value = `sig_${++signIns}`;
      sessions.set(value, config.person);
      const asked = query.get("return_to") ?? "/";
      const location = OWN_PATH.test(asked) ? asked : "/";
      return [303, undefined, { location, "set-cookie": cookie(value, 3600) }];
    }
    if (config && (route === "GET /me" || route === "POST /logout")) {
      const person = who(req);
      if (!person) throw new HttpError(401, "unauthorized", "not signed in");
      if (route === "POST /logout") {
        sessions.delete(token(req));
        return [204, undefined, { "set-cookie": cookie("", 0) }];
      }
      const expires_at = new Date(Date.now() + 12 * 3_600_000).toISOString();
      return [200, { ...person, tenant_id: "tenant_local", expires_at }, {}];
    }
    throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  }

  return {
    reset,
    set,
    who,
    answer,
    end: () => sessions.clear(),
    provider: () => config?.provider ?? null,
  };
}
