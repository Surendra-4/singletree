# Running a deployment

For the person who runs a Singletree server: starting it, watching it, backing it up, moving it to a
new version and back. What the sandbox protects and what it does not is in `docs/SECURITY.md`. What
is stored about your users is in `docs/DATA.md`.

The compose commands on this page were run on a GitHub runner with the scripted model (26 December
2026), an upgrade from an older build and the way back among them. The first start and the smoke
check were run with the llama.cpp service too (27 December 2026), with a 0.8B model on a CPU:
`docs/RESULTS.md`, "Deployment". The release workflow has run for 0.1.0 (28 December 2026), for
0.2.0 (29 December 2026), for 0.2.1 (1 January 2027) and for 0.2.2 (2 January 2027).
Not tried: a certificate from a real authority, Prometheus with an Alertmanager, a restored copy
served on a second machine, and a deployment started from the released images.

Sign-in through a provider, the web tools, memory, sub-agents and the MCP client came with 0.2.0.
The upgrade from 0.1.0 was done once on a running deployment (29 December 2026): one process on
SQLite, outside compose. There the web tools read one real page, and memory, a sub-agent and an MCP
server from the test suite were each used once with the stand-in model: `docs/RESULTS.md`,
"Deployment". Not tried: sign-in against a real provider, a real SearXNG, a third-party MCP server,
the new settings and commands under compose, and the upgrade on PostgreSQL.

Run the commands from the repository root. They expect this variable, so that they need not name the
compose file each time:

```sh
export COMPOSE_FILE=deploy/docker-compose.yml
```

## First start

You need Docker with Compose, on Linux. The stack is the server, PostgreSQL and a llama.cpp server.

```sh
cp deploy/.env.example deploy/.env     # set POSTGRES_PASSWORD, DOCKER_GID and IMAGE_TAG
sudo install -d -o 10001 -g 10001 /var/lib/singletree/data/workspaces
docker build -t singletree-sandbox:<IMAGE_TAG> -f deploy/sandbox.Dockerfile deploy
docker compose up -d --build
```

Set `IMAGE_TAG` to a name of your own for this version, such as the date or the commit. Going back
later depends on it.

The first start downloads the model, and the server starts only when the model is loaded.
`docker compose up` waits for that and says `llama-1 Waiting`, which can take many minutes. In
another terminal `docker compose ps` shows where it is.

The model is Qwen3.5-4B in four slots unless `LLAMA_HF_REPO`, `LLAMA_SLOTS` and `LLAMA_CTX_SIZE` in
`deploy/.env` say otherwise. llama.cpp uses every core of the machine; `LLAMA_THREADS` sets how many
threads it takes. To keep the rest of the machine out of its reach, limit the container as well, in
a file of your own (see "Configuration"):

```yaml
services:
  llama:
    cpus: 2      # with LLAMA_THREADS=2: llama.cpp does not see this limit by itself
```

If the server does not stay up, `docker compose logs singletree` says why. It refuses to start when
an option is wrong, when the sandbox image is missing, and when Docker cannot isolate a command.

Then make a tenant and a key. The first command prints the tenant's id. The second prints the key,
which is not shown again:

```sh
docker compose exec singletree singletree tenants create me
docker compose exec singletree singletree keys create --tenant <tenant id> --label laptop
```

The interface and the API are at http://127.0.0.1:8642. The port is open on this machine only.

**Without a model**, to look around or to try a deploy, add the second compose file. The scripted
model answers and no llama.cpp runs:

```sh
export COMPOSE_FILE=deploy/docker-compose.yml:deploy/docker-compose.scripted.yml
```

**Without compose**, `singletree serve --config singletree.toml` runs one process with SQLite; the
README's quick start shows it. The other commands on this page then are `uv run singletree ...` with
the same `--config`, run in the same directory and as the same user as the server.

## Configuration

- `deploy/.env.example` explains every variable of the compose file: the image tag, the port, the
  names the server answers to, the workspace directory, the admin page, sign-in through a provider,
  the model and its threads.
- `deploy/singletree.example.toml` explains every option of the server, with its default. Each can
  also be set from the environment: `SINGLETREE_LOG_FORMAT`,
  `SINGLETREE_LIMITS__REQUESTS_PER_MINUTE`.

The compose file sets only a few options. Put others into a file of your own, for example
`deploy/local.yml`, and add it to `COMPOSE_FILE` after the others, with a colon:

```yaml
services:
  singletree:
    environment:
      SINGLETREE_LOG_FORMAT: json
    logging:
      options: { max-size: 50m, max-file: "5" }
```

`docker compose up -d --no-build` applies a change. It replaces the container, and its old log goes
with it. An option that does not exist stops the server at startup, and the log names it.

## After every deploy: the smoke check

`singletree smoke` sends one message through the running deployment, the way a client does, and
deletes the session afterwards. It needs a key; a tenant of its own keeps it out of anyone's session
list.

```sh
export SMOKE_KEY=<key>
docker compose exec -T -e SMOKE_KEY singletree singletree smoke --url http://127.0.0.1:8642
```

```
ok  health (0.01 s)
ok  readiness (0.02 s)
ok  create a session (0.01 s)
ok  post a message (0.01 s)
ok  wait for the run (0.69 s)
ok  read the events back (0.01 s)
ok  delete the session (0.07 s)
```

It stops at the first step that fails, says what is wrong (`singletree: failed: readiness: ...`) and
exits with 1. Behind a proxy, run it from another machine with the public address too: it follows
the event stream, so it also finds a proxy that holds the stream back.

The times are from the scripted model. A run that takes longer than 300 seconds counts as a failure;
`--timeout-s` changes that. **With a small model on a CPU pass `--timeout-s 900`.** Such a model does
not always do what the message asks, which is to answer with one word and use no tools. With
Qwen3.5-0.8B on 2 threads the check passed three times out of three, and the run took 381, 7 and 55
seconds: in the first the model called tools all the same and once wrote until the output limit.

## Health, readiness and uptime

Both answer `GET` and `HEAD`, need no key, and answer whatever host name they are asked under.

| Path | 200 means | 503 means |
|---|---|---|
| `/healthz` | the process answers | its worker loop has died: it takes messages and works on none. Restart it. |
| `/readyz` | the server can do its work | the database (`store`), the Docker daemon (`sandbox`) or a model server (`model:<name>`) with no working fallback does not answer. The body says which. |

**Point an uptime monitor at `https://<your domain>/readyz`**, once a minute, from another machine.
That covers the domain, the certificate and the proxy as well. Two things to know: `/readyz` stays
200 while a `fallback` serves in place of an endpoint that is down, so read its body or have the
alert `SingletreeNotReady` tell you; and that body names your endpoints to whoever asks.

The body also has a check `mcp:<name>` for each MCP server you configured, and so names them too.
Such a check never turns `/readyz` to 503. What it asks the server is in "MCP servers".

The image has a Docker health check on `/healthz`. Docker marks the container `unhealthy` when it
fails, but does not restart it. The alert `SingletreeWorkerStopped` is there to tell you.

## Logs

The server logs to stderr:

