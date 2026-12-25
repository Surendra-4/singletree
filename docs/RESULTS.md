# Measured results

Everything on this page was measured on 25 December 2026 on one shared server: 16 CPU cores,
58 GB of memory, no GPU, Ubuntu 24.04, with other people's jobs running. The load on the box is
stated next to each number because it changes them. Nothing here is a claim about other
hardware.

## Real models

llama.cpp build b13368, CPU only, 8 threads, 8192 tokens of context per slot. The task suite is
the 30 tasks in `bench/`, each with a hidden grader.

| Model | Tasks | Passed | Notes |
|---|---:|---:|---|
| Qwen3.5-4B (Q4_K_M) | 12 (two per category) | 10 | Both failures are multi-file edits, and both are the model's. |
| Qwen3.5-0.8B (Q4_K_M) | 30 | 3 | Run before the fixes below. 22 failures are the model's (mostly repeating a step), 5 were harness faults. |

One attempt per task, so these are a first look and not a comparison. A paired ablation with
two repeats per task (default features against reference grounding off, native tool calls,
repair off, and no workspace listing) was started on 25 December and writes its report and a
per-model profile to `bench-results/` when it ends.

What the logs of those runs show:

- **Prompt cache.** 87.4% (0.8B) and 80.8% (4B) of all prompt tokens were served from the
  server's cache, because the prompt only grows at its end and a session keeps its slot.
- **Time to first token** on this CPU: median 1.25 s, 90th percentile 3.2 s (0.8B); median
  6.2 s, 90th percentile 23 s (4B).
- **Schema-constrained calls.** With the JSON action enforced by the server, 437 tool calls
  across both models needed no repair. 13 calls from the 0.8B model were invalid, all with
  `timeout_s: 0`; such a value now falls back to the default. Without enforcement, in a
  separate 20-call test of the 0.8B model, 4 replies needed repair and none was unreadable.
- **Reference grounding.** In a live test the 0.8B model asked for a file that did not exist,
  and decoding forced the name onto one that did. No run in the suite failed because grounding
  refused a valid path.
- **The stall guard is weak on a tiny model.** Of 35 notes telling the 0.8B model it was
  repeating itself, 10 were followed by a different call.

Harness faults these runs found, all fixed with tests: an unbounded `thought` could eat the
whole output limit (now capped at 600 characters); four full tool outputs overflowed an 8K
window (old outputs are now elided down to the newest before giving up); the note after a
failed completion check was empty when the check printed nothing.

## Load

A scripted model that emits 30 tokens a second and 45 tokens per run (so a run takes 1.5 s when
nothing waits), real HTTP, one stream per user, server processes at `nice 10`. The load
generator used at most 0.21 cores, so it was not the limit.

SQLite, one process:

| Users | Runs/s | First output p50 / p95 | Completed p95 | Errors | Memory | Box load |
|---:|---:|---|---|---:|---:|---:|
| 50 | 31.1 | 93 ms / 192 ms | 1.8 s | 0 | 82 MB | 7 |
| 300 | 47.2 | 1.6 s / 3.8 s | 11.4 s | 0 | 117 MB | 10 |
| 2,000 | 24.8 | not recorded | not recorded | 0 | 194 MB | 11 |

At 2,000 users every stream stayed open and no request failed. One event loop tops out near
45 to 50 runs a second, which is more than 2,000 streamed tokens a second: far more than a
local model server produces.

PostgreSQL, one API process and two worker processes:

| Users | Runs/s | First output p50 / p95 | Completed p95 | Errors | API memory | Box load |
|---:|---:|---|---|---:|---:|---:|
| 100 | 49.4 | 323 ms / 608 ms | 2.2 s | 0 | 107 MB | 20 |
| 1,000 | 22.7 | 7.4 s / 16.8 s | 25.2 s | 717 | 191 MB | 21 |

At 1,000 users a single API process is past its limit: it answered some requests with an error
and dropped 140 streams. The database was idle; the API process's event loop was the limit.
See the README for the current state of this.

With one tool call per turn at 100 users: 18.5 runs/s on SQLite and 33.7 on PostgreSQL, no
errors. With 4 inference slots and two tenants of 30 and 10 users, each tenant completed 51
runs in the same time: the scheduler shares slots by tenant, not by request count.

Fixes that came out of profiling: SQLite appends now run as one call per transaction (first
output at 100 users went from 1,192 ms to 496 ms at equal box load); counting a tenant's active
sessions uses a partial index (1.9 ms to 15 µs at 20,000 sessions); the PostgreSQL bus sends one
statement per batch of deltas where it sent one per token.

## Scheduling (simulation)

Four slots, two seconds per call. Tenant A submits 40 calls at once; tenants B to F submit one
call each a second later.

| Policy | Wait of B to E | Wait of F | Wait of A, p50 / max |
|---|---:|---:|---|
| First come, first served | 19 s | 21 s | 8 s / 18 s |
| Singletree | 1 s | 3 s | 12 s / 22 s |

Twelve sessions of three tenants taking turns on four slots, 200 calls, mean of 40 seeds. A hit
means the call got the slot whose cache still holds that session:

| Pause between a user's turns | Any free slot | Singletree |
|---|---:|---:|
| 10 to 40 s | 17% | 32% |
| 30 to 90 s | 30% | 70% |
| 60 to 180 s | 37% | 79% |

When every slot is always busy both policies score 0%: affinity only helps when there is a
choice. The simulation is `uv run python -m tests.scheduler.simulation`.

## Sandbox and store

- Docker sandbox: first command of a session (container start included) 526 ms median; later
  commands 208 ms median, 255 ms at the 95th percentile, of which 148 ms is `docker exec` itself.
- Snapshot of a 2,000-file workspace: 603 ms the first time, 86 ms when nothing changed.
- Single-event appends: 1,600 to 3,300 a second on SQLite; 340 to 1,360 a second on one
  PostgreSQL connection and 1,600 to 5,300 a second across 64 sessions. These varied a lot with
  the box's load.

## Crash and resume

Two end-to-end tests kill the server process with SIGKILL, once while the model is answering
and once while a shell command is running, and start it again. In both the run finishes, the
client that reconnects with its last event id receives the rest of the log with no gap and no
repeat, and the command that was running is not run a second time: the model is told it was
interrupted.

## Deployment

The image in `deploy/Dockerfile` was built and the compose stack was started with the scripted
model in place of llama.cpp. Health and readiness answered, a tenant and key were created with
the CLI, a tool call ran in a session container as a non-root user with no network, and deleting
the session removed the container. The llama.cpp service of the compose file was not started in
that check.
