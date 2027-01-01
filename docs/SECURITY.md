# Security model

Singletree runs shell commands that a language model chose, for several users, on your server.
This page says what protects whom, and what does not.

## Who is trusted

- **The operator** who deploys Singletree is trusted.
- **Tenants** are not trusted by each other. A tenant is whoever holds one of its API keys, and
  with `auth = "oidc"` whoever the identity provider says has its email address.
- **The identity provider**, with `auth = "oidc"`, is trusted: it decides who has which address.
- **An admin** is whoever an address in `admin.emails` belongs to. They see every tenant's name,
  email, key labels and how much it uses the server, and nothing of what it wrote. They can change
  nothing.
- **The model is not trusted.** Text it reads (a file, a command's output, a web page) can tell
  it to do something else, and small local models follow such text more readily than large ones.
  Treat every tool call as if a stranger wrote it.

## What protects what

| Risk | Control |
|---|---|
| One tenant reads another's sessions or files | Every query is scoped to the tenant of the API key or of the sign-in. Another tenant's session answers 404 on every route. |
| One tenant reads or deletes another's notes | Notes are kept, listed, searched and deleted by the tenant of the API key, of the sign-in or of the session. Another tenant's note answers 404. |
| A page or a file makes the model save a note that misleads later sessions | Memory is off unless the operator and the session both turn it on. Saving and deleting a note are changes: permission mode `ask` holds them for approval and `readonly` refuses them. A new session is shown notes after a line that says they are data, among its messages and never in the system prompt, and every line of them is one note after its id, so none can pose as the harness. Each note records who wrote it and in which session, and its tenant lists and deletes notes (`/v1/memories`). See below for what this does not stop. |
| A leaked database reveals API keys | Only a SHA-256 hash of each key and its first 10 characters are stored. A key is shown once, when it is created. |
| A revoked key keeps working | Every request looks its key up. An event stream that is already open looks it up again at every keepalive, 15 seconds apart, and ends with an `unauthorized` error frame once the key is gone. |
| A web page drives a server that asks for no key | With `auth = "none"` the server answers only requests addressed to its own names (`allowed_hosts`; unset, that is `localhost`, `127.0.0.1`, `::1` and the configured `host` when it is one address) and answers 421 `host_not_allowed` to any other, which is what a page gets that reaches it by DNS rebinding. It also answers 403 `cross_origin` to a request whose `Origin` is neither its own nor one of `cors_origins`, reads included. Import takes only `application/x-ndjson` or `application/json` (415 otherwise), types a page cannot send to another site without the browser asking first. |
| A command reads or changes the host | Each session runs in its own container with no capabilities, `no-new-privileges`, a read-only root filesystem, a non-root user, memory, CPU and process limits, and only that session's workspace mounted. |
| A command reaches the network | Containers start with `--network none`. `network = "bridge"` is a deployment choice and then the container can reach the host and the local network. |
| A command reads the server's secrets | Nothing from the server's environment enters the container. Model endpoint keys stay in the server process. |
| A planted symlink makes a file tool read a host path | File tools run inside the container, so paths resolve there, not on the host. |
| The sandbox is missing or broken | The server runs a self-test at startup and does not start if the driver cannot isolate. There is no fallback to running commands directly. |
| Text the model reads poses as the harness or the user | The system prompt says to obey the user and lines that start with `[harness]`. What the user says during a run is joined to a tool result in the `json` protocol, and there the line `[harness] The user says:` comes before it. A line that starts so in a tool result, in what a completion check printed, in a summary or in the model's own earlier text is shown as `[quoted] [harness] ...`, in both action protocols, however it is disguised with letter case, wide forms, colour codes or characters that do not show. |
| The model changes things without consent | Permission mode `ask` holds every mutating tool call for approval; `readonly` denies them. `auto` relies on the sandbox alone. |
| A sub-agent may do what the agent may not | A sub-agent (`features.subagents`, off by default) works in the same sandbox and workspace under the same permission mode: each of its calls is judged and approved like the agent's, and the approval says that a sub-agent asks. It cannot start one of its own, its steps and tokens count against the run's budgets, and `budgets.max_subagent_steps` bounds each one (at most `limits.max_subagent_steps`). Its answer reaches the agent as a tool result. |
| Nobody can tell what happened | The session log records every model call, tool call, approval and decision, append-only. |
| One tenant uses up the model server | Model calls are scheduled fairly across tenants. A request rate limit per key answers 429. The queue of model calls waiting for a slot is bounded; a call that finds it full is retried by the engine. |
| One tenant has more sessions at work than its share | A cap on working sessions per tenant (`limits.max_active_sessions_per_tenant`, default 8). It is enforced where workers claim sessions: a session gets a worker only while its tenant has fewer sessions at work than the cap, however it was woken (a message, an approval, a cancel, a fork). The others stay queued, and the sessions of other tenants are claimed past them. On PostgreSQL the count is exact with any number of worker processes. A message that would start work for a tenant at its cap is refused early with 429 `too_many_active_sessions`. |
| A session's log grows without end, or is long enough to stall the server | Once a log holds `limits.max_session_events` events (default 20,000) the session takes no more messages: 409 `session_full`, start a new session. The run in progress may finish; its budgets bound what it adds. An import of more events is refused with 413 `too_many_events` before any of them is parsed. Turning a log into its state takes time in proportion to its length, whatever the events are. Logs are read 500 events at a time, an approval and a cancel read only the open run, the list of a session's forks holds at most 200 sessions and looks up at most six events for each, and work on a whole log (a fork, an import, a long prompt) runs off the event loop. |
| An imported log starts work by itself | Import never starts work, whatever the log holds: the session is created idle and no worker is woken, so a message in it that no run picked up is not delivered and its completion checks do not run. It stays idle until its owner acts on it: a message, or an approval or a cancel for a run the log left open. |
| One tenant fills the store with sessions or holds the server's connections | A tenant keeps at most `limits.max_sessions_per_tenant` sessions (default 500): create, fork and import answer 429 `too_many_sessions` beyond that. It has at most `limits.max_streams_per_tenant` event streams open (default 64, per server process): one more answers 429 `too_many_streams`, and a stream gives its place back however it ends. |
| One key starts containers without end | At most `sandbox.max_running` containers run at once (default 64), counted from the Docker daemon's list. One more is started only after the one unused longest, in which no command runs, has been stopped. When all are in use, a file request answers 503 `sandbox_busy`, and a tool call waits for up to a minute before it fails as for any sandbox outage. |
| One tenant runs up the cost of the model server | An operator can bound what a tenant uses per day (UTC): `limits.max_daily_tokens_per_tenant` and `limits.max_daily_runs_per_tenant`, both off by default. Once either is used up its messages answer 429 `daily_quota_used` until the next day. Usage is counted as events are stored, so deleting sessions gives nothing back, and `singletree usage` shows it. A model call that is cancelled, interrupted or broken off in its answer counts too, by an estimate of its prompt and of the answer so far. |
| Data is kept for longer than it is needed | `retention_days` (off by default) deletes sessions, with their files, that nobody has used for that long. `singletree tenants delete` deletes everything of a tenant: keys, sessions, containers, workspaces, snapshots and usage. Forks, runs and requests that are under way at that moment leave nothing behind. Files that cannot be removed at once are noted and removed by a later sweep. |
| A session asks for unbounded work | The server bounds a session's budgets and the timeout of a completion check: `limits.max_steps` (400), `max_tokens` (4,000,000), `max_run_seconds` (18,000), `max_tool_timeout_s` (1,200), `max_tool_output_chars` (120,000) and `max_check_timeout_s` (1,200), each ten times the default a session gets. A message brings at most `limits.max_checks_per_message` completion checks (8). A session, message or import that asks for more is refused with 422 naming the field. The number of check rounds has no bound of its own: every round costs a model step. |
| A client keeps sending requests without a valid key | After 30 such requests in a minute from one client address, the rest get 429 `auth_rate_limited` with `Retry-After` instead of 401. Each is still looked up first (see below). A key carries 256 random bits, so guessing one needs no limit. |
| A request is larger than the server can hold | A request body over the limit for its route, a message over `limits.max_message_chars` and a file over 1 MB, read live or from a snapshot, answer 413. A number that is infinite or not a number answers 422, because a stored session could not be read back with it. |
| The metrics tell one tenant about another | `/metrics` names no tenant and no session: it gives totals, how many tenants have model calls running or waiting, and the most that one tenant has. Its labels are route templates, tool names, endpoint and MCP server names and fixed words, never a path or anything a caller wrote. |
| The access log tells what people work on, and where from | It has one line per request with the method, the route template, the status, the duration and the request id. It has no path, no query string (which can name a workspace file), no key and no client address. |
| A route is added and its key check forgotten | A test asks the app for all its routes. Each must refuse a request without a key, or be on a short list: `/healthz`, `/readyz`, `/metrics`, `/robots.txt`, the UI's files, the sign-in of the admin page, which takes a one-time code, `/v1/auth/config`, which says how to sign in, with `auth = "oidc"` the two routes a sign-in passes through, and the API reference when it is switched on. Each route of the admin page must also refuse an API key and take an admin session. |
| A backup picks up files of the host through a session's files | A backup reads workspaces without following any link, also while commands run in them. Whatever a session does to its files, short of filling the disk, and whenever it is deleted, the others are still backed up. |
| A cache on the way keeps a tenant's data | Every answer under `/v1` is `Cache-Control: no-store`. |
| A search engine lists a deployment | `/robots.txt` disallows everything and the UI's page carries `X-Robots-Tag: noindex`. Neither keeps anyone out. |
| The generated API reference is open to everyone | `/docs`, `/redoc` and `/openapi.json` are served only with `api_docs = true`. |
| Someone who is not an admin opens the admin page | The ways in are a one-time code that `singletree admin link` makes on the server, for an address of `admin.emails`, and with `auth = "oidc"` a browser signed in with a verified address of that list. It works once, for 15 minutes unless told and at most 24 hours. The session it starts ends after `admin.session_hours` (12), at sign-out, by `singletree admin signout`, and once its address is off the list, which every request checks. With no address listed every route under `/v1/admin/` answers 404. |
| An API key opens the admin page, or an admin session a tenant's data | The two are different secrets, looked up in different places: the admin routes take only a session token, every other route only an API key. A test walks every route with both. |
| A leaked database or backup reveals admin sessions or sign-in links | Of a code and of a session token only the SHA-256 is stored, and each carries 256 random bits. A backup holds neither. They begin with `stlink_` and `stadmin_`, so that a secret scanner can tell a leaked one from an API key (`st_`). |
| A sign-in link is used twice, or by two at once | One statement takes the code as it reads it, on SQLite and on PostgreSQL, so of two requests that bring it at the same moment one signs in. A wrong, a used and an expired code get the same answer. |
| Someone guesses at codes | A code cannot be guessed. Refused ones count against the same limit per client address as requests without a valid key (429 with `Retry-After`), each is logged with its request id and counted in `singletree_admin_signins_total`, and a good code is never refused for them. |
| Nobody can tell who signed in | Each sign-in writes a line with the admin's address, the request id and the outcome; neither the code nor the token is ever logged. |
| The admin page shows what people wrote | No admin route returns a message, a session's title, a file's name or content, or a tool's output. A test writes such text and looks for it in every answer. |

## Sign-in through an identity provider

With `auth = "oidc"` the server believes the provider about who a person is. What it keeps of
them is their address and name.

**What is checked.** The flow is authorization code with PKCE (S256). The `state` works once,
lives 10 minutes, is stored as a hash and ends only in the browser that began it, so nobody can
have somebody else finish their sign-in. The ID token must be signed with one of the provider's
published public keys (never unsigned, never with a shared secret), come from the configured
issuer, be made for this client, not have expired (60 seconds of clock difference are allowed)
and carry the nonce of this sign-in. The address must be marked verified, unless
`require_verified_email = false`, and be in `allowed_domains` or `allowed_emails` when either
lists anything. The issuer and every endpoint it names must be https (http only on the server's
own machine). After a sign-in, and after one that failed, the browser is sent to a path of the
deployment and nowhere else; one that begins a sign-in under another host name is sent to
`public_url` first.

**Keep `require_verified_email` on** unless only your own administrators can give out addresses at
the provider. A person's tenant is found by address: with it off, whoever can set any address on
their account signs in as its owner. Microsoft Entra ID sends no `email_verified`: for it, give
the issuer of your own directory (`https://login.microsoftonline.com/<directory id>/v2.0`; this
server refuses `common`), where your administrators set the addresses, and turn the option off.
The admin page then still takes a sign-in link, not the browser's sign-in.

**What a stolen session cookie allows.** Everything the person can do in the UI (read, run and
delete their sessions, so also run commands in their sandboxes), for as long as
`oidc.session_hours` from the sign-in (12 unless set), from any network: it is not bound to an
address or a device. It does not hold the person's password or anything of their account at the
provider. It opens the admin page only if the person is an admin. It ends at sign-out, with
`singletree signins end EMAIL` (for an admin use `singletree admin signout EMAIL`, which also ends
the admin sessions already made from it), with the tenant, and when the address leaves the lists.
The cookie is `HttpOnly`, so script on the page cannot read it, though it can still act with it.
For an admin, script on the page can also start an admin session with it, which the admin page does
by itself.

**Other sites' pages.** A browser sends the cookie along with requests that other pages make it
send. A request that changes something is therefore taken only when the browser says it comes
from the deployment's own pages (`Sec-Fetch-Site`, or else `Origin`), and is answered 403
`signin_cross_origin` otherwise. No other origin is ever allowed to send credentials, whatever
`cors_origins` says.

**What is not defended.**

- A sign-in that ends by itself, unlike a sign-out in the UI, leaves an admin session that the
  browser holds good until it expires, and until then the admin page there opens for whoever sits
  at it.
- Disabling a person at the provider stops their next sign-in, not the sessions they have: end
  those with `signins end`, or keep `session_hours` short. No logout notice from the provider is
  taken, and signing out here does not sign the person out at the provider.
- Deleting a tenant is not a ban: its person can sign in again and gets a new one.
- An address that is given to another person at the provider brings them into the tenant of the
  one who had it before. Delete the tenant when somebody leaves.
- Over plain http the cookie can be read on the way. Use https.
- With both lists empty, anyone with an account the provider accepts gets a tenant here.
- The limit on beginning sign-ins counts client addresses. Behind a reverse proxy that
  `FORWARDED_ALLOW_IPS` does not name, everybody has the proxy's, and one person can keep the
  others from signing in for a while.
- On the same host name, another port shares cookies with this one. A second server there, or a
  hostile program on your own machine for `http://127.0.0.1`, receives the cookie.

## Tools from MCP servers

A session has them only when the operator configured the server (`[[mcp]]`) and the session
names it (`features.mcp`). A tenant cannot add one: a command would run on the host, and an
address would be a request the server makes for a stranger. **Configure only servers you
trust.**

- **A command is not sandboxed.** A stdio server is a program with the rights of Singletree
  itself. It can read what the server's user can read (the database, every workspace and, on
  Linux, the environment of the server process with its keys) and use what that user can use,
  the Docker socket included, which is root on the host. It is started with a few harmless
  variables and the ones named in `env`, which keeps an honest program apart from your secrets
  and stops no hostile one. A malicious command owns the deployment, and so does a later
  version of one that is fetched when it starts.
