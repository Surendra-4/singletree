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
| A command reads or changes the host | Each session runs in its own container with no capabilities, `no-new-privileges`, a read-only root filesystem, a non-root user, memory, CPU and process limits, and only that session's workspace mounted. |
| A command reaches the network | Containers start with `--network none`. `network = "bridge"` is a deployment choice and then the container can reach the host and the local network. |
| A command reads the server's secrets | Nothing from the server's environment enters the container. Model endpoint keys stay in the server process. |
| A planted symlink makes a file tool read a host path | File tools run inside the container, so paths resolve there, not on the host. |
| The sandbox is missing or broken | The server runs a self-test at startup and does not start if the driver cannot isolate. There is no fallback to running commands directly. |
| The model changes things without consent | Permission mode `ask` holds every mutating tool call for approval; `readonly` denies them. `auto` relies on the sandbox alone. |
| Nobody can tell what happened | The session log records every model call, tool call, approval and decision, append-only. |
| One tenant uses up the model server | Model calls are scheduled fairly across tenants. A cap on active sessions per tenant and a request rate limit per key answer 429. The queue of model calls waiting for a slot is bounded; a call that finds it full is retried by the engine. |

## What is not protected

Read this list before exposing a deployment to people you do not know.

- **Shared kernel.** Containers share the host's kernel, with Docker's default seccomp profile.
  A kernel bug can break out of them. There is no gVisor or microVM driver yet.
- **The Docker socket.** The server starts session containers through the Docker socket, and
  access to that socket is equal to root on the host. Code that takes over the Singletree
  process takes over the machine. Run the stack in its own VM, or against a rootless Docker
  daemon.
- **No disk quota.** A session can fill the disk that holds the workspaces. Snapshot blobs of
  deleted sessions are removed with the session, but old snapshots of a live session are kept.
- **Runaway processes.** A process that leaves its process group survives a command timeout
  until the session's container stops (on idle, or when the session is deleted).
- **Prompt injection.** The system prompt tells the model that tool results are data. That is
  a request, not a control. The controls are the sandbox, the network setting and the
  permission mode.
- **`/metrics` needs no key.** Keep it on a private network.
- **Rate limits are per process.** With several API processes each one counts separately.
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

## Reporting a problem

Open a private security advisory on the project's GitHub repository. Please do not file a
public issue for a vulnerability.
