# What a deployment stores

Singletree is self-hosted. The project runs no service, receives nothing from your server, and has
no privacy policy of its own. Whoever runs a deployment decides who uses it and is responsible for
what it keeps about them. This page is the inventory such an operator needs to tell their own users
what is kept. It describes what the code does. It is not legal advice.

`docs/SECURITY.md` says who can reach what. `docs/OPERATIONS.md` has the commands named here.

## What the server stores

| What | Where | What is in it |
|---|---|---|
| Tenants | database, `tenants` | an id, a name, the person's email address if there is one, the time it was created. Name and email are what the operator typed, or what the identity provider said at the person's first sign-in. |
| Sign-in links of the admin page | database, `admin_codes` | until the link is used or runs out: the SHA-256 of its code, the admin's email address, until when it works |
| Sign-ins to the admin page | database, `admin_sessions` | for each browser signed in: the SHA-256 of its token, the admin's email address, when it signed in and until when |
| Sign-ins through an identity provider | database, `browser_sessions` | for each browser signed in: the SHA-256 of its token, the tenant, the person's email address and name, whether the provider says the address is verified, when it signed in and until when |
| Sign-ins under way | database, `signin_states` | from the moment a sign-in begins until the browser comes back, good for 10 minutes: the SHA-256 of its one-time value and of the browser's cookie, a nonce, a PKCE verifier, the page to return to, until when |
| API keys | database, `api_keys` | an id, the tenant, the label the operator gave, the first 10 characters, a SHA-256 hash, the time it was created, the last day it was used. The key itself is shown once and not stored. |
| Sessions | database, `sessions` | an id, the tenant, the title, the settings (an extra system prompt and the features that are on among them), times, which session it was forked from |
| Session logs | database, `events` | everything that happened in a session, with its time: see below |
| Notes of the memory tools | database, `notes` | an id, the tenant, the text, whether the model or the user wrote it, the session the model saved it in, the time |
| Usage | database, `tenant_usage` | for each tenant and day (UTC): how many sessions were created, how many runs were started and how they ended, and how many tokens they used. No text and no session ids. |
| Deletions in progress | database, `deleted_sessions` | the ids of a deleted session and its tenant, and the time, until its files are removed too |
| Message ids | database, `appends` | the id of each message, so that one sent twice is stored once |
| Output in progress | PostgreSQL only, `bus_inflight` | the text of an answer while the model writes it. It is deleted when the call ends. |
| Workspaces | `sandbox.root`, one directory per session | the files the session made or changed. Tool output that was too long for the log is there in full, under `.singletree/outputs/`. |
| Snapshots | `sandbox.root/.snapshots` | the workspace as it was after each tool call that could change it |
| Session containers | the Docker daemon | the ids of the session and the tenant as labels, and whatever a command left in `/tmp` until the container stops |
| Logs | stderr of the process | see below |
| Backups | where the operator puts them | all of the database, except who is signed in (to the admin page or through a provider), the sign-ins under way and the links not used yet, and all session files. **They are not encrypted.** |

The database is one file for SQLite (`data/singletree.db` by default, with a `-wal` and a `-shm`
file beside it while the server runs) or the PostgreSQL database that `database_url` names.

**A session log holds the whole conversation.** That is the user's messages and completion checks,
the model's answers, its reasoning and its raw output where that differs, every tool call with its
arguments (so the full text of a file the agent wrote), the output of commands and files that were
read, approvals with their notes, errors, token counts and timings. Whatever a user types or lets
the agent read ends up in it, in plain text.

With the features that add tools, a log also holds the addresses and the text of web pages that were
read, search queries and their results, the descriptions of the tools the session was offered, what
MCP tools were sent and what they answered, the notes the session was shown, saved or recalled, and
what a sub-agent was asked, did and answered.

**All keys of a tenant see the same sessions and notes.** So does a person who signs in with the
tenant's email address. People who must not read each other's sessions need a tenant each.

**What it does not ask for.** Singletree stores no password. It has a name or an email address only
where the operator writes one (a tenant's name and email, a key's label, `admin.emails` and the
lists of who may sign in) or where the identity provider gives it at a sign-in. Of what the provider
says about a person, it keeps the address, the name and whether the address is verified, and it
keeps no token of the provider's. It neither stores nor logs client addresses. It holds the address
of a request without a valid key, of a sign-in code that was refused, and of a sign-in that is begun
or fails, in memory for a minute or two, to limit how many of them one address may send.