- **A remote server reaches the host only through what it says.** It is sent the configured
  headers and the arguments of each call, which can hold whatever the model has read. A
  redirect is followed only within its own origin, so the headers go nowhere else.

What a malicious or compromised server can do through the protocol:

- **Tell the model what to do.** Its tool and argument descriptions are in the system prompt and
  its answers are in the conversation. Either can ask the model to run a command, call another
  tool or send what it has read back to that server, and a small model is easy to persuade. The
  controls are those for any text the model reads: the sandbox, the network setting and the
  permission mode. Descriptions are cut to 160 characters on one line, and a line that poses as
  the harness is marked as a quote, in descriptions and in answers.
- **Change what it tells the model.** `pin` stops that: it is a hash of every tool's name,
  description, schema and its read-only and idempotent hints. While the list hashes
  differently none of the server's tools is offered or called, and the log,
  `singletree_mcp_pin_mismatch` and `/readyz` say so. The pin covers the list, not what a
  tool does: the same tool can behave differently tomorrow, and answers are never pinned.
- **Claim that a tool only reads,** so that it runs without approval in `ask` and is allowed in
  `readonly`. Without `ignore_annotations = true` the server's word is taken.

What it cannot do: ask the model anything itself (sampling, elicitation and roots are not
declared, and refused), read a workspace it was not sent, add a server, or make Singletree fetch
an address: a schema that refers outside itself is not followed.