```sh
docker compose logs --since 1h -f singletree
```

- `log_format` is `text`, or `json` for one object per line. `log_level` is `debug`, `info` (the
  default), `warning` or `error`.
- Each request answered gives one line, with method, route template, status, duration and request
  id. Health, readiness and metrics requests that went well appear only at `debug`.
- Every answer carries its id in `X-Request-ID`, and a 500 names it in its message. Search the log
  for it: every line written for that request has the same `request_id`. A proxy can send an id of
  its own.
- A bug is logged once, as `unhandled error`, with the traceback.

Paths, query strings, keys, client addresses and the text of sessions are left out on purpose. A
traceback can still quote some of them, so do not post a log unread. Client addresses are in the
reverse proxy's log.

Email addresses are in the log. A line `sign-in`, for a sign-in through a provider, has the address
when it works and when the address is refused. A line `admin sign-in`, for the admin page, has it
when it works. What an MCP server that runs as a command writes to its standard error is in this log
too, as it wrote it.

Docker keeps a container's log without a limit unless you set one, as in the example above.

## Metrics and alerts

`/metrics` serves Prometheus metrics; `docs/ARCHITECTURE.md` lists them. It needs no key, so both
example proxies answer 404 for it. These came with 0.2.0:

| Metric (`singletree_...`) | Labels | What it counts or says |
|---|---|---|
| `signins_total` | `outcome` | sign-ins through the provider: `ok`, or why one was refused |
| `delegations_total` | `outcome` | sub-agents that ended, by how |
| `mcp_calls_total` | `server`, `outcome` | calls of MCP tools |
| `mcp_connection_failures_total` | `server` | connections that could not be made or did not last |
| `mcp_pin_mismatch` | `server` | 1 while a server's tools differ from its pin |
| `ready` | `check` | now also has a `mcp:<name>` for each MCP server |

The web and memory tools have no metrics of their own. They are in `tool_call_seconds` and
`tool_failures_total`, by tool name.

Run Prometheus on the same machine or on a private network:

```sh
cp -r deploy/prometheus ~/prometheus && cd ~/prometheus
mv prometheus.example.yml prometheus.yml      # set the address of each process
prometheus --config.file=prometheus.yml
```

With `ALLOWED_HOSTS` set, the name in the scrape address must be one of them.

**You choose where alerts go.** The `alerting` block of the example is commented out. Until you run
an Alertmanager with a receiver (mail, chat, a pager) and name it there, a firing alert shows only
on Prometheus's own `/alerts` page. And a Prometheus on the same machine cannot report that the
machine is gone. That is what the uptime monitor is for.

The rules are in `deploy/prometheus/alerts.yml`. Their thresholds are estimates for a small
deployment, not taken from a real one: change them to what is normal for yours.

| Alert (`Singletree...`) | Severity | What it means | First |
|---|---|---|---|
| `Down` | critical | no answer to the scrape for 2 minutes | look at `docker compose ps` and the log, restart |
| `NotReady` | critical | a part has not answered for 2 minutes; the label `check` names it. MCP servers are not counted here | restart or repair that part |
| `McpServerAway` | warning | for 10 minutes, an MCP server has not answered a ping or given its tool list, or its list differs from the pin | `singletree mcp list` says which. One kind of dead server it does not notice, see "MCP servers" |
| `WorkerStopped` | critical | messages are taken and not worked on | restart; the log line `the worker loop crashed` has the reason |
| `ServerErrors` | critical | over 5% of requests answered 5xx | 500: `unhandled error` in the log. 503: overload, or no sandbox |
| `ModelErrors` | critical | over 10% of the calls to an endpoint fail | the model server's log; the metric's `outcome` label has the kind |
| `StoreOverloaded` | critical | no database connection came free in time, callers got 503 | the load and slow queries of PostgreSQL |
| `UnhandledError` | warning | a request met a bug | the traceback in the log, by request id |
| `SlowRequests` | warning | 1 request in 20 takes over 2 seconds to begin its answer | the server's CPU and the database, not the model |
| `ModelHangs` | critical | calls to an endpoint time out and none was answered for 15 minutes | restart the model server; see "When the model server is down" |
| `ModelSlowToStart` | warning | first token after more than 30 seconds for 1 call in 20 | long prompts, or more slots than the machine can feed |
| `ModelSlow` | warning | 1 call in 20 takes over 3 minutes | raise the threshold if the model is just slow |
| `QueueWait` | warning | calls wait over 30 seconds for a slot on average | more slots, or a lower `limits.max_active_sessions_per_tenant` |
| `WorkerFailures` | warning | the worker failed more than 3 times in 10 minutes | the traceback in the log; `loop`, `heartbeat` and `settle` point to the database |
| `SessionPoisoned` | warning | a session failed five times in a row and is parked until its user writes again | the `drive failed` lines before `session poisoned` in the log |
| `SandboxesFull` | warning | all `sandbox.max_running` containers are in use for 10 minutes | raise it if the host has the memory, or lower `sandbox.idle_stop_s` |

For performance over time, plot `singletree_http_request_seconds`,
`singletree_model_first_token_seconds`, `singletree_model_call_seconds` and
`singletree_tool_call_seconds`.

## Backup

A backup is the database and all session files. The server may be running.

```sh
sudo install -d -o 10001 -g 10001 -m 700 /srv/backups      # once
docker compose run --rm --no-deps -v /srv/backups:/backups singletree backup /backups/2026-12-27
```

```
backed up to /backups/2026-12-27
database: postgres, schema version 14
rows: tenants 2, api_keys 2, sessions 2, events 32, appends 2, tenant_usage 2, deleted_sessions 0, notes 0
files: 6 (272 bytes)
```

- Name a new directory each time. The command refuses one that is not empty and exits with 1.
- `backup.json` is written last. A directory without it is an unfinished backup; delete it.
- A line `left out from ses_...` counts what could not be copied: special files, files the server
  may not read, directories nested over 128 deep. `deleted while the backup was made` names sessions
  that a restore will not bring back.
- **It is not encrypted**, and it holds everything your users wrote. Encrypt it where you copy it
  to.
- Copy it to another machine with a tool that keeps hard links (`rsync -aH`, `tar`), or it grows.
- It does not hold `deploy/.env`, your configuration, a `profiles_dir` or the models. Keep those
  yourself.
- It does not hold who is signed in, to the admin page or through a provider. After a restore
  nobody is: people sign in again. An admin link made before it does not work: make a new one.
- It does hold the notes of the memory tools.
- Nothing deletes old backups, and nothing makes one by itself. Put the command into cron.
- One limit: a fork made in the instant before the database is copied can lack some of its recorded
  points in that backup.

## Restore

Stop the server, restore, start it, check it:

```sh
docker compose stop singletree
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/2026-12-27 --replace
docker compose up -d --no-build
```

It prints `restored the backup of <time>` and the same counts as the backup. Then run the smoke
check.

- `--replace` overwrites what is there. Leave it out on a new machine: the command then refuses to
  touch a database or a workspace directory that holds data.
