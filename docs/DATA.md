# What a deployment stores

Singletree is self-hosted. The project runs no service, receives nothing from your server, and has
no privacy policy of its own. Whoever runs a deployment decides who uses it and is responsible for
what it keeps about them. This page is the inventory such an operator needs to tell their own users
what is kept. It describes what the code does. It is not legal advice.

`docs/SECURITY.md` says who can reach what. `docs/OPERATIONS.md` has the commands named here.

## What the server stores

| What | Where | What is in it |
|---|---|---|
| Tenants | database, `tenants` | an id, the name the operator gave, the person's email address if the operator set one, the time it was created |
| Sign-in links of the admin page | database, `admin_codes` | until the link is used or runs out: the SHA-256 of its code, the admin's email address, until when it works |
| Sign-ins to the admin page | database, `admin_sessions` | for each browser signed in: the SHA-256 of its token, the admin's email address, when it signed in and until when |
| API keys | database, `api_keys` | an id, the tenant, the label the operator gave, the first 10 characters, a SHA-256 hash, the time it was created, the last day it was used. The key itself is shown once and not stored. |
| Sessions | database, `sessions` | an id, the tenant, the title, the settings (an extra system prompt among them), times, which session it was forked from |
| Session logs | database, `events` | everything that happened in a session, with its time: see below |
| Usage | database, `tenant_usage` | for each tenant and day (UTC): how many sessions were created, how many runs were started and how they ended, and how many tokens they used. No text and no session ids. |
| Deletions in progress | database, `deleted_sessions` | the ids of a deleted session and its tenant, and the time, until its files are removed too |
| Message ids | database, `appends` | the id of each message, so that one sent twice is stored once |
| Output in progress | PostgreSQL only, `bus_inflight` | the text of an answer while the model writes it. It is deleted when the call ends. |
| Workspaces | `sandbox.root`, one directory per session | the files the session made or changed. Tool output that was too long for the log is there in full, under `.singletree/outputs/`. |
| Snapshots | `sandbox.root/.snapshots` | the workspace as it was after each tool call that could change it |
| Session containers | the Docker daemon | the ids of the session and the tenant as labels, and whatever a command left in `/tmp` until the container stops |
| Logs | stderr of the process | see below |
| Backups | where the operator puts them | all of the database, except who is signed in to the admin page and the links not used yet, and all session files. **They are not encrypted.** |

The database is one file for SQLite (`data/singletree.db` by default, with a `-wal` and a `-shm`
file beside it while the server runs) or the PostgreSQL database that `database_url` names.

**A session log holds the whole conversation.** That is the user's messages and completion checks,
the model's answers, its reasoning and its raw output where that differs, every tool call with its
arguments (so the full text of a file the agent wrote), the output of commands and files that were
read, approvals with their notes, errors, token counts and timings. Whatever a user types or lets
the agent read ends up in it, in plain text.

**All keys of a tenant see the same sessions.** People who must not read each other's sessions need
a tenant each.

**What it does not ask for.** Singletree has no accounts for its users, so it stores no password,
and no name or email address except what an operator writes: a tenant's name and email, a key's
label, and the addresses in `admin.emails`. It neither stores nor logs client addresses. It holds
the address of a request without a valid key, or with a sign-in code that was refused, in memory
for a minute or two, to limit how many of them one address may send.

**Who sees it.** The admin page, when it is on, shows every tenant's name, email, key labels and
usage, and nothing of what is in a session, to the people whose addresses are in `admin.emails`.

### Logs

At the default level the server writes one line per request: method, route template, status,
duration and request id. It leaves out the path, the query string, the key and the client's address.
Other lines name sessions, workers, endpoints and tools by id or name.

A sign-in to the admin page writes one line more, `admin sign-in`, with the admin's email address,
`outcome=ok` and the request id. A code that is refused writes one with `outcome=refused` or
`limited` and the request id, and no address. Neither holds the code or the session token.

Messages, answers and file contents are not logged on purpose. But a line about an error has a
traceback, and that can quote a file name, a server's error message or a piece of the data that
could not be handled. A warning about directories that could not be read names them. Treat the log
as you treat the sessions.

A reverse proxy keeps a log of its own. It usually has client addresses, paths (which hold session
ids) and query strings (which can hold the name of a workspace file).

## What the browser stores

The web interface sets no cookies. It keeps six entries in the browser's `localStorage`:

| Key | What |
|---|---|
| `singletree.connection` | the server's address and **the API key, in plain text** |
| `singletree.theme` | `light` or `dark`, when one was chosen |
| `singletree.checks` | the completion checks set for each session: names and shell commands |
| `singletree.rail` | whether the sidebar is shown |
| `singletree.singleKeys` | whether single-key shortcuts are on |
| `singletree.admin` | on a browser signed in to the admin page: **the session token, in plain text**, the admin's email address and when the sign-in ends. It is removed at sign-out and when the server no longer takes it. |

They stay until the site's data is cleared in the browser. The key alone goes when the field is
emptied and saved under **Connection**. On a shared computer, clear the site's data after use.