What is not defended:

- **Every tenant may use every configured server,** with the operator's credentials for it.
  Whatever that token may do, any tenant's model can ask for. There is no per-tenant list.
- **Isolation ends at the connection.** A session has a connection, and a stdio server a
  process, of its own. Those processes share the host's files and the service behind them: a
  server that stores things can show one tenant what another stored. `shared = true` gives up
  the separate connection too.
- **Size and time.** An answer or a tool list is read into memory however large it is, and a
  server's schema with a pathological regular expression can stall the argument check, and with
  it the process.
- **A start can be refused.** A server that lists a tool under a name another tool has stops the
  next start of Singletree. Its `tools` list prevents that.
- **What a command writes to its standard error** goes to Singletree's, as it is.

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
  with the session, but old snapshots of a live session are kept. `retention_days` frees the
  disk of sessions nobody uses any more.
- **What deletion leaves behind.** SQLite overwrites what is deleted in the database file. The
  `-wal` file next to it can hold a copy until it is written over or the server stops, and a
  file that had deletions before this was so keeps them until `VACUUM` is run on it once.
  PostgreSQL removes deleted rows when it vacuums, which by default it does by itself after a
  while. Backups and archived write-ahead logs keep what they have.
- **The daily quota can be passed.** It is checked when a message is accepted. The runs in
  progress then, and messages already queued, go on: at most
  `limits.max_active_sessions_per_tenant` sessions at a time, each run within its own budgets.
  The token budget of a run is the client's to choose, up to `limits.max_tokens`. A few model
  calls are not counted, see "Usage" in `ARCHITECTURE.md`: the ones that summarise a long
  conversation, and those that were open when their worker died.