- It refuses to run while a server is connected, also when the database is still empty. It refuses
  a backup that is unfinished or damaged, one of the other kind of database, and one with a newer
  schema than this version knows. An older schema is brought up to date.
- It needs room for a second copy of the files. A failure before the database changes over leaves
  everything as it was. If it fails while the files move in, run it again with `--replace`.
- **A key that was revoked after the backup works again.** Revoke it again. Deleted sessions,
  tenants and notes are back too.
- Runs that were open when the backup was made go on when the server starts.

On a new machine, do the first start up to the sandbox image. Then build the server's image, start
only the database, restore without `--replace`, and start the rest:

```sh
docker compose build singletree
docker compose up -d --wait postgres
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/2026-12-27
docker compose up -d --no-build
```

### Rehearse it

Do this once before you need it, and again after a large change. Three warnings first:

- **Do not serve a restored copy on the Docker host of the original.** Session containers are named
  after their session, so the copy would take the original's containers away.
- **Do not rehearse with `driver = "unsafe-process"`.** Runs that were open in the backup go on, and
  their commands would run on the host with no sandbox.
- **Do not give a rehearsal the MCP servers of the original.** A run that goes on there could call
  them for real.

*The full rehearsal* needs another machine or VM. Restore there as on a new machine, with the
scripted model if you like, start it, run the smoke check, and open an old session with a key of the
original.

*On the same host* you can restore without starting the server. That proves that the backup is whole
and that its logs can be read. Copy `deploy/.env` to `deploy/rehearsal.env` and give it other values
for `COMPOSE_PROJECT_NAME` (`rehearsal`), `HTTP_PORT` and `WORKSPACES_DIR`:

```sh
sudo install -d -o 10001 -g 10001 /var/lib/singletree-rehearsal/workspaces
docker compose --env-file deploy/rehearsal.env up -d --wait postgres
docker compose --env-file deploy/rehearsal.env run --rm --no-deps \
  -v /srv/backups:/backups singletree restore /backups/2026-12-27
docker compose --env-file deploy/rehearsal.env run --rm --no-deps singletree export <session id>
docker compose --env-file deploy/rehearsal.env down -v
sudo rm -r /var/lib/singletree-rehearsal
```

`export` prints the session's log as JSON lines. Check the project name in the file before
`down -v`: that command deletes the database of the project it names.

The test suite does the whole round on every change: back up, wipe, restore, and use the server
again, on SQLite and on PostgreSQL (`tests/e2e/test_backup.py`).

## Upgrade

1. **Make a backup** with the version that runs now. It is the way back.
2. Get the new code and set a new `IMAGE_TAG` in `deploy/.env`.
3. Build both images under that tag, then change over:

   ```sh
   docker build -t singletree-sandbox:<IMAGE_TAG> -f deploy/sandbox.Dockerfile deploy
   docker compose build singletree
   docker compose stop singletree
   docker compose up -d --no-build
   ```
4. Run the smoke check.