Every answer of the API is marked `no-store`, so the browser keeps no copy of a session in its
cache.

## What leaves the machine

- **To the model servers you configure.** Each model call sends the system prompt and the
  conversation so far, tool output included, to the endpoint's `base_url`. With a `fallback`, that
  server gets the same. If either belongs to someone else, your users' sessions go to them.
- **From the sandbox**, nothing with `network = "none"`, the default. With `network = "bridge"` a
  command can send what it likes.
- **Telemetry**: none. The server makes no other requests of its own.
- **From the web interface**, nothing to third parties: scripts, styles and fonts come from the
  server itself, and its content security policy allows no other source. A link in an answer opens
  another site only when the user follows it.
- **From the API reference**, if you turn it on with `api_docs = true`: the visitor's browser loads
  scripts and styles from `cdn.jsdelivr.net` and an icon from `fastapi.tiangolo.com`, and `/redoc`
  loads fonts from `fonts.googleapis.com`. Those hosts see the visitor's address. It is off by
  default.

The compose deployment also downloads images from their registries and, on the first start, the
model from Hugging Face. That says nothing about your users.

## How long it is kept, and how it is deleted

Nothing expires by itself unless the operator sets `retention_days`. Then the server deletes a
session, with everything that belongs to it, once its log has not grown for that many days.

| What | Kept until | How to delete it |
|---|---|---|
| A session with its log, workspace, snapshots and container | someone deletes it, or it has been idle for `retention_days` | **Delete** in the interface, or `DELETE /v1/sessions/{id}`. The interface deletes a session together with its forks and what it was forked from. The API deletes the one session, and its forks keep their own copies of the log and the files. |
| An API key | it is revoked or rotated | `singletree keys revoke ID` deletes its row. Its sessions belong to the tenant and stay. |
| Usage | its tenant is deleted. Deleting sessions does not change it. | with the tenant |
| A tenant | the operator deletes it | `singletree tenants delete ID` deletes its keys, its sessions with all their files and containers, its usage, its name and its email |
| A tenant's email | it is cleared, or the tenant is deleted | `singletree tenants email ID`, without an address |
| A sign-in to the admin page, and a link to it | it runs out (`admin.session_hours`, the link's minutes), is used (a link), is signed out, or its address leaves `admin.emails` | **Sign out** on the page, or `singletree admin signout EMAIL`. The row of one that ran out opens nothing and goes at the next sign-in. |
| What a command left in `/tmp` | the container stops: after 15 minutes without use (`sandbox.idle_stop_s`), or earlier when another session needs the place | |
| Logs | whatever keeps stderr drops them. The compose file sets no limit: Docker keeps a container's log until the container is replaced or removed. | remove the container, or set a limit for Docker's logging driver |
| Backups | the operator deletes them | delete the directory |
| Everything | | stop the server, then delete the database and `sandbox.root` |

A user can delete all their sessions but not the tenant itself: for that they have to ask the
operator. They can take a copy first: `GET /v1/sessions/{id}/export` gives the log of a session as
JSON lines, and the files panel its files.

A deleted session is gone from the database at once and nobody can open it any more. Its files and
its container are removed right after that. If that fails, because Docker does not answer, say, the
server tries again when it starts and every hour.

**What a deletion does not reach:**

- Backups made before it. A restore brings back what was deleted since.
- Copies of the log lines about it, which name the session by id.
- For a while, the disk. PostgreSQL keeps deleted rows in its files until it vacuums, which it does
  by itself. SQLite overwrites them in the database file at once, but the `-wal` file beside it can
  hold a copy until it is written over or the server stops. A new backup does not contain them.
- In a SQLite file, what an earlier version deleted: overwriting began on 27 December 2026. Run
  `VACUUM` once on a file that is older, with the server stopped. The connection has to switch
  overwriting on first, or the rewrite can carry old copies along:
  `python3 -c "import sqlite3; d = sqlite3.connect('data/singletree.db'); d.execute('PRAGMA secure_delete = ON'); d.execute('VACUUM')"`
- What a model server was sent. llama.cpp keeps the last prompt of each slot in memory; what someone
  else's server keeps is for them to say.

## What your own notice and terms should cover

If other people use your deployment, they should be able to read, in your words:

1. Who runs it, and how to reach you.
2. What is kept: sessions in full, files, keys as hashes, logs, backups. The tables above are the
   list.
3. What it is for, and that you and whoever administers the machine can read it.
4. Who else sees sessions: people with a key of the same tenant, and the operator of any model
   server or host that is not yours. With the admin page on, who sees names, emails and usage.
5. How long sessions, logs and backups are kept.
6. How to get a copy and how to have data deleted, what that does not reach, and how long backups go
   on holding it.
7. That the browser stores the API key, and what to do on a shared computer.
8. What people may run on it, what they should not put into it (other people's data, secrets), and
   what happens when a key is misused.
9. That the model can be wrong and that commands it chooses run in a sandbox, and what you promise
   about availability, if anything.

Which of these the law asks of you, and in what form, depends on where you and your users are. Ask
someone who knows.