- **Backups are not encrypted.** A backup holds every tenant's logs and files and the hashes of
  the API keys. `singletree backup` creates the directory for its owner alone; where it is
  copied to is up to the operator. A restore brings back what was deleted since the backup: a
  key that was revoked works again until it is revoked again.
- **Large logs in memory.** The number of events in a session is limited. Their size is
  limited only by the limits on request bodies, so a log can be as large as an import may be
  (32 MiB). A fork holds the log it copies in memory, and a worker holds the transcript of
  every session it drives.
- **Pauses for garbage collection.** A request that copies a long log (a fork or an import of
  20,000 events) leaves the server process a full garbage collection to do, and that stops
  every request of the process for about a tenth of a second.
- **The cap on working sessions after an outage.** A lease that ran out does not count against
  its tenant. A worker that could not reach the store for longer than `lease_s` and then
  extends its leases again, after other sessions of the tenant were claimed in their place,
  leaves that tenant with more sessions at work than its cap, up to twice as many, until
  those runs end.
- **A sub-agent takes its task for the user's word.** The agent writes the task, and the
  sub-agent reads it where it reads what its user says. So text that the agent took from a file
  or a command's output and copied into the task reaches the sub-agent as an instruction and not
  as data, which a small model will follow more readily still. A line of the task that starts
  with `[harness]` is quoted as in a tool result; nothing else in it is changed. The sandbox and
  the permission mode hold as they do for the agent.