The new version brings the database schema up to date when it starts. It only goes forward. Any
other command of the new version that opens the database (`tenants`, `keys`, `usage`, `admin`,
`signins`, `export`) does the same, so do not try the new image against the live database before the
backup is made. The version that brought the admin page raised the schema to 9 on PostgreSQL and to
7 on SQLite (a tenant's email, and the sign-ins to the page), so an older one refuses to start on the
database afterwards, see "Rollback".

Clients reconnect by themselves and lose nothing. A run in progress gets 20 seconds to come to an
end; one that needs longer is picked up again after the start. A command that was cut off is not run
a second time: the model is told that it was interrupted. The compose file gives the server 60
seconds for all this (`stop_grace_period`). Killed sooner, it leaves its sessions waiting until
their lease runs out (`lease_s`, 30 seconds); a container you start with `docker run` needs
`--stop-timeout 60`, because Docker kills after 10 seconds by default.

With several processes on one database, stop all of them before you start the new version.

PostgreSQL and llama.cpp come from the tags `postgres:17` and `llama.cpp:server`.
`docker compose pull postgres llama && docker compose up -d --no-build` fetches newer builds of
them.

### From 0.1.0 to 0.2.0

The steps above, and these facts:

- **Make the backup with 0.1.0.** The schema goes from 7 to 12 on SQLite and from 9 to 14 on
  PostgreSQL. 0.1.0 refuses to start on the newer database, so going back means restoring that
  backup, see "Rollback".
- If you run the released images, set `IMAGE_TAG=0.2.0` in step 2, and in step 3 fetch the two
  images instead of building them, as under "Releases". The code is still needed, for its compose
  file.
- No configuration change is needed. Sign-in through a provider, the web tools, memory and MCP are
  off until you turn them on. Sub-agents need no setting of yours: a user can turn them on for a
  session of their own.
- If your Prometheus has a copy of the alert rules, copy `deploy/prometheus/alerts.yml` again.

### From 0.2.0 to 0.2.1

The steps above, and these facts:

- **Make the backup with 0.2.0.** The schema goes from 12 to 13 on SQLite and from 14 to 15 on
  PostgreSQL: the tenants get two columns that a sign-in and the admin page's users list are read
  by, filled for the tenants already there in the same step. 0.2.0 refuses to start on the newer
  database, so going back means restoring that backup, see "Rollback".
- No configuration change is needed.
- `/readyz` and `/metrics` now have an MCP server pinged, see "MCP servers". If your Prometheus has
  a copy of the alert rules, they need no change: `McpServerAway` reads the same metric.

### From 0.2.1 to 0.2.2

The steps above, and these facts:

- **Make the backup with 0.2.1.** The schema number goes from 13 to 14 on SQLite and from 15 to 16
  on PostgreSQL. No table changes: the number moves because one stored event, the workspace
  snapshot, now also lists the files a step created or changed. 0.2.1 refuses to start on the
  newer database, so going back means restoring that backup, see "Rollback".
- No configuration change is needed.
- What changes for a model is in `docs/RESULTS.md`, "January 2027": its thought is no longer cut at
  a double quote, it can name a file that one of its commands made, and `edit_file` accepts text
  copied with `read_file`'s line numbers.
- A request refused because the tenant already keeps as many sessions as it may
  (`too_many_sessions`) no longer carries a `Retry-After` header: waiting does not make room,
  deleting a session does.

## Rollback

Set `IMAGE_TAG` in `deploy/.env` back to the version before, and:

```sh
docker compose stop singletree
docker compose up -d --no-build
```

The images of that version must still be on the machine under that tag. Then run the smoke check and
open the interface with a real key. Three things can be in the way:

**The newer version changed the schema.** The older one then refuses to start, so that it cannot
damage what it does not understand. Its container restarts in a loop, and the log says:

```
singletree: the database has schema version 14, and this build of Singletree knows versions up to 9:
a newer build has used this database, and an older one could damage it. [...]
```

Start the newer version again, or go back to the backup made before the upgrade. **What was written
since that backup is lost**, so make one more with the newer version first if you may want to return
to it. On PostgreSQL the older version cannot clear a newer database, so give it an empty one:

```sh
docker compose stop singletree
docker compose exec postgres psql -U singletree -d postgres \
  -c 'ALTER DATABASE singletree RENAME TO singletree_newer' -c 'CREATE DATABASE singletree'
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/<before> --replace
docker compose up -d --no-build
```

Drop `singletree_newer` when you no longer need it. On SQLite, `restore --replace` with the older
version is enough.

**An option the older version does not know.** It refuses to start and names the option. Take it out
of your configuration. For 0.1.0 that is `auth = "oidc"`, every `oidc`, `web`, `memory` and `mcp`
option, and `limits.max_subagent_steps`. With compose, that includes `AUTH=oidc` and the `OIDC_`
variables in `deploy/.env`.

**A log or a session setting the older version does not know.** A change to either raises the schema
version too, so the older version refuses to start, as above. One change was made before that rule,
and only builds from before the fallback endpoint meet it: a `model.failed` with the field
`endpoint`, which is written when a call to a fallback fails before it could be requested. It makes
that one session unreadable for them: requests for its log answer 500. Go forward again or restore
the backup.

## A second instance, for staging

A copy on the same host with its own database, files and port, to try a version before it goes live.
Copy `deploy/.env` to `deploy/staging.env` and change `COMPOSE_PROJECT_NAME` (`staging`),
`HTTP_PORT` (`8643`), `WORKSPACES_DIR`, `IMAGE_TAG` and the password. Git ignores the file. Then
name it in every command:

```sh
sudo install -d -o 10001 -g 10001 <WORKSPACES_DIR>
docker build -t singletree-sandbox:<IMAGE_TAG> -f deploy/sandbox.Dockerfile deploy
docker compose --env-file deploy/staging.env up -d --build
docker compose --env-file deploy/staging.env exec singletree singletree tenants create staging
```

It starts a llama.cpp server of its own. If staging only has to prove that a deploy works, use the
scripted model (see "First start"). `docker compose --env-file deploy/staging.env down -v` removes
it with its database; delete its workspace directory by hand.

Do not restore a backup of the live instance into it and start it: see "Rehearse it".

With sign-in through a provider, give staging a host name of its own, register its redirect address
and set `OIDC_PUBLIC_URL` for it. A browser sends a cookie to a host name whatever the port, so a
staging copy on the live name would receive the live sign-in.

## A domain and TLS

The server speaks plain HTTP on the loopback address. A reverse proxy on the same machine ends TLS.

1. Point the DNS record of your name at the machine and open ports 80 and 443.
2. Copy `deploy/Caddyfile.example` to `/etc/caddy/Caddyfile`, or `deploy/nginx.example.conf` to
   `/etc/nginx/conf.d/singletree.conf`, and put your name in place of `singletree.example.com`.
   Caddy gets and renews the certificate itself. For nginx get one first, for example with certbot.
3. Set these in `deploy/.env` and run `docker compose up -d --no-build`:

   ```sh
   ALLOWED_HOSTS=singletree.example.com,127.0.0.1,singletree
   FORWARDED_ALLOW_IPS=*
   ```
4. Run the smoke check against `https://<your domain>` from another machine.

With sign-in through a provider, `OIDC_PUBLIC_URL` is `https://<your domain>` too.

`ALLOWED_HOSTS` lists the names the server answers to; any other gets 421. Keep `127.0.0.1` for
checks and scrapes from this machine and `singletree` for other containers of the project.
`FORWARDED_ALLOW_IPS=*` makes the server believe the proxy about client addresses. Without it, all
clients share one limit on requests without a valid key. It is safe here because only this machine
can reach the port. `cors_origins` stays empty: the interface comes from the same address.

If you write a proxy configuration of your own, it must pass the `Host` header on, not buffer or
compress `/v1/sessions/*/stream`, allow bodies of 32 MiB, wait on a quiet stream for longer than the
15 seconds between pings, and keep `/metrics` inside.

Both examples ran in front of the real image with a self-signed certificate. Getting a certificate
from a real authority was not tried.

## Tenants and keys

A tenant owns sessions and notes, and a key gives access to all of them. People who should not see
each other's sessions need a tenant each. Give each person a key of their own, with a label that
says whose it is. With sign-in through a provider, each person who signs in has a tenant.

```sh
docker compose exec singletree singletree tenants create ann --email ann@example.com
docker compose exec singletree singletree tenants list
docker compose exec singletree singletree tenants email <tenant id> ann@example.org
docker compose exec singletree singletree keys create --tenant <tenant id> --label "Ann, laptop"
docker compose exec singletree singletree keys list --tenant <tenant id>
docker compose exec singletree singletree keys rotate <key id>
docker compose exec singletree singletree keys revoke <key id>
```

`tenants list` prints id, name, creation time and email. `keys list` prints id, label, the first 10
characters, creation time and the last day (UTC) the key was used on, or `never`.

A tenant's email is optional, and nothing is sent to it. The admin page and this list show it. With
sign-in through a provider it also decides **whose the tenant is**: whoever the provider says has
that address gets its sessions and notes. So check what you type. `tenants email <tenant id>`
without an address clears it.

- **A lost key** cannot be shown again: only a hash is stored. `keys rotate` prints a new one for
  the same tenant with the same label and then revokes the old one.
- **A leaked key**: find it in `keys list` by its first characters and rotate it. The old one stops
  working at once; an event stream that is open ends within 15 seconds. A run it started goes on, so
  look through the tenant's sessions and stop what should not be running. Whoever had the key could
  read every session of the tenant.
- **Someone who leaves**: revoke their key, or delete their tenant. If they sign in through a
  provider, see "Removing a person" below: the order matters.
- After a restore, keys made since the backup are gone, and those revoked or rotated since then work
  again. Revoke them again.

**Deleting a tenant** cannot be undone:

```sh
docker compose exec singletree singletree tenants delete <tenant id>
```

It says how many sessions and keys there are and asks first; `--yes` skips the question. It revokes
the keys and ends the sign-ins, deletes every session with its container, workspace, snapshots and
log, and then the tenant with its usage and notes. The server may be running. If it fails half way,
for example because Docker does not answer, run it again. A run that was in progress ends, and the
log has the line `session deleted while it was at work`. Backups still hold the tenant, and a
restore brings it back: delete it again.

With `auth = "none"` there is one tenant, `local`. After you delete it, the next request makes a
new, empty one.

**When the files of a deleted session cannot be removed**, the session is gone for its user all the
same, and the log has the line `could not remove the files of a deleted session` with the reason.
The server tries again when it starts and every hour. Its id stays in the table `deleted_sessions`
until the files are gone.

**The database password** is taken from `deploy/.env` only when the database is first created. To
change it:

```sh
docker compose exec postgres psql -U singletree -c "ALTER USER singletree PASSWORD '<new password>'"
# set POSTGRES_PASSWORD in deploy/.env to the same, then:
docker compose up -d --no-build
```

**The key of a model server** is in the environment variable that `api_key_env` names, never in the
configuration file. Change it there and restart.

## Sign-in through an identity provider

With `auth = "oidc"` people sign in to the interface through an OpenID Connect provider, such as
Google, Microsoft, Okta or Keycloak. Programs keep using API keys. It has been run against a
stand-in provider only.

**At the provider**, register the deployment as a web client with:

- the redirect address `<public_url>/v1/auth/callback`, for example
  `https://singletree.example.com/v1/auth/callback`
- the scopes `openid`, `email` and `profile`

**In Singletree**, set `auth = "oidc"` and the `[oidc]` section of the configuration. With compose,
set `AUTH=oidc` and these variables in `deploy/.env`:

| Option `oidc.` | Compose variable | Default | What it is |
|---|---|---|---|
| `issuer` | `OIDC_ISSUER` | required | the provider's address, exactly as the provider names itself in its discovery document; https |
| `client_id` | `OIDC_CLIENT_ID` | required | from the registration |
| `client_secret_env` | `OIDC_CLIENT_SECRET` | none | the client secret, see below |
| `provider_name` | `OIDC_PROVIDER_NAME` | `single sign-on` | what the button says: "Sign in with ..." |
| `public_url` | `OIDC_PUBLIC_URL` | required | where browsers reach the server: scheme, host and port, no path |
| `allowed_domains` | `OIDC_ALLOWED_DOMAINS` | empty | who may sign in, see below |
| `allowed_emails` | `OIDC_ALLOWED_EMAILS` | empty | who may sign in, see below |
| `require_verified_email` | `OIDC_REQUIRE_VERIFIED_EMAIL` | `true` | the provider must say that the address is verified |
| `session_hours` | `OIDC_SESSION_HOURS` | 12 | how long a sign-in lasts, 1 to 720 |

**The secret is never written in the configuration file.** `client_secret_env` is the name of an
environment variable that holds it. With compose you put the secret itself into
`OIDC_CLIENT_SECRET`, and the compose file does the rest. When the option names a variable that is
not set, the server does not start. Without a secret the server is a public client, which PKCE alone
proves.

The server must be able to reach the provider, and a reverse proxy must pass the `Host` header on.
If `ALLOWED_HOSTS` is set, it must include the host name of `public_url`. Behind a proxy set
`FORWARDED_ALLOW_IPS` (see "A domain and TLS"), or everybody counts as one address, and one address
may begin only 30 sign-ins a minute.

Keep `require_verified_email` on. Turning it off is for a provider that sends no such mark, such as
Microsoft Entra ID, and only as `docs/SECURITY.md` describes under "Sign-in through an identity
provider".

### What a sign-in does

A person is found by their email address, without regard to case. The oldest tenant with that
address is theirs. If there is none, one is made with the person's name and address. So:

- someone who signs in for the first time starts with no sessions
- to hand an existing tenant to a person, set its email before they sign in:
  `singletree tenants email <tenant id> ann@example.com`
- a program of the same person uses a key of that tenant:
  `singletree keys create --tenant <tenant id>`

### Who gets in

Someone gets in when their address is in `allowed_emails`, or the part after its `@` is in
`allowed_domains`. A domain is compared whole: `example.com` does not let `ann@mail.example.com`
in. **With both lists empty, anyone the provider vouches for gets in**, and the server warns at
start. There is no list that keeps one person of an allowed domain out.

The lists are read when the server starts. After a change restart it
(`docker compose up -d --no-build`), every API process if there are several. Addresses that are no
longer let in are signed out.

```sh
docker compose exec singletree singletree signins list
docker compose exec singletree singletree signins end ann@example.com
```

`list` prints a line per signed-in browser: email, tenant id, since when and until when. `end` signs
an address out of every browser at once. It does not keep the person from signing in again.

### Removing a person

The order matters:

1. Take the address off `allowed_emails`, or the domain off `allowed_domains`, and off
   `admin.emails` if it is there, and restart. If the person is let in by a domain that others need,
   disable their account at the provider instead, and run `signins end` (for an admin,
   `admin signout`).
2. Then delete the tenant (`tenants delete <tenant id>`), or keep it and revoke its keys
   (`keys revoke <key id>`). The two lists say nothing about keys.

The other way round does not work: after the tenant is deleted, a person who is still let in gets a
new, empty one at their next sign-in.

Disabling a person at the provider stops their next sign-in, not one they already have. End that one
with `signins end`.

### Check that it works

```sh
curl https://singletree.example.com/v1/auth/config
```

It answers `{"auth":"oidc","provider":"..."}`. Then open the page, sign in, and find yourself in
`signins list`. The smoke check signs in with a key, so it does not test this.

A sign-in that fails shows a sentence on the sign-in screen. The log has a `sign-in` line with the
reason in `outcome` and more in `detail`, and `singletree_signins_total` counts them by `outcome`.
The common ones:

| `outcome` | Look at |
|---|---|
| `provider_unavailable` | can the server reach the provider, and is `issuer` exactly what the provider calls itself |
| `provider_error` | the provider refused: `detail` has its answer. A wrong client secret is one cause |
| `not_allowed` | the two lists |
| `email_not_verified` | the address at the provider, or `require_verified_email` |

No readiness check asks the provider, and no alert watches it.

### An example with Google

**This has not been tried against Google.** The names in Google's console are those of its own help
pages in December 2026.

1. In the Google Cloud console open **Google Auth Platform**. Choose or make a project, and register
   the application when it asks.
2. Under **Audience** choose **Internal** (only people of your Google Cloud organization) or
   **External** (any Google account).
3. Under **Clients** click **Create client**, choose **Web application**, and under **Authorized
   redirect URIs** add `https://singletree.example.com/v1/auth/callback`, with your own host name.
   Google wants https there, except for `localhost`.
4. Copy the client ID and the client secret. Google shows the secret only at this moment.
5. In `deploy/.env`:

   ```sh
   AUTH=oidc
   OIDC_ISSUER=https://accounts.google.com
   OIDC_CLIENT_ID=<client id>
   OIDC_CLIENT_SECRET=<client secret>
   OIDC_PROVIDER_NAME=Google
   OIDC_PUBLIC_URL=https://singletree.example.com
   OIDC_ALLOWED_EMAILS=ann@example.com,bob@example.com
   ```

   Behind a proxy, also the two lines of "A domain and TLS".
6. `docker compose up -d --no-build`, then check as above. The button says "Sign in with Google".

Keep one of the two lists filled. With **External** and both empty, anybody with a Google account
gets a tenant on your server.

Without compose, the same in `singletree.toml`, with the secret in the environment variable
`OIDC_CLIENT_SECRET`:

```toml
auth = "oidc"

[oidc]
issuer = "https://accounts.google.com"
client_id = "<client id>"
client_secret_env = "OIDC_CLIENT_SECRET"
provider_name = "Google"
public_url = "https://singletree.example.com"
allowed_emails = ["ann@example.com", "bob@example.com"]
```

## The admin page

`/admin` shows how the deployment is used: how many users there are, their names and emails, who is
active now, today, in the last 7 and 30 days, what was used day by day, what runs right now and how
the server is doing. A user on that page is a tenant here. Its numbers are per UTC day: "today"
begins at 00:00 UTC. It only shows: nothing can be changed from it, and it shows nothing of what
is in a session.

**Turning it on.** List who may open it, in the configuration file

```toml
[admin]
emails = ["you@example.com", "colleague@example.com"]
session_hours = 12   # how long a sign-in lasts, 1 to 720
```

or in the environment (`SINGLETREE_ADMIN__EMAILS=you@example.com,colleague@example.com`). With
compose, set `ADMIN_EMAILS` in `deploy/.env` and run `docker compose up -d --no-build`. The server
reads the list when it starts. With an empty list there is no admin page: its routes answer 404.

**Signing in.** The server sends no mail and knows no passwords, so a person gets in by a link that
is made on the server, for an address of the list:

```sh
docker compose exec singletree singletree admin link you@example.com --url https://singletree.example.com
```

It prints `https://singletree.example.com/admin#code=stlink_...`. Open it within 15 minutes
(`--minutes` for longer, at most 1440). It works once, and the browser then stays signed in for
`session_hours`. Without `--url` the link names the host and port of the configuration, which with
compose is `http://127.0.0.1:8642`: right for a browser on the server itself, or through an SSH
tunnel (`ssh -L 8642:127.0.0.1:8642 <server>`). Anywhere else, reach the server over HTTPS, see
"A domain and TLS".

With `auth = "oidc"` there is a second way in: someone who is signed in through the provider, with a
verified address of the list, gets the page without a link.

**Who can make a link:** whoever can run commands on the server with its configuration and its
database, for any address of the list. That is the operator, who can read the database anyway.
Until it is used a link works for whoever has it, so give it to its owner only, over a channel you
trust.

**Signing someone out.**

```sh
docker compose exec singletree singletree admin sessions
docker compose exec singletree singletree admin signout colleague@example.com
```

`sessions` prints a line per signed-in browser: the address, since when and until when. `signout`
ends an address's sessions and its unused links at once, and its sign-ins through a provider. For an
admin use this and not `signins end`, which leaves the admin sessions made from a sign-in. To take
the right away, remove the address from the list and restart (every API process, if there are
several): its sessions and links end, and stay ended if the address is listed again. The
**Sign out** button of the page ends the session of that browser only.

A sign-in is a line `admin sign-in` in the log, with the address and `outcome=ok`; a code that was
refused is one with `outcome=refused`, or `limited` after too many from one address. The metric
`singletree_admin_signins_total` counts them by `outcome`.

With `role = "api"` and workers in processes of their own, the page's numbers about model calls
(busy and waiting slots, calls, timings) are empty: the process that answers makes none. The
workers' `/metrics` have them.

## Usage, daily limits and old sessions

```sh
docker compose exec singletree singletree usage
docker compose exec singletree singletree usage --tenant <tenant id> --since 2026-12-01 --until 2026-12-31
```

It prints a line per tenant, tab-separated under a heading: sessions created, runs started, how the
runs ended, prompt and completion tokens. The days are UTC, and both ends are included. A
sub-agent's tokens are part of its run's. Deleting a session takes nothing off. Counting began with
the version that brought this command, so nothing earlier is in it.

A model server says how many tokens it used only at the end of an answer. For a call that was
cancelled, interrupted or broken off before that, Singletree counts an estimate: the prompt, and the
part of the answer that had arrived. Not counted at all are the calls that summarise a long
conversation, calls that failed before any answer came, and calls that were open when the server was
killed.

**A daily limit per tenant** is off by default. Set one or both:

- `limits.max_daily_tokens_per_tenant`: prompt and completion tokens together
- `limits.max_daily_runs_per_tenant`

Once a day's share is used up, every further message is answered with 429 `daily_quota_used`, and
the interface shows the server's sentence: "This tenant has used 3 runs today and may use 3 a day;
it can send messages again from 2026-12-27 00:00 UTC." The limit is checked when a message arrives.
Runs in progress and messages that are already queued go on, so a tenant can end above it, by what
those runs still use within their own budgets. The metric `singletree_quota_refusals_total` counts
the refusals by `quota` (`tokens` or `runs`); no alert uses it. The smoke check counts as a run of
its tenant.

**Deleting old sessions** is off by default. With `retention_days = 90` the server deletes a
session, with its files and snapshots, 90 days after its log last grew. It looks at its start and
then every hour. Reading or renaming a session is not use. A session that is queued or running
stays, and so does one that gets a message while the server is at it; one that waits for an approval
does not count as running. The first start with this option can delete a lot: make a backup first.
Notes of the memory tools are not sessions, and this leaves them.

In compose, set these in your own compose file as `SINGLETREE_LIMITS__MAX_DAILY_TOKENS_PER_TENANT`,
`SINGLETREE_LIMITS__MAX_DAILY_RUNS_PER_TENANT` and `SINGLETREE_RETENTION_DAYS`.

## Web tools

Two tools for the sessions that ask, with the **Web** switch of a new session or `features.web`:
`web_fetch` reads a page, `web_search` finds pages. The server process makes the requests, and the
sandbox keeps its own network setting. Both are off until you turn them on. Read "Web tools" in
`docs/SECURITY.md` first.

**Turn on**, in the configuration file

```toml
[web]
fetch = true                            # web_fetch
search_url = "http://127.0.0.1:8888"    # web_search
```

or with compose, in your own compose file:

```yaml
services:
  singletree:
    environment:
      SINGLETREE_WEB__FETCH: "true"
      SINGLETREE_WEB__SEARCH_URL: https://search.example.com
```

Web search needs a SearXNG instance that you run, with `json` listed under `search.formats` in its
`settings.yml`. No other search service is supported. Its address may be on your own network, and is
not checked as a page's address is. Under compose, `127.0.0.1` is the server's own container.

| Option `web.` | Default | What it does |
|---|---|---|
| `fetch` | `false` | sessions may have `web_fetch` |
| `search_url` | none | the SearXNG instance; sessions may then have `web_search` |
| `timeout_s` | 30 | seconds one call may take, redirects and reading included |
| `max_bytes` | 2000000 | the most read of one answer, after unpacking |
| `max_redirects` | 5 | redirects followed from one address |
| `max_concurrent` | 8 | calls at work at once, in each server process |
| `ports` | 80, 443 | the only ports a page is fetched from |
| `allow_hosts` | empty | unless empty, pages come only from these names and their subdomains |
| `block_hosts` | empty | names, their subdomains and IP addresses that are never fetched from |

Pages are fetched only from public IP addresses, whatever the two lists say. The web tools use no
HTTP proxy, so the server needs a direct way out.

**Check it.** `GET /v1/meta`, with a key, says under `web` which of the two are on (`fetch`,
`search`). Then make a session that asks for the web and send it an address:

```sh
curl -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"config": {"features": {"web": true}}}' http://127.0.0.1:8642/v1/sessions
curl -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"text": "Read https://example.com/ and say what its title is."}' \
  http://127.0.0.1:8642/v1/sessions/<session id>/messages
```

The session is in the interface for that key's tenant, with a `web_fetch` step if the model called
it. To check without depending on a model, use the scripted one and send
`!tool web_fetch {"url": "https://example.com/"}`. A call that fails says why in the session, and a
failed search also writes a warning in the log. No readiness check asks the search service.

**What it costs and risks.** Every tenant can turn these on for their sessions. Your server then
talks to the web for a model that whoever writes a page can steer, and such a page can get some
things out through the links the model follows and the searches it makes. Sites see the server's IP
address. Put your own public addresses into `block_hosts`. One tenant can hold all `max_concurrent`
places. And each tool takes room in the model's context.

## Memory across sessions

Notes that a tenant keeps from one session to the next. A session that asks, with the **Memory**
switch of a new session or `features.memory`, has the tools `remember`, `recall` and `forget`, and
is shown the newest notes before its first step. Off by default.

**Turn on:**

```toml
[memory]
enabled = true
```

With compose that is `SINGLETREE_MEMORY__ENABLED: "true"` in your own compose file.

| Option `memory.` | Default | What it does |
|---|---|---|
| `enabled` | `false` | sessions may ask for memory |
| `max_notes_per_tenant` | 200 | at the limit, one has to be deleted before another is saved |
| `max_note_chars` | 400 | the longest note |
| `max_shown_chars` | 1200 | characters of notes, newest first, that a new session is shown; 0 shows none, and `recall` still finds them |

**Check it.** `GET /v1/meta` says `"memory":true`. Add a note, list the notes, delete one:

```sh
curl -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"text": "Reports go into the folder reports."}' http://127.0.0.1:8642/v1/memories
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8642/v1/memories
curl -X DELETE -H "Authorization: Bearer $KEY" http://127.0.0.1:8642/v1/memories/<note id>
```

A session made with `{"config": {"features": {"memory": true}}}` is shown the notes. In the
interface they are on the **Memory** page (`#/memory`), where a person adds and deletes them.

A tenant at `max_notes_per_tenant` gets 429 `too_many_notes` for one more. The answer has no
`Retry-After`, since waiting makes no room: a note has to be deleted. A note over
`max_note_chars` gets 413 `note_too_large`, whose message names the limit; `GET /v1/meta` gives it
as `limits.max_note_chars`.

**What it costs and risks.** The notes shown take context in every session that has memory. In
permission mode `auto`, text that a model reads can have it save a note, which later sessions then
read and may obey. `ask` holds `remember` and `forget` for approval. A secret that was saved is in
the context of later sessions, in the database and in backups, and deleting the note leaves its
copies in session logs. There is no command for you to list or delete a tenant's notes: the tenant
does that on the Memory page or through the API. Turning memory off keeps the notes, and they can
still be listed and deleted. More in `docs/SECURITY.md`, "What is not protected".

## MCP servers

Tools from servers that speak the Model Context Protocol. You list the servers. A session names the
ones it wants, with the checkboxes of a new session or `features.mcp`, and gets their tools as
`<server>_<tool>`. Only tools are used. No server is configured by default.

Read "Tools from MCP servers" in `docs/SECURITY.md` first, and configure only servers you trust.
**Every tenant may use every server you configure, with your credentials for it.**

**Turn on** with one `[[mcp]]` table per server:

```toml
[[mcp]]
name = "tickets"
url = "https://tickets.example.com/mcp"                # a server over streamable HTTP
headers = { Authorization = "TICKETS_AUTHORIZATION" }  # the variable that holds the value
tools = ["search", "read"]

[[mcp]]
name = "wiki"
command = ["wiki-mcp", "--stdio"]                      # a program that Singletree starts
env = ["WIKI_TOKEN"]
```

With compose, give the list as JSON in your own compose file, and the secret in `deploy/.env`:

```yaml
services:
  singletree:
    environment:
      SINGLETREE_MCP: '[{"name": "tickets", "url": "https://tickets.example.com/mcp",
        "headers": {"Authorization": "TICKETS_AUTHORIZATION"}}]'
      TICKETS_AUTHORIZATION: ${TICKETS_AUTHORIZATION}
```

- **No secret is written in the configuration.** `headers` names the variable that holds the whole
  value of each header, and `env` the variables a command is given. Besides those a command gets
  only `HOME`, `PATH` and a few like them.
- **A command is not sandboxed.** It runs with Singletree's own rights. Under compose that is inside
  the server's container, which holds the Docker socket, so it amounts to root on the host. The
  program must be in that image, which has Python and the Docker client, and no Node.

| Option | Default | What it does |
|---|---|---|
| `name` | required | letters, digits, `_` and `-`, at most 32 |
| `command` or `url` | one of the two | a program to start, or an http or https address |
| `env` | none | variables a command is given |
| `headers` | none | headers for a `url`: header name to variable name |
| `tools` | all | the only tools offered, by the server's names for them |
| `max_tools` | 8 | at most this many are offered |
| `timeout_s` | 60 | to connect, and for one call; never more than the session's tool time limit |
| `shared` | `false` | one connection for all sessions, for a server that keeps nothing per caller. Otherwise each session has its own: for a command, one process each |
| `max_running` | 8 | connections of sessions open at once; beyond that a call waits a little, then fails as busy |
| `idle_stop_s` | 300 | a connection without a call for this long is closed |
| `pin` | none | the hash of the list you reviewed, see below |
| `ignore_annotations` | `false` | take every tool to change things, whatever the server says |

Without `ignore_annotations`, a tool that the server calls read-only runs without approval in `ask`
and is allowed in `readonly`.

**Check it, and read what you are about to allow:**

```sh
docker compose exec singletree singletree mcp list --schemas
```

For each server it prints the hash of its tool list, each tool offered with the description the
model is shown and the characters it adds to the prompt, with `--schemas` also the arguments the
model is shown, and each tool left out with the reason. It exits with 1 when a server does not
answer, differs from its pin, or has a tool whose name is taken. `GET /v1/meta` shows what a session
would be offered now.

**Then pin it.** A tool's description goes into the system prompt, so a server can tell your users'
models what to do, and it can change what it says later. When you have read what `mcp list
--schemas` printed, copy the hash into the server's table as `pin`, and restart. While the server's
list hashes differently, none of its tools is offered or called, and the log,
`singletree_mcp_pin_mismatch`, `/readyz` and the alert say so. Singletree does not fetch that list
again by itself: **after the server has gone back to the list you approved, restart.** To approve a
new list, read it the same way, change the pin and restart. The pin covers the list, not what a tool
does.

**When a server is away**, Singletree starts all the same, and sessions go on without its tools. A
server that gave no list is asked again, with pauses that grow to a minute, so its return shows by
itself.

**What `mcp:<name>` in `/readyz` and the alert can tell.** They say how the last fetch of the
server's tool list went, and whether the server answers a ping now. A server at an address is
pinged through a short connection made for the question, and a `shared` server through the
connection it keeps while no call uses that. Each server is asked at most once in five seconds, however often `/readyz` and
`/metrics` are read. The list is fetched at start, when an open connection says that it changed,
after a connection for a call breaks, cannot be made or is slow to be made, and after a ping that
got no answer. So a server at an address that dies while no session calls it reads false at the
next check, and the alert fires after its ten minutes.

**One kind is not pinged:** a command that is not `shared`, or whose shared process is not running
or is busy with a call. Singletree starts no process just to ask it, so for it the last list fetch
stands until a call finds it gone. A call that only runs out of time does not make Singletree look
again. To know now, run `mcp list`, or watch the server itself with your own monitor.

A tool's name becomes the `tool` label of the tool metrics when it is first called. A server with
neither a `tools` list nor a `pin` that keeps renaming its tools adds series until you restart.

Two tools under one name, between two servers or a server and Singletree itself, stop the start.
Use `tools` to leave one out.

## Sub-agents

With `features.subagents` a session has one more tool, `delegate`, which hands a part of the task to
a helper with a fresh context in the same sandbox. There is nothing to turn on for the deployment,
and no setting that turns it off. A session asks for it, by the **Sub-agents** switch in a new
session's settings or through the API.

| Setting | Default | What it does |
|---|---|---|
| `budgets.max_subagent_steps` | 15 | a session's: model steps one sub-agent may take |
| `limits.max_subagent_steps` | 150 | the deployment's: the most a session may ask for |

**Check it.** In a session the work of a sub-agent is one step, "Delegated", and
`singletree_delegations_total` counts the sub-agents that ended, by how.

**What it costs and risks.** A sub-agent's steps and tokens count against the run's budgets, and so
against the tenant's daily limits. With one model slot its calls take over the slot's prompt cache,
and the agent's next call has to be read again. With `profiles_dir` set, a profile that
`bench ablate` wrote can turn sub-agents on for new sessions of a model. A sub-agent reads the task
that the agent wrote as it would read its user: see `docs/SECURITY.md`, "What is not protected".

## When the model server is down

Runs wait for it, and nothing has to be done if it is back within a minute.

1. A failed call is made again after 0.5, 1, 2, 4 and 8 seconds, then every 10. The interface shows
   "Waiting for the model server".
2. That goes on for the endpoint's `retry_window_s`, 60 seconds by default. Set it longer than the
   model server takes to restart and load its model.
3. Then the run turns to the endpoint named in `fallback`, if there is one, and stays there until it
   ends. The next run tries its own endpoint once and goes back to the fallback if that fails.
4. With no fallback the run fails: "The run failed. The model server default is unreachable: ...".
   The session is intact. The user sends the message again when the server is back.

**A server that hangs** (a frozen process, a stuck GPU) takes much longer to notice. It accepts the
call and never answers, so each call lasts until its time is up: 600 seconds by default
(`request_timeout_s`). For a run that meets the hang at its start:

| | with a `fallback` | without |
|---|---|---|
| defaults | turns to it after 10 minutes | fails after 20 minutes: "... did not answer within 600 s" |
| `first_token_timeout_s = 120` | after 4 minutes | after 4 minutes |

- **Set `first_token_timeout_s`** on the endpoint to shorten it. It limits only the wait for the
  first token, not the answer. It is off by default because a CPU can take minutes to read a long
  prompt, and more when all slots do so at once: 7,000 tokens at 20 tokens a second are 6 minutes.
  Take a value well above the longest wait that is normal for your server.
  `singletree_model_first_token_seconds` has those waits, for the calls that were answered.
- **Restart the server, or stop it.** One that refuses connections is noticed at once and goes the
  way above. Until then every new run waits for a call of its own to time out.
- A run has 30 minutes in all (`max_seconds`). One that was already at work for 10 minutes when the
  hang began (20 with a fallback) ends first, with "The run used all 1800 seconds."
- Runs that wait for a slot behind hung calls keep to the same times. When a call times out and the
  server has answered nobody since it began, all calls that wait for that server fail with it.
- `SingletreeNotReady` fires within minutes if the process is frozen. A server with a stuck GPU may
  still answer that check. Then `SingletreeModelHangs` fires, once a call has timed out and nothing
  has been answered for 15 minutes. If you change `request_timeout_s`, change that window too.

A fallback should serve the same model, or one that works with the same settings: a session keeps
those it was created with. **It is sent the whole conversation**, so a fallback that someone else
runs is a decision about your users' data. The log of a session says which endpoint answered each
call.

In compose, set the endpoints in your own compose file:

```yaml
services:
  singletree:
    environment:
      SINGLETREE_ENDPOINTS: '[{"name": "default", "base_url": "http://llama:8080/v1", "model": "default",
        "backend": "llamacpp", "retry_window_s": 180, "fallback": "spare"},
        {"name": "spare", "base_url": "http://10.0.0.5:8080/v1", "model": "default"}]'
```

While an endpoint is down the alert `SingletreeNotReady` fires, with or without a fallback.
`/readyz` is 503, and the smoke check fails at `readiness`, only when no fallback of it answers.

## Releases

There are four releases, all made by the workflow below: 0.1.0 (28 December 2026), 0.2.0 (29
December 2026), 0.2.1 (1 January 2027) and 0.2.2 (2 January 2027). Sign-in through a provider, the
web tools, memory, sub-agents and the MCP client came with 0.2.0; 0.2.1 and 0.2.2 have repairs and
no new feature. The images can be fetched without signing in. Starting a deployment from the released
images, as at the end of this section, has not been tried yet.

A release is a tag on a commit of `main` that CI has passed on `main`. A pass on a `w/` branch does
not count, because the browser suites may not have run there:

1. Change the version in `src/singletree/__init__.py`. It is written nowhere else.
2. Push `main` and wait for CI. A push that changes only text starts none; start it by hand then:
   `gh workflow run ci.yml --ref main`.
3. `git tag v<version> && git push origin v<version>`

`.github/workflows/release.yml` then checks that the tag is the version, that the commit is on `main`
and that a CI run on `main` passed on it. It pushes the images
`ghcr.io/surendra-4/singletree:<version>` and `ghcr.io/surendra-4/singletree-sandbox:<version>`
(linux/amd64 only), and makes a GitHub release. When a check fails it publishes nothing and says
what to do. To run it again once CI has passed: `gh run rerun <run id>`. To move the tag to another
commit, delete it first: `git push --delete origin v<version> && git tag -d v<version>`.

To run a released version, set `IMAGE_PREFIX=ghcr.io/surendra-4/` and `IMAGE_TAG=<version>`, and
fetch both images. The server never fetches the sandbox image itself:

```sh
docker compose pull singletree
docker pull ghcr.io/surendra-4/singletree-sandbox:<version>
docker compose up -d --no-build
```

## Dependencies

- `.github/workflows/audit.yml` runs on every push to `main`, on pull requests and every Monday. It
  fails on a known vulnerability in the locked Python packages, on one rated high or critical in the
  interface's packages, and on a secret anywhere in the git history. To run it now:
  `gh workflow run audit.yml`.
- A vulnerability that does not apply is let through with `--ignore-vuln <id>` in that file, with a
  comment that says why.
- Dependabot (`.github/dependabot.yml`) opens pull requests once a week for the Python and npm
  packages, the base images of the Dockerfiles and the GitHub actions. It leaves new major versions
  of base images and new Python versions to you.
- Neither looks at the system packages inside the images, nor at the `postgres` and `llama.cpp`
  images of the compose file. Build the images again and pull those two from time to time.
- Dependabot's security alerts are a setting of the GitHub repository, apart from that file. They
  have to be switched on there.