**Who sees it.** The admin page, when it is on, shows every tenant's name, email, key labels and
usage, and nothing of what is in a session or a note, to the people whose addresses are in
`admin.emails`.

### Logs

At the default level the server writes one line per request: method, route template, status,
duration and request id. It leaves out the path, the query string, the key and the client's address.
Other lines name sessions, workers, endpoints and tools by id or name.

A sign-in to the admin page writes one line more, `admin sign-in`, with the admin's email address,
`outcome=ok` and the request id. A code that is refused writes one with `outcome=refused` or
`limited` and the request id, and no address. Neither holds the code or the session token.

A sign-in through an identity provider writes a line `sign-in`. One that works has the person's
email address. One that is refused because the address is not let in, or is not verified, **has the
address too**. None holds the cookie, the one-time code or a token of the provider's.

Lines about MCP servers name the server and its tools. What a server that runs as a command writes
to its standard error goes into the log as it wrote it.

Messages, answers and file contents are not logged on purpose. But a line about an error has a
traceback, and that can quote a file name, a server's error message or a piece of the data that
could not be handled. A warning about directories that could not be read names them. Treat the log
as you treat the sessions.

A reverse proxy keeps a log of its own. It usually has client addresses, paths (which hold session
ids) and query strings (which can hold the name of a workspace file, or the one-time code of a
sign-in).

## What the browser stores

With `auth = "oidc"` the server sets two cookies. Scripts cannot read them (`HttpOnly`), they are
`SameSite=Lax`, and over https they are `Secure` and their names begin with `__Host-`. Without a
provider there is no cookie.

| Cookie | What | Lasts |
|---|---|---|
| `singletree_signin` | a random secret that ties a sign-in under way to this browser | 10 minutes |
| `singletree_session` | **the sign-in's token**: whoever holds it is signed in as the person | `oidc.session_hours`, or until sign-out |

The interface keeps up to eight entries in the browser's `localStorage`:

| Key | What |
|---|---|
| `singletree.connection` | the server's address and **the API key, in plain text** |
| `singletree.theme` | `light` or `dark`, when one was chosen |
| `singletree.checks` | the completion checks set for each session: names and shell commands |
| `singletree.rail` | whether the sidebar is shown |
| `singletree.singleKeys` | whether single-key shortcuts are on |
| `singletree.admin` | on a browser signed in to the admin page: **the session token, in plain text**, the admin's email address and when the sign-in ends. It is removed at sign-out and when the server no longer takes it. |
| `singletree.choose` | a mark that the next sign-in should ask the provider to offer its accounts, set by a sign-out or a refused account |
| `singletree.admin.held` | a mark that the admin page should not sign the person in again by itself after they signed out of it |

When a sign-in ends while the page is open, the interface also keeps one entry, `singletree.kept`,
in the tab's `sessionStorage`: **what was typed and not sent**, and the page that was open. It goes
when the words are back in the message box, at sign-out, or with the tab.

The settings and the key stay until the site's data is cleared in the browser. The key alone goes
when the field is emptied and saved under **Connection**. On a shared computer, sign out, and clear
the site's data after use.

Every answer of the API is marked `no-store`, so the browser keeps no copy of a session in its
cache.

## What leaves the machine

- **To the model servers you configure.** Each model call sends the system prompt and the
  conversation so far, tool output included, to the endpoint's `base_url`. With a `fallback`, that
  server gets the same. If either belongs to someone else, your users' sessions go to them.
- **From the sandbox**, nothing with `network = "none"`, the default. With `network = "bridge"` a
  command can send what it likes.
- **To the identity provider**, with `auth = "oidc"`. The browser is sent there with the client id,
  the address to come back to and one-time values. The server fetches the provider's description and
  keys, trades the one-time code for a token (with the client secret, if there is one), and may ask
  the provider's userinfo address. So the provider learns who signs in to your deployment, and when.
- **To web sites**, with `web.fetch`: a request for each page a session reads, from the server's IP
  address, under the name `Singletree/<version>`, with no cookie and no credential. The addresses
  are ones a user wrote or a search or a page showed. Your DNS resolver sees the host names.
- **To the search instance**, with `web.search_url`: the query, which the model wrote, up to 400
  characters. The instance passes it on to the search engines it uses.
- **To MCP servers** you configure: the arguments of each call, which can hold anything the model
  has read, and the headers you configured. A server that runs as a command is on your machine and
  can send anything anywhere.
- **Telemetry**: none. The server makes no requests of its own beyond those on this list.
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