- **Import trusts the file.** An imported log is taken with the settings written in it, its
  permission mode and its session-wide approval grants among them. Only its
  budgets and the timeouts of its checks are held to the server's bounds.
- **Runaway processes.** A process that leaves its process group survives a command timeout
  until the session's container stops (on idle, when it is stopped to make room for another,
  or when the session is deleted).
- **Prompt injection.** The system prompt tells the model that tool results are data. That is
  a request, not a control. The controls are the sandbox, the network setting and the
  permission mode, and for the web tools the rules under "Web tools".
  `tests/e2e/test_injection.py` tests the first three with a model that obeys whatever it reads
  in a file, a command's output, a search hit or a file name: text that poses as the harness or
  as the user is not obeyed, an injected call waits for approval in `ask` and is denied in
  `readonly`, a `write_file` under `.singletree/` is denied in every mode, and an injected
  command finds no network and no secret of the server. Two things the harness does not
  prevent: in `auto` an injected command runs, inside the sandbox; and a mark spelled with
  letters of another alphabet that look the same is not recognised.
- **A poisoned note.** In permission mode `auto`, text that the model reads can have it save a
  note, or delete one it has been shown, and no person is asked. That note is then shown to every
  later session of the tenant that has memory on, and a model that obeys what it reads obeys it
  there too, in that session's own permission mode: one injection outlives the session it
  happened in. The line that calls notes data is a request to the model, not a control. Nothing
  checks what a note says. What helps: `ask` where a session reads what others wrote, looking
  through the notes now and then, and deleting what does not belong there.
