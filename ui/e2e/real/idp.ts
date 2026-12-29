// A stand-in identity provider for the sign-in flows: what OpenID Connect asks of one, and no
// more. Discovery, its key, an authorize page on which a browser picks one of the test people,
// and the token endpoint, which signs an ID token with a key made when it starts. It checks the
// PKCE verifier, and a code works once. The page is headed by what the request asked for:
// "Choose an account" for `prompt=select_account`, else "Sign in".
//
// It listens on 127.0.0.1 and calls itself localhost, so that to a browser it is another site
// than the Singletree server, as a real provider is.

import { createHash, generateKeyPairSync, randomBytes, sign } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";

export const CLIENT_ID = "singletree-e2e";

/** Whom the authorize page offers. Which of them the server lets in is its configuration's. */
export const PEOPLE = {
  ada: { sub: "1001", email: "ada@example.com", name: "Ada Example" },
  grace: { sub: "1002", email: "grace@example.com", name: "Grace Example" },
  eve: { sub: "1003", email: "eve@example.com", name: "Eve Outsider" },
};

type Person = (typeof PEOPLE)[keyof typeof PEOPLE];

interface Asked {
  redirectUri: string;
  nonce: string;
  challenge: string;
  person: Person;
}

const base64url = (value: string | Buffer) => Buffer.from(value).toString("base64url");

export async function startProvider(port: number) {
  const issuer = `http://localhost:${port}`;
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const key = { ...publicKey.export({ format: "jwk" }), kid: "e2e", use: "sig", alg: "RS256" };
  const codes = new Map<string, Asked>();

  const idToken = ({ person, nonce }: Asked) => {
    const now = Math.floor(Date.now() / 1000);
    const claims = { iss: issuer, aud: CLIENT_ID, iat: now, exp: now + 300, nonce, ...person };
    const header = { alg: "RS256", typ: "JWT", kid: key.kid };
    const signed = [header, { ...claims, email_verified: true }]
      .map((part) => base64url(JSON.stringify(part)))
      .join(".");
    return `${signed}.${base64url(sign("sha256", Buffer.from(signed), privateKey))}`;
  };

  const json = (res: ServerResponse, status: number, body: unknown) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };

  /** The page of the provider: each of its people, and a way to say no. */
  const authorize = (query: URLSearchParams, res: ServerResponse) => {
    const redirectUri = query.get("redirect_uri");
    const state = query.get("state");
    const nonce = query.get("nonce");
    const challenge = query.get("code_challenge");
    const asked =
      query.get("client_id") === CLIENT_ID &&
      query.get("response_type") === "code" &&
      query.get("code_challenge_method") === "S256";
    if (!asked || !redirectUri || !state || !nonce || !challenge) {
      return json(res, 400, { error: "invalid_request" });
    }
    const link = (words: string, answer: Record<string, string>) => {
      const href = `${redirectUri}?${new URLSearchParams({ ...answer, state })}`;
      return `<p><a href="${href.replaceAll("&", "&amp;")}">${words}</a></p>`;
    };
    const people = Object.values(PEOPLE).map((person) => {
      const code = randomBytes(16).toString("base64url");
      codes.set(code, { redirectUri, nonce, challenge, person });
      return link(`Sign in as ${person.name}`, { code });
    });
    const heading = query.get("prompt") === "select_account" ? "Choose an account" : "Sign in";
    const cancel = link("Cancel", { error: "access_denied" });
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    res.end(`<!doctype html><title>Test ID</title><h1>${heading}</h1>${people.join("")}${cancel}`);
  };

  const token = async (req: IncomingMessage, res: ServerResponse) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    const form = new URLSearchParams(body);
    const asked = codes.get(form.get("code") ?? "");
    codes.delete(form.get("code") ?? "");
    const verifier = form.get("code_verifier") ?? "";
    if (
      !asked ||
      form.get("grant_type") !== "authorization_code" ||
      form.get("client_id") !== CLIENT_ID ||
      form.get("redirect_uri") !== asked.redirectUri ||
      createHash("sha256").update(verifier).digest("base64url") !== asked.challenge
    ) {
      return json(res, 400, { error: "invalid_grant" });
    }
    json(res, 200, { access_token: "unused", token_type: "Bearer", id_token: idToken(asked) });
  };

  const server = createServer((req, res) => {
    const { pathname, searchParams } = new URL(req.url ?? "/", issuer);
    if (pathname === "/.well-known/openid-configuration") {
      json(res, 200, {
        issuer,
        authorization_endpoint: `${issuer}/authorize`,
        token_endpoint: `${issuer}/token`,
        jwks_uri: `${issuer}/keys`,
      });
    } else if (pathname === "/keys") json(res, 200, { keys: [key] });
    else if (pathname === "/authorize") authorize(searchParams, res);
    else if (pathname === "/token" && req.method === "POST") void token(req, res);
    else json(res, 404, { error: "not_found" });
  });
  await new Promise<void>((done, failed) => {
    server.once("error", failed);
    server.listen(port, "127.0.0.1", () => done());
  });

  return {
    issuer,
    close: () =>
      new Promise<void>((done) => {
        server.close(() => done());
        server.closeAllConnections();
      }),
  };
}
