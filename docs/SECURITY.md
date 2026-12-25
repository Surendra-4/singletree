# Security model

Singletree runs shell commands that a language model chose, for several users, on your server.
This page says what protects whom, and what does not.

## Who is trusted

- **The operator** who deploys Singletree is trusted.
- **Tenants** are not trusted by each other. A tenant is whoever holds one of its API keys.
- **The model is not trusted.** Text it reads (a file, a command's output) can tell it to do
  something else, and small local models follow such text more readily than large ones. Treat
  every tool call as if a stranger wrote it.

## What protects what

| Risk | Control |
|---|---|
| One tenant reads another's sessions or files | Every query is scoped to the tenant of the API key. Another tenant's session answers 404 on every route. |
| A leaked database reveals API keys | Only a SHA-256 hash of each key and its first 10 characters are stored. A key is shown once, when it is created. |
| A revoked key keeps working | Every request looks its key up. An event stream that is already open looks it up again at every keepalive, 15 seconds apart, and ends with an `unauthorized` error frame once the key is gone. |
| A web page drives a server that asks for no key | With `auth = "none"` the server answers only requests addressed to its own names (`allowed_hosts`; unset, that is `localhost`, `127.0.0.1`, `::1` and the configured `host` when it is one address) and answers 421 `host_not_allowed` to any other, which is what a page gets that reaches it by DNS rebinding. It also answers 403 `cross_origin` to a request whose `Origin` is neither its own nor one of `cors_origins`, reads included. Import takes only `application/x-ndjson` or `application/json` (415 otherwise), types a page cannot send to another site without the browser asking first. |
| A command reads or changes the host | Each session runs in its own container with no capabilities, `no-new-privileges`, a read-only root filesystem, a non-root user, memory, CPU and process limits, and only that session's workspace mounted. |
| A command reaches the network | Containers start with `--network none`. `network = "bridge"` is a deployment choice and then the container can reach the host and the local network. |
| A command reads the server's secrets | Nothing from the server's environment enters the container. Model endpoint keys stay in the server process. |
| A planted symlink makes a file tool read a host path | File tools run inside the container, so paths resolve there, not on the host. |
| The sandbox is missing or broken | The server runs a self-test at startup and does not start if the driver cannot isolate. There is no fallback to running commands directly. |
| The model changes things without consent | Permission mode `ask` holds every mutating tool call for approval; `readonly` denies them. `auto` relies on the sandbox alone. |
| Nobody can tell what happened | The session log records every model call, tool call, approval and decision, append-only. |
| One tenant uses up the model server | Model calls are scheduled fairly across tenants. A request rate limit per key answers 429. The queue of model calls waiting for a slot is bounded; a call that finds it full is retried by the engine. |
| One tenant has more sessions at work than its share | A cap on active sessions per tenant (`limits.max_active_sessions_per_tenant`, default 8). It is enforced where sessions are claimed for work, so import, fork and approvals cannot exceed it. <!-- core --> |
| A session's log grows without end | A session holds at most `limits.max_session_events` events (default 20,000); what would pass that is refused with the error kinds `session_full` and `too_many_events`. Folding a log into its state takes time linear in its length. <!-- core --> |
| An imported log starts work by itself | An imported session never starts work until its owner sends a message. <!-- core --> |
| One tenant fills the store with sessions or holds the server's connections | A tenant keeps at most `limits.max_sessions_per_tenant` sessions (default 500): create, fork and import answer 429 `too_many_sessions` beyond that. It has at most `limits.max_streams_per_tenant` event streams open (default 64, per server process): one more answers 429 `too_many_streams`, and a stream gives its place back however it ends. |
| One key starts containers without end | At most `sandbox.max_running` containers run at once (default 64), counted from the Docker daemon's list. One more is started only after the one unused longest, in which no command runs, has been stopped. When all are in use, a file request answers 503 `sandbox_busy` and a tool call fails as for any sandbox outage. |
| A session asks for unbounded work | The server bounds a session's budgets and the timeout of a completion check: `limits.max_steps` (400), `max_run_seconds` (18,000), `max_tool_timeout_s` (1,200), `max_tool_output_chars` (120,000) and `max_check_timeout_s` (1,200), each ten times the default a session gets. A session, message or import that asks for more is refused with 422 naming the field. The token budget and the number of check rounds have no bound of their own: every token and every round costs a model step. |
| A client keeps sending requests without a valid key | After 30 such requests in a minute from one client address, the rest get 429 `auth_rate_limited` with `Retry-After` instead of 401. Each is still looked up first (see below). A key carries 256 random bits, so guessing one needs no limit. |
| A request is larger than the server can hold | A request body over the limit for its route, a message over `limits.max_message_chars` and a file over 1 MB, read live or from a snapshot, answer 413. A number that is infinite or not a number answers 422, because a stored session could not be read back with it. |
| The metrics tell one tenant about another | `/metrics` names no tenant and no session: it gives totals, how many tenants have model calls running or waiting, and the most that one tenant has. |
| The generated API reference is open to everyone | `/docs`, `/redoc` and `/openapi.json` are served only with `api_docs = true`. |

## What is not protected

Read this list before exposing a deployment to people you do not know.

- **Shared kernel.** Containers share the host's kernel, with Docker's default seccomp profile.
  A kernel bug can break out of them. There is no gVisor or microVM driver yet.
- **The Docker socket.** The server starts session containers through the Docker socket, and
  access to that socket is equal to root on the host. Code that takes over the Singletree
  process takes over the machine. Run the stack in its own VM, or against a rootless Docker
  daemon.
- **No disk quota.** Nothing limits the disk a tenant's workspaces and snapshots use, and a
  session can fill the disk that holds them. Snapshot blobs of deleted sessions are removed
  with the session, but old snapshots of a live session are kept. <!-- core -->
- **Very large events.** The number of events in a session is limited, the memory one very
  large event takes is not. <!-- core -->
- **Import trusts the file.** An imported log is taken with the settings written in it, its
  permission mode and its session-wide approval grants among them. <!-- core --> Only its
  budgets and the timeouts of its checks are held to the server's bounds.
- **Runaway processes.** A process that leaves its process group survives a command timeout
  until the session's container stops (on idle, when it is stopped to make room for another,
  or when the session is deleted).