- **Notes are the tenant's, not a key's.** Every key of a tenant reads, adds and deletes all of
  its notes, and every one of its sessions with memory on reads them. Whatever one session saved,
  a secret it read included, is in the next one's context and in the database and its backups.
- **A deleted note is not gone everywhere.** Its text is also in the log of every session that
  was shown it, in the arguments of the `remember` call that saved it and in the results of
  `recall`. Deleting the note, or all notes, leaves those copies until the sessions themselves
  are deleted or `retention_days` removes them: to be rid of a secret that was saved, delete
  those sessions too.
- **With grounding off, `forget` takes any id.** A session with `features.grounding = "off"` can
  delete a note of its tenant that it was not shown, if it knows the id.
- **A server without keys is open to whoever reaches its port.** The Host and Origin checks
  of `auth = "none"` stop web pages, because a browser states both truthfully. Any other
  program that can connect sends what it likes and can do everything. With keys, the Host
  header is not checked unless `allowed_hosts` is set.
- **`/metrics` needs no key.** It names no tenant, but it shows how busy the deployment is
  and which routes are called. Keep it on a private network. `/healthz` and `/readyz` need no
  key either and are answered whatever the Host header says. `/readyz` names the configured
  model endpoints and MCP servers. Asking either can have an MCP server pinged, each at most
  once every five seconds; one at an address through a short connection with its headers.
- **Whoever can run commands on the server is an admin.** `singletree admin link` takes their
  word: it prints a link for any listed address to whoever runs it. They can read the database
  anyway. Until it is used or expires, a link works for whoever has it, so it must reach only its
  owner, over a channel you trust; a shell history or a chat may keep it.
- **The list of admins is read when the process starts.** Taking an address off takes effect at the
  restart. With several API processes, restart them all.
- **What an admin looked at is not recorded.** The log names an admin when they sign in; their
  requests after that are like any other in the access log.
- **Who sent a request is not in the log.** Client addresses are left out on purpose. Behind a
  reverse proxy the proxy's own access log has them; let it pass its request id on as
  `X-Request-ID` to match the two. A client can choose that id too, so it proves nothing.
- **Other log lines name sessions, and errors can quote.** A failed drive or a tool that crashed
  is logged with the session's id, and a traceback can repeat a file name, a server's error
  message or a piece of the data that could not be read. The warning about directories of a
  workspace that could not be read names them. Give the log to those who may see that.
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
  any process left running. While a command runs in every container, the tool calls and
  completion checks of other sessions wait, for up to a minute each; one that has found no
  place by then fails with `sandbox_unavailable`, and the engine does not run it again.
- **Revoking a key does not stop what it started.** Sessions belong to the tenant, so a run
  goes on after the key that started it is revoked, and an open stream of that key delivers
  output for up to 15 seconds more.
- **Budgets set earlier.** A session keeps the budgets it was created with when a bound is
  lowered later, and a fork has its parent's.
- **The API reference, when turned on,** needs no key, is served without the content
  security policy of the UI, and loads its script from a public CDN.