Sign-ins and sign-in links run out. Nothing else expires by itself unless the operator sets
`retention_days`. Then the server deletes a session, with everything that belongs to it, once its
log has not grown for that many days.

| What | Kept until | How to delete it |
|---|---|---|
| A session with its log, workspace, snapshots and container | someone deletes it, or it has been idle for `retention_days` | **Delete** in the interface, or `DELETE /v1/sessions/{id}`. The interface deletes a session together with its forks and what it was forked from. The API deletes the one session, and its forks keep their own copies of the log and the files. |
| An API key | it is revoked or rotated | `singletree keys revoke ID` deletes its row. Its sessions belong to the tenant and stay. |
| Usage | its tenant is deleted. Deleting sessions does not change it. | with the tenant |
| A note | its tenant deletes it, or the tenant is deleted. Neither `retention_days` nor deleting the session that saved it removes it. | the **Memory** page of the interface, or `DELETE /v1/memories/{id}` (`DELETE /v1/memories` for all) with a key or a sign-in of the tenant. Copies in session logs stay, see below. |
| A tenant | the operator deletes it | `singletree tenants delete ID` deletes its keys, sign-ins and notes, its sessions with all their files and containers, its usage, its name and its email |
| A tenant's email | it is cleared, or the tenant is deleted | `singletree tenants email ID`, without an address |
| A sign-in through a provider | it runs out (`oidc.session_hours`), is signed out, its address is no longer let in, or the tenant is deleted | **Sign out** in the interface, `singletree signins end EMAIL`, or `singletree admin signout EMAIL`. The row of one that ran out opens nothing and goes at the next sign-in. |
| A sign-in under way | the browser comes back, or for 10 minutes | a row left over goes when the next sign-in begins |
| A sign-in to the admin page, and a link to it | it runs out (`admin.session_hours`, the link's minutes), is used (a link), is signed out, or its address leaves `admin.emails` | **Sign out** on the page, or `singletree admin signout EMAIL`. The row of one that ran out opens nothing and goes at the next sign-in. |
| What a command left in `/tmp` | the container stops: after 15 minutes without use (`sandbox.idle_stop_s`), or earlier when another session needs the place | |
| Logs | whatever keeps stderr drops them. The compose file sets no limit: Docker keeps a container's log until the container is replaced or removed. | remove the container, or set a limit for Docker's logging driver |
| Backups | the operator deletes them | delete the directory |
| Everything | | stop the server, then delete the database and `sandbox.root` |

A user can delete all their sessions and notes but not the tenant itself: for that they have to ask
the operator. They can take a copy first: `GET /v1/sessions/{id}/export` gives the log of a session
as JSON lines, the files panel its files, and `GET /v1/memories` the notes.

**Deleting a note does not delete the copies of its text.** It is written into the log of every
session that was shown the note, saved it or recalled it. Those copies go when those sessions are
deleted, forks among them, or when `retention_days` removes them. To be rid of something that should
not have been saved, delete those sessions too.

A deleted session is gone from the database at once and nobody can open it any more. Its files and
its container are removed right after that. If that fails, because Docker does not answer, say, the
server tries again when it starts and every hour.

**What a deletion does not reach:**

- Backups made before it. A restore brings back what was deleted since.
- Copies of the log lines about it, which name the session by id, or a person by email address.
- What an identity provider knows: the account, that it was used with your deployment, and when.
  Singletree does not tell it about a deletion. And a person who is still let in gets a new, empty
  tenant at their next sign-in.
- What web sites, the search instance and MCP servers were sent, and what an MCP server stored.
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
2. What is kept: sessions in full, files, notes, keys and sign-ins as hashes, logs, backups. The
   tables above are the list.
3. What it is for, and that you and whoever administers the machine can read it.
4. Who else sees sessions: people with a key of the same tenant, and the operator of any model
   server or host that is not yours. With the admin page on, who sees names, emails and usage. With
   sign-in, the web tools or MCP servers on, what goes to the identity provider, to web sites, to the
   search service and to each MCP server.
5. How long sessions, logs and backups are kept.
6. How to get a copy and how to have data deleted, what that does not reach, and how long backups go
   on holding it.
7. That the browser stores the API key or a sign-in cookie, and what to do on a shared computer.
8. What people may run on it, what they should not put into it (other people's data, secrets), and
   what happens when a key is misused.
9. That the model can be wrong and that commands it chooses run in a sandbox, and what you promise
   about availability, if anything.

Which of these the law asks of you, and in what form, depends on where you and your users are. Ask
someone who knows.