- **Prompt injection.** The system prompt tells the model that tool results are data. That is
  a request, not a control. The controls are the sandbox, the network setting and the
  permission mode.
- **A server without keys is open to whoever reaches its port.** The Host and Origin checks
  of `auth = "none"` stop web pages, because a browser states both truthfully. Any other
  program that can connect sends what it likes and can do everything. With keys, the Host
  header is not checked unless `allowed_hosts` is set.
- **`/metrics` needs no key.** It names no tenant, but it shows how busy the deployment is
  and which routes are called. Keep it on a private network. `/healthz` and `/readyz` need no
  key either and are answered whatever the Host header says.
- **Limits are per process, and some are approximate.** Each API process counts request
  rates, failed authentications and open streams separately, so with several of them a
  caller gets that many times the limit. The session limit is counted before a session is
  created, not together with it: requests that arrive in the same instant can pass it by as
  many as they are. Server processes that start containers in the same instant can together
  pass `sandbox.max_running`.
- **A failed authentication still costs a key lookup.** The limit on requests without a valid
  key changes their answer to 429; each is still looked up first, so that a valid key is
  never refused for what others at its address sent. Behind a reverse proxy every client has
  the proxy's address, unless the proxy connects from this machine's loopback address or the
  environment variable `FORWARDED_ALLOW_IPS` names its address: then the server takes the
  client's address from the proxy's `X-Forwarded-For` header.
- **The sandbox limit is shared, not per tenant.** One tenant's requests can make the server
  stop the idle containers of others, who keep their files and lose what was in `/tmp` and
  any process left running. While a command runs in every container, the tool calls of
  other sessions fail with `sandbox_unavailable`; the engine does not run them again.
- **Revoking a key does not stop what it started.** Sessions belong to the tenant, so a run
  goes on after the key that started it is revoked, and an open stream of that key delivers
  output for up to 15 seconds more.
- **Many checks, and budgets set earlier.** Each completion check is limited in time, the
  number of checks on a message is limited only by the size of the request. A session keeps
  the budgets it was created with when a bound is lowered later, and a fork has its parent's.
- **The API reference, when turned on,** needs no key, is served without the content
  security policy of the UI, and loads its script from a public CDN.
- **No TLS and no sign-in.** Put a TLS-terminating reverse proxy in front. Authentication is
  API keys only; there is no single sign-on and no roles within a tenant.
- **The browser keeps the API key** in local storage. Anything that can run script on the UI's
  origin can read it.
- **`unsafe-process`** runs commands as the server's user with no isolation. It exists for
  development and tests. Its name is the warning.

## Recommended deployment

1. A dedicated VM for Singletree, its database and the model server.
2. The `docker` driver with `network = "none"`.
3. `permission_mode = "ask"` as the default for sessions that touch anything valuable.
4. A reverse proxy with TLS in front of port 8642, and `/metrics` not routed publicly.
5. One API key per person, revoked when they leave.
6. `auth = "api_key"`. Use `auth = "none"` only on your own machine, and leave `allowed_hosts`
   unset there.
7. `api_docs` left off.

## Reporting a problem

Open a private security advisory on the project's GitHub repository. Please do not file a
public issue for a vulnerability.