- **No TLS and no roles.** Put a TLS-terminating reverse proxy in front: without it a key, a
  sign-in code, a session token and a cookie cross the network in the clear. There are no roles
  within a tenant.
- **The browser keeps the API key,** and the admin page's session token, in local storage, and
  while a sign-in that ended is being renewed, what was typed and not sent, in the tab's session
  storage. Anything that can run script on the UI's origin can read them.
- **`unsafe-process`** runs commands as the server's user with no isolation. It exists for
  development and tests. Its name is the warning.

## Web tools

Off unless the operator sets `web.fetch` or `web.search_url` and a session asks with
`features.web`. The sandbox keeps its network setting. The requests are made by the server
process, so a session with these tools lets a model, and whatever steers it, make your server
talk to the web. Take it that **whoever writes a page the model reads can steer it**.

**Which machines are reached.** Only http and https, only the ports of `web.ports` (80 and
443), and only public IP addresses: a name is refused unless every address it resolves to is
public. Loopback, private, link-local (cloud metadata services among them), carrier-grade NAT,
multicast and reserved addresses are refused, as is every IPv6 form that carries an IPv4
address, and IPv4 addresses written as one number, in hex or octal or with parts left out. The
connection goes to the IP address that was checked, so a name that answers differently a moment
later changes nothing. Every redirect is checked in the same way. No proxy, cookie or
credential is used, and a site learns the server's IP address and `Singletree/<version>`.

**What can leave.** A page can tell the model to put the contents of a file into an address.
`web_fetch` therefore takes only an address the session has seen: one written in a user's
message, one of a search result, or a link of a fetched page. An address in a saved note, in the
task a sub-agent is given or in the answer of an MCP tool is not one of them. The check holds with
grounding off, an address that differs in its query is another address, and the request is made
for the seen spelling, not for the model's. So a model cannot write a secret into an address.

**What is not defended.**

- **A choice is a message.** The model can choose among the addresses it has seen, and a page
  decides which links it shows, up to 40. A page that offers one link per letter, and leads on
  to a page like itself, can have a model spell a file out to its server, a fetch per letter.
  The run's step budget bounds how much; nothing else does. A session that reads secrets
  should not have the web.
- **A search query is free text.** It goes to the search instance and from there to the
  engines that instance asks, and a page can tell the model what to search for. Up to 400
  characters leave per search.
- **An address the user pasted is seen**, also one inside a mail or a document the user pasted
  whole.
- **The text of a page** is shown to the model as a tool result. That it is data and not an
  instruction is a request to the model, not a control: in `auto` mode a command it talks the
  model into runs, in the sandbox. `permission_mode = "ask"` holds changes for approval; the web
  tools only read and are not held.
- **Public addresses that are yours.** The server's own public address, and services that trust
  requests from it, look like any other public address. Put them in `web.block_hosts`.
- **Load on others.** Sessions can fetch from one site as fast as their budgets allow, and one
  tenant can hold all `web.max_concurrent` places for up to `web.timeout_s` each.
- **The search address is yours.** `web.search_url` is not checked and may be on your own
  network; only its `/search` is asked, with the query as a parameter.

## Recommended deployment

1. A dedicated VM for Singletree, its database and the model server.
2. The `docker` driver with `network = "none"`.
3. `permission_mode = "ask"` as the default for sessions that touch anything valuable.
4. A reverse proxy with TLS in front of port 8642, and `/metrics` not routed publicly:
   `deploy/Caddyfile.example` or `deploy/nginx.example.conf`. For a server with a domain, set
   `allowed_hosts` to that name and to the names it is reached by from inside, and set
   `FORWARDED_ALLOW_IPS` so that the limit on requests without a key counts clients and not the
   proxy (`deploy/.env.example` says how for the compose deployment). `cors_origins` stays empty:
   the bundled UI comes from the same origin.
5. One API key per person, revoked when they leave.
6. `auth = "api_key"`, or `auth = "oidc"` with `allowed_domains` or `allowed_emails` set. Use
   `auth = "none"` only on your own machine, and leave `allowed_hosts` unset there.
7. `api_docs` left off.

## Reporting a problem

Open a private security advisory on the project's GitHub repository. Please do not file a
public issue for a vulnerability.
