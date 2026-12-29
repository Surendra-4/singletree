// The four real servers the flows in this directory run against, all with the scripted model,
// the Docker sandbox and SQLite: one without keys and with memory on, one with API keys, one
// whose `snapshot_max_mb` is 0, so that no workspace is ever recorded, and one where people sign
// in through the stand-in provider of `idp.ts`. `start` is the suite's global setup: it builds the
// interface into the server package, writes the four configurations, starts the provider and
// the servers and waits until they answer. What it returns stops them again and removes their
// containers and files.
//
//   E2E_REAL_PORT  first of five consecutive ports on 127.0.0.1 (default 18740)
//   E2E_REAL_DIR   where configurations, databases, workspaces and logs go
//                  (default: singletree-e2e-<port> in the system's temporary directory)

import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import { closeSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { CLIENT_ID, PEOPLE, startProvider } from "./idp";

/** Who may open the admin page of the server with keys. */
export const ADMIN = "admin@example.com";

const PORT = Number(process.env.E2E_REAL_PORT ?? 18740);
const DIR = resolve(process.env.E2E_REAL_DIR ?? join(tmpdir(), `singletree-e2e-${PORT}`));
const REPO = resolve(import.meta.dirname, "../../..");

export const SERVERS = {
  /** `auth = "none"`: the server the main flows use. */
  open: `http://127.0.0.1:${PORT}`,
  /** `auth = "api_key"`. */
  keyed: `http://127.0.0.1:${PORT + 1}`,
  /** `snapshot_max_mb = 0`. */
  unrecorded: `http://127.0.0.1:${PORT + 2}`,
  /** `auth = "oidc"`, with `PEOPLE.ada` as its admin and `PEOPLE.eve` not let in. */
  signIn: `http://127.0.0.1:${PORT + 3}`,
} as const;

const PROVIDER_PORT = PORT + 4;

type Name = keyof typeof SERVERS;

const configPath = (name: Name) => join(DIR, `${name}.toml`);
const keyPath = join(DIR, "key.json");

/** What only the server with an identity provider has. */
const oidc = () => `
[oidc]
issuer = "http://localhost:${PROVIDER_PORT}"
client_id = "${CLIENT_ID}"
provider_name = "Test ID"
public_url = "${SERVERS.signIn}"
allowed_emails = ["${PEOPLE.ada.email}", "${PEOPLE.grace.email}"]

[admin]
emails = ["${PEOPLE.ada.email}"]
`;

function config(name: Name, port: number): string {
  const auth = { open: "none", keyed: "api_key", unrecorded: "none", signIn: "oidc" }[name];
  return `auth = "${auth}"
host = "127.0.0.1"
port = ${port}
database_url = "sqlite:///${join(DIR, `${name}.db`)}"

[[endpoints]]
name = "default"
base_url = "http://unused"
model = "scripted:200tps"
backend = "scripted"

[[endpoints]]
name = "slow"
base_url = "http://unused"
model = "scripted:6tps"
backend = "scripted"

[[endpoints]]
name = "single"
base_url = "http://unused"
model = "scripted:6tps"
backend = "scripted"
slots = 1

[sandbox]
driver = "docker"
root = "${join(DIR, `${name}-workspaces`)}"
${name === "unrecorded" ? "snapshot_max_mb = 0\n" : ""}
[limits]
requests_per_minute = 100000
max_active_sessions_per_tenant = 64
${name === "open" ? "\n[memory]\nenabled = true\n" : ""}
${name === "keyed" ? `\n[admin]\nemails = ["${ADMIN}"]\n` : ""}${name === "signIn" ? oidc() : ""}`;
}

/** Run the server's command line against one of the configurations. */
export function singletree(name: Name, ...args: string[]): { stdout: string; stderr: string } {
  const stderrPath = join(DIR, "cli.stderr");
  const stderr = openSync(stderrPath, "w");
  try {
    const stdout = execFileSync("uv", ["run", "singletree", ...args], {
      cwd: REPO,
      env: { ...process.env, SINGLETREE_CONFIG: configPath(name) },
      encoding: "utf8",
      stdio: ["ignore", "pipe", stderr],
    });
    return { stdout: stdout.trim(), stderr: readFileSync(stderrPath, "utf8") };
  } finally {
    closeSync(stderr);
  }
}

/** A new API key of the keyed server's tenant: its secret, and the id it is revoked by. */
export function createKey(): { id: string; secret: string } {
  const { tenant } = JSON.parse(readFileSync(keyPath, "utf8")) as { tenant: string };
  const { stdout, stderr } = singletree("keyed", "keys", "create", "--tenant", tenant);
  const id = /created key (\S+);/.exec(stderr)?.[1];
  if (!id || !stdout) throw new Error(`could not read the new key from: ${stderr}`);
  return { id, secret: stdout };
}

export const revokeKey = (id: string) => void singletree("keyed", "keys", "revoke", id);

/** The names of the sandbox containers that belong to one of the servers. */
export function containers(name: Name): string[] {
  const root = join(DIR, `${name}-workspaces`);
  const listed = execFileSync(
    "docker",
    ["ps", "--all", "--filter", `label=singletree.root=${root}`, "--format", "{{.Names}}"],
    { encoding: "utf8" },
  );
  return listed.split("\n").filter((container) => container.startsWith("st-"));
}

async function answers(url: string, server: ChildProcess, log: string): Promise<void> {
  // The server tests its sandbox before it listens, which takes a while on a busy machine.
  const deadline = Date.now() + 300_000;
  while (Date.now() < deadline && server.exitCode === null) {
    try {
      if ((await fetch(`${url}/readyz`)).ok) return;
    } catch {
      // Not listening yet.
    }
    await new Promise((done) => setTimeout(done, 500));
  }
  throw new Error(`the server at ${url} did not start:\n${readFileSync(log, "utf8").slice(-4000)}`);
}

export default async function start(): Promise<() => Promise<void>> {
  rmSync(DIR, { recursive: true, force: true });
  mkdirSync(DIR, { recursive: true });
  execFileSync(
    "npx",
    ["vite", "build", "--outDir", "../src/singletree/server/static", "--emptyOutDir"],
    { cwd: resolve(REPO, "ui"), stdio: "inherit" },
  );

  const names = Object.keys(SERVERS) as Name[];
  names.forEach((name, index) => {
    writeFileSync(configPath(name), config(name, PORT + index));
  });
  const tenant = singletree("keyed", "tenants", "create", "e2e").stdout;
  writeFileSync(keyPath, JSON.stringify({ tenant }));

  const provider = await startProvider(PROVIDER_PORT);
  const started: ChildProcess[] = [];
  const stop = async () => {
    await provider.close();
    for (const server of started) {
      // Each server is the head of its own process group, so its children go with it.
      if (server.pid !== undefined && server.exitCode === null) {
        try {
          process.kill(-server.pid, "SIGTERM");
        } catch {
          // Already gone.
        }
      }
    }
    await Promise.all(
      started.map(
        (server) =>
          new Promise<void>((done) => {
            if (server.exitCode !== null) done();
            else {
              const forced = setTimeout(() => {
                if (server.pid !== undefined) process.kill(-server.pid, "SIGKILL");
              }, 20_000);
              server.once("exit", () => {
                clearTimeout(forced);
                done();
              });
            }
          }),
      ),
    );
    // A stopped server leaves its containers stopped, not removed. Only ours are touched: they
    // carry the label of a workspace root inside this run's directory.
    const left = names.flatMap(containers);
    if (left.length > 0) execFileSync("docker", ["rm", "--force", ...left], { stdio: "ignore" });
    if (process.env.E2E_REAL_KEEP) return;
    try {
      rmSync(DIR, { recursive: true, force: true });
    } catch (error) {
      console.warn(`could not remove ${DIR}: ${String(error)}`);
    }
  };

  try {
    await Promise.all(
      names.map((name) => {
        const log = join(DIR, `${name}.log`);
        const out = openSync(log, "w");
        const server = spawn("uv", ["run", "singletree", "serve", "--config", configPath(name)], {
          cwd: REPO,
          detached: true,
          stdio: ["ignore", out, out],
        });
        closeSync(out);
        started.push(server);
        return answers(SERVERS[name], server, log);
      }),
    );
  } catch (error) {
    await stop();
    throw error;
  }
  return stop;
}
