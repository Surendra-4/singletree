# The arena

The arena runs agent harnesses on the tasks of this suite under the same conditions and records
results that can be compared: one model server, one wall clock, one grader. It is plain Python
(standard library only) and Docker. The workflow `.github/workflows/arena.yml` runs it on
GitHub's runners; `tests/bench/test_arena.py` tests the parts that need neither.

**Whose tasks these are.** The 30 tasks in `bench/tasks` are the suite Singletree is developed
and tuned on: its guards, prompts and defaults were built and ablated against them
(`singletree bench run` and `ablate`, `bench/README.md`). The authors of the other harnesses
never saw them. One category, `grounding` (the `ground-` tasks), tests what Singletree's
grounding feature was made for. Numbers from this suite are therefore a development reading,
not the comparison result. The result has to come from task sets Singletree was never tuned on.

```
PYTHONPATH=bench python3 -m arena fetch --model 4B --cache CACHE
docker build -t singletree-sandbox:latest -f deploy/sandbox.Dockerfile deploy
PYTHONPATH=bench python3 -m arena build --harness singletree,pi,mini-swe-agent
PYTHONPATH=bench python3 -m arena run --harness singletree,pi,mini-swe-agent \
  --task read-env-default,edit-median --repeats 1 --budget 1200 --checks none \
  --thinking off --sampling shipped --model 4B --cache CACHE --out OUT
PYTHONPATH=bench python3 -m arena.summarise OUT/attempts.jsonl
```

`fetch` downloads llama.cpp (build b13368, the Ubuntu x64 CPU archive) and the model
(`Qwen3.5-{0.8B,2B,4B}-Q4_K_M.gguf` from unsloth's repositories, at a fixed revision) and checks
both by sha256. `fetch` and `run` unpack the server again from the checked archive every time,
so a folder restored from a cache is never what runs. `build` builds `arena-base` on the sandbox image and
each harness's image on it. `run` makes the attempts; `--deadline UNIX_TIME` leaves out attempts
that could not end by then and records them as skipped. A harness or task named twice, or an
`--out` that already holds results, is refused.

## The arms

Four switches set the conditions of a run. Results of different settings are different arms,
and `summarise` keeps them apart.

- `--thinking off|server-default`. `off` (the workflow's default) starts the server with
  `--reasoning off`, which sets the chat template's `enable_thinking` to false for every request:
  the same switch Singletree sends per request. A request can still turn it back on with its own
  `chat_template_kwargs`; `request_fields` and `reasoning_calls` show whether one did. Under
  `server-default` the six other harnesses think (Qwen3.5's template thinks unless told not to)
  and Singletree does not, because it switches thinking off itself. A claim about harnesses needs
  both arms. In llama.cpp b13368 `--reasoning-budget 0` is a token budget that ends thinking at
  once, not this switch, and `--chat-template-kwargs '{"enable_thinking":false}'` is deprecated
  for it.
- `--sampling shipped|equal`. `shipped` (the default) starts the server without `--temp`: a
  harness that sends a temperature samples at it, and one that sends none gets the server's own
  default for the model. `equal --temp T` makes `T` the server's default for every request that
  sends none. A harness that sends its own still overrides it: Singletree sends 0.2 and
  little-coder 0.3 under either setting. The seed is the repeat (`--seed REPEAT`) in both. Each
  attempt records the server's default as `/props` reported it, and what each call carried and
  was sampled at (`temperature`).
- `--checks none|prompt|native`. `none` (the default): nobody hears of the task's completion
  checks. `prompt`: every prompt, Singletree's included, ends with "You can check your work
  with: `COMMAND`", and nothing more. `native`: as `prompt`, and Singletree also runs its own
  check loop: at its final answer it runs the checks and sends the model back with what failed,
  up to twice. No other harness has such a loop, so `summarise` marks this arm "Singletree's
  check loop on".
- `--model`, `--budget` (wall-clock seconds per attempt), `--repeats`.

## One attempt

1. A fresh `llama-server` is started: `-m MODEL --alias NAME --host BRIDGE --port 8081 -c 16384
   --parallel 1 --jinja -t THREADS --seed REPEAT`, plus `--temp T` under `--sampling equal` and
   `--reasoning off` under `--thinking off`, where NAME is the file name without `.gguf`, BRIDGE
   the address this machine has on Docker's default bridge and REPEAT the attempt's repeat
   (1, 2, ...). A restart per attempt empties the KV cache and the host-memory prompt cache
   (`--cache-ram`, 8 GiB by default in this build), so no attempt starts with a prompt another
   one left. The rig reads the server's sampling defaults back from `/props` and records them.
2. The recording proxy (`proxy.py`) starts in its own container, on the bridge and on the
   network `arena`, which is created with `--internal`. The rig waits until it listens and
   checks that its container runs.
3. The workspace is copied fresh from the task into `attempts/<task>.<repeat>.<harness>/work`,
   byte for byte (it stays empty for a harness that makes its own, as Singletree's runner does),
   and the adapter writes the harness's configuration into `.../home`.
4. The harness's container runs, from `arena-<harness>`, on the network `arena` only, as the
   user `arena`, with `--init --memory 4g --pids-limit 1024`, `work` mounted at `/workspace` (its
   working directory) and `home` at `/home/arena` (its `$HOME`). It gets the prompt; stdin is
   empty.
5. When it exits, or when `--budget` seconds have passed, the container is killed and removed,
   which ends every process it started.
6. The rig checks that the proxy still runs, stops it (it records calls still in flight as
   unfinished) and keeps its log, then checks that the server still runs and stops it.
7. A copy of the workspace the harness left, without the harness's own folders and backups
   (below), is graded in a clean container of the plain sandbox image, with no network:
   `.singletree/bench` is removed, the task's grader, original files and `bench/lib` are put
   there, and `sh .singletree/bench/grader/grade.sh` runs from the root under `timeout 180`, as
   `singletree bench` grades. Exit 0 is a pass.

Harnesses run one after another, never two against one server. Within a block (one task and
repeat) the harnesses take turns at going first.

## How an attempt ends

Every planned attempt gets one line in `attempts.jsonl`, with a `status`:

- `pass`: graded as solved, in time, with no rig error.
- `fail`: the grader failed it, or the budget ran out. A harness's own timeout, a crash of the
  harness after it reached the model, or a wrong answer is a fail.
- `rig_error`: the rig, not the harness, decided how it ended: the model server stopped; the
  proxy stopped, or printed a fault of its own (`PROXY FAULT` in `proxy/proxy.log`); Docker could
  not run the harness's command (exit 125, 126 or 127); the proxy could not reach the model
  server or lost it mid-answer; the harness made no model call at all; the grader's container
  failed (exit 125 to 127) or hung; the workspace could not be copied; the adapter failed.
  `rig_error` says which. A request that crashes the server is a rig error too, which forgives
  the harness that sent it, so `summarise` lists every rig error for a look.
- `skipped`: not made, with `reason`: it could not end by the deadline, or a stop signal (the
  job's time limit, a cancel) came before or during it. The rig records these as the signal
  arrives. `summarise` also adds, as skipped, any attempt `run.json` planned that has no line.

A harness's log that a kill left half written does not stop the run: `extras` then holds
`unreadable` with the error, and `call_log_unreadable` counts proxy lines that could not be read.

## What is the same for every harness

- **Tools.** Every harness's image is `arena-base` plus its own runtime under `/opt/<harness>`,
  off `PATH`: the model's commands find the same programs everywhere (git, python3 with
  pytest, ripgrep, coreutils), not Node or the harness's Python.
- **Network.** The network `arena` is internal: no route out. On it are only the harness and
  the proxy, which forwards only `POST` to `/v1/chat/completions`, `/chat/completions`,
  `/v1/completions`, `/completions`, `/completion`, `/tokenize`, `/detokenize`,
  `/apply-template` and `GET` of `/health`, `/v1/health`, `/props`, `/models`, `/v1/models`.
  Anything else (slot actions, `HEAD`, `OPTIONS`, `PATCH`, for some) gets 403 and is recorded.
  The model server listens on the bridge only, which the harness's container is not on.
  Harnesses are told not to call home where they have a switch for it (below), so that a
  blocked call costs them no time. The push smoke checks the isolation: a listener on this
  machine's bridge address answers a container on Docker's bridge but not one on `arena`, and
  pypi.org is not reached from `arena`.
- **Hidden from the agent.** The grader and the original files are not in any container the
  agent can reach; results, other attempts and the server's logs are written outside it. The
  harness's own logs in `home` are writable by the agent's commands, as on a user's machine.
- **Model and accounting.** One server with the flags above; requests and responses pass
  through unchanged, each piece of a streamed answer as it comes. When a client goes away
  before its answer is complete (its own timeout, say), the proxy closes its request to the
  server at once, as llama-server does for a client of its own, so an abandoned request does
  not hold the server's one slot. Each attempt records, from the proxy's log, how many calls
  carried which value of each request field (`request_fields`).
- **Clock.** The budget is enforced from outside and includes each harness's start-up. A
  harness's own step or turn caps are set above anything an attempt can reach where the
  harness has them (see the adapters).
- **Context window.** 16384 tokens, told to each harness where it has a setting.
- **Grading.** The same function, image, user, network (`none`) and timeout for every harness.
  A harness's own folders at the top of the workspace (declared by its adapter: `.singletree`
  for Singletree; `.agent_state.json`, `.agent_state.meta.json`, `.mingbird`, `.mingbird_trash`
  and `todo.json` for Mingbird; none for the others) are left out of the graded copy, and so
  are its backups: an adapter's `own_suffixes` (`.bak` for Mingbird) leave out `X.bak` anywhere
  when X is a task file or a file there at the end. A `.bak` the task itself has is never left
  out. The rig refuses an own folder that any task's files use. The suite's grader also ignores
  `.singletree/`, `__pycache__` and `.pytest_cache` when it compares files.

## Known differences

### How each harness ships (kept as they are)

1. Thinking: Singletree sends `enable_thinking: false` on every request; the others send no
   thinking switch. Under `--thinking server-default` the model thinks for the six others and
   not for Singletree.
2. Sampling: Singletree sends temperature 0.2 and the seed; little-coder sends 0.3 (its default
   profile, read from its package directory); the others send no temperature or seed.
3. Output limit per call: Singletree 1024 tokens, little-coder 4096, Mingbird 8192, Pi and
   OpenCode what the window leaves after the prompt, mini-swe-agent and Goose none. With
   thinking on, an answer without a limit that repeats itself runs until the window is full.
4. Action format: Singletree asks for a JSON action under a schema, whose grammar the server
   enforces; the others use native tool calls.
5. System prompt and tools: the first request of an attempt is about 1.1k tokens for
   mini-swe-agent and Singletree, 1.5k for Pi, 2k for Goose and Mingbird, 5.1k for OpenCode
   (11 tools) and 5.7k for little-coder (26 tools). On a CPU every uncached prefill costs time.
6. Check loop: only Singletree has one, and only under `--checks native` (above).
7. Command environment: Singletree's commands run with `HOME` set to the workspace,
   `PYTHONDONTWRITEBYTECODE=1` and pytest's `-p no:cacheprovider`, in
   `/home/arena/workspaces/ses_...`; the others run in `/workspace` with the container's
   environment.
8. Timeouts, from their source and not measured. Per command: Singletree 120 s, mini-swe-agent
   30 s, Pi none, Goose 300 s, Mingbird 120 s. Per model call: Pi and little-coder 300 s idle,
   Singletree 600 s, Goose 600 s, OpenCode 5 minutes to the first byte, Mingbird 900 s without
   streaming. Tool output kept: Singletree 12k characters, mini-swe-agent 10k, Pi 50 KB or 2000
   lines.
9. Reasoning sent back: Goose puts the model's earlier `reasoning_content` back into later
   requests (seen in its logs); not checked for the others.
10. Compaction, as shipped: little-coder reserves 8192 and keeps 6144 tokens (its own setting
    for the window), Goose compacts at 80% of the window, Mingbird at 60, 75 and 90% of
    `AGENT_CTX`, mini-swe-agent never. Pi and OpenCode: see the arena's choices.
11. Turn caps: Mingbird 200 (fixed in its code), Goose 1000 (its default), the others none.
12. Guards that refuse actions: little-coder refuses `write` on an existing file; Mingbird,
    unattended, refuses `rm -rf`, access to `.env` files and installs.
13. Web tools: OpenCode, little-coder and Mingbird have them; here they fail for lack of a
    network.
14. Mingbird's system prompt is partly Chinese; in the smoke its model wrote its todo list in
    Chinese and answered in English.
15. Backups: Mingbird writes `X.bak` next to each file its edit tools change, and before a
    shell command that rewrites a named file. The graded copy leaves them out (above). Two tasks
    ship a `.bak` of their own (`ground-config-env`, `shell-conf-archive`); if Mingbird writes a
    backup over one of those, the grader sees the change, as a user would.
16. OpenCode offers the model a `question` tool (ask the user). In `opencode run` at 2.7.0 a
    call is cancelled at once with a message telling the model to go on without an answer, so a
    headless run does not wait on it (read in its source at the tag, not seen in a run). It is
    left on, as shipped.
17. little-coder's thinking budget: 4096 tokens per turn; a turn that thinks longer ends a
    headless run with exit 0 (its issue #155). It can happen only under `server-default`
    thinking, and should be named next to any numbers from that arm.
18. Singletree runs through `bench run` with its default features (no per-model profile) and
    the `unsafe-process` sandbox driver in its arena container, not its production sandbox.
19. Installs are visible: each harness's files under `/opt/<harness>` can be read by the
    model's commands (Pi's model once searched `/opt/pi`), and Mingbird's source runs on the
    same `python3` the model's commands use.

### What the arena chose

1. The tasks: this suite, which is Singletree's own (top of this file).
2. The window: 16384 tokens, one slot. It costs OpenCode and little-coder, whose system
   prompts take about 5k tokens, far more than Singletree's 1.1k.
3. Compaction where the default cannot work in 16384 tokens: Pi's `reserveTokens` lowered from
   16384 to 4096 and `keepRecentTokens` from 20000 to 8192; OpenCode's `compaction.keep.tokens`
   lowered from 15000 to 8192.
4. Goose loads only its developer extension (`--no-profile --with-builtin developer`), as
   Goose's own benchmark runs name their extensions; a user's Goose may load more.
5. Session titles off: OpenCode's `--title arena` and Goose's `GOOSE_DISABLE_SESSION_NAMING`
   each save a model call on the server's one slot, which helps those two.
6. Sampling and thinking: the arms above (`--sampling`, `--thinking`). The seed is the repeat
   for every harness.
7. Approval prompts off for all: `--yolo`, `--auto`, `GOOSE_MODE=auto`, `accept-all`,
   `AGENT_UNATTENDED=1`.
8. Builds: Mingbird from source at its tag, not its desktop release build; Goose's static (musl)
   build.
9. CPU: llama-server runs with `-t` equal to every CPU of the machine, and the harness's
   container has no CPU limit. On a 4-CPU runner, whatever the harness itself computes (Bun,
   Node, Python, per-step git snapshots, file watchers) takes CPU from the server's threads, so
   a busier harness is also served more slowly. Not measured; each attempt records the server's
   speed (`prompt_per_s`, `generated_per_s`).
10. Runners: GitHub's runners have different CPUs (four types seen so far). All harnesses on a
    task share a job and so a runner, but an outcome near the budget depends on the runner.
11. Calls cut off by the end of an attempt: their tokens are not known and not counted.

## The adapters

| harness | version | how it runs | set by the arena |
|---|---|---|---|
| `singletree` | this checkout | `singletree bench run` on a suite of one task, `unsafe-process` sandbox driver (commands run in the harness's container) | `--retries 0`, `--seed REPEAT`, `--leave-workspaces`, `--budget max_steps=1000000 max_seconds=1000000 max_tokens=1000000000`, `context_window = 16384`; the checks as `[[checks]]` only under `--checks native` |
| `pi` | 1.12.0 (npm) | `pi --mode json --no-session --provider arena --model NAME -- PROMPT` | a custom provider (`openai-completions`, `contextWindow` 16384), `compaction.reserveTokens` 4096 and `keepRecentTokens` 8192, `PI_OFFLINE=1` |
| `mini-swe-agent` | 3.1.0 (PyPI) | `mini --yolo --exit-immediately --cost-limit 0 --model openai/NAME -c mini.yaml ... --task PROMPT` | `model.model_kwargs.api_base`, `model.context_window` 16384, `MSWEA_CONFIGURED`, `LITELLM_LOCAL_MODEL_COST_MAP` |
| `opencode` | 2.7.0 (GitHub release, Linux x64 binary) | `opencode run --standalone --auto --format json --title arena --model arena/NAME PROMPT` | a provider in `~/.config/opencode/opencode.json` on the bundled `@opencode/ai/providers/openai-compatible` package, `limit.context` 16384, `compaction.keep.tokens` 8192, `OPENCODE_DISABLE_AUTOUPDATE`, `OPENCODE_DISABLE_MODELS_FETCH` |
| `goose` | 1.64.0 (GitHub release, static Linux x64 build) | `goose run --no-profile --with-builtin developer --no-session --output-format stream-json -t PROMPT` | `GOOSE_PROVIDER=openai`, `OPENAI_HOST` (the proxy), `OPENAI_BASE_PATH=v1/chat/completions`, `GOOSE_CONTEXT_LIMIT=16384`, `GOOSE_MODE=auto`, `GOOSE_DISABLE_KEYRING`, `GOOSE_TELEMETRY_OFF`, `GOOSE_DISABLE_SESSION_NAMING` |
| `little-coder` | 1.21.0 (npm; runs Pi 1.12.0) | `little-coder --no-update-check --mode json --no-session --model llamacpp/NAME -- PROMPT` | an entry for its `llamacpp` provider (`contextWindow` 16384) in the file `LITTLE_CODER_MODELS_FILE` names, `LLAMACPP_BASE_URL`, `LITTLE_CODER_PERMISSION_MODE=accept-all`, `LITTLE_CODER_NO_UPDATE_CHECK`, `PI_OFFLINE=1` |
| `mingbird` | 3.4.2 (source at the tag's commit, from GitHub; the image's python3) | `python3 ollama_agent.py NAME ~/task.md /workspace --new` | `local_backend` `{"type": "openai", "base_url": PROXY}` in `~/.ollama_agent/config.json`, `AGENT_UNATTENDED=1`, `AGENT_CTX=16384`, `AGENT_TIME_BUDGET_PARSE=0`; own suffix `.bak` |

Pi has no turn cap. mini-swe-agent's `mini.yaml` has no step limit; it ends a run after three
responses in a row without a usable tool call, and gives each command 30 seconds; both are its
defaults and are kept. OpenCode has no step cap; `--auto` approves what its policy would ask
about (reading `.env` files), which a headless run otherwise refuses. Goose's turn cap stays at
its default, 1000. Its static (musl) build is used because Goose's own Dockerfile gives the
glibc build shared libraries (libgomp1, libdbus-1-3, libxcb1) the sandbox image does not have;
what the static build leaves out (keyring, local inference, self-update, the models.dev
refresh, "code mode") is off or unused here. little-coder keeps all its own defaults: its
system prompt and tools, the compaction it sets for the window, its temperature, no turn cap,
and its thinking budget. Mingbird's Linux release download is a build of its desktop app, so
its source is used; its one-shot command needs only Python's standard library. It keeps its
defaults and reads no time budget out of the task's text, as its code asks of comparison runs.

### Adding a harness

A module `harnesses/<name with _ for ->.py` defines `ADAPTER = Adapter(...)` (`core.py`):

- `name`, and `version`: the pinned version its Dockerfile installs.
- `dockerfile`: next to the module. It starts `ARG BASE` / `FROM ${BASE}`, installs the
  harness at the pinned version under `/opt/<name>`, leaves `PATH` alone, writes
  `/opt/<name>/VERSIONS.txt` (what was installed, resolved dependencies included), and
  downloads only from GitHub releases, npm or PyPI. `build_args` and `build_context` (default:
  the Dockerfile's directory) are passed to `docker build`.
- `launch(attempt) -> Launch`: writes the harness's configuration under `attempt.home` (mounted
  at `/home/arena`) and returns the command to run in `/workspace`, extra environment variables, and
  `settings`, a JSON-able record of everything the adapter set. It points the harness at
  `attempt.base_url` with model `attempt.model`, tells it `attempt.context_window`, passes
  `attempt.prompt` unchanged, turns off approval prompts and anything that calls home, and sets
  any step or turn cap high enough that the clock ends the run.
- `workspace(home, work)`: where the workspace is after the run; by default `work`. A harness
  that makes its own workspace (from the task files the adapter writes) gets an empty `work`.
- `extras(home)`: optional facts from the harness's own logs, such as how it says it ended.
- `own_dirs`: names the harness writes for itself at the top of the workspace (its state or
  settings folder). The graded copy leaves them out. Only names no task's files use.
- `own_suffixes`: suffixes of the backups it writes beside files, such as `.bak` (above).

## Results

`OUT/attempts.jsonl` has one line per planned attempt. A skipped one has the fields that name it
and its conditions, `status` and `reason`. A made one has:

| field | meaning |
|---|---|
| `harness`, `harness_version`, `adapter` | which harness (Singletree's version is the package's and the commit's, with `-dirty` for uncommitted changes), and the adapter's `settings` |
| `task`, `repeat`, `checks`, `budget_s`, `model`, `thinking`, `sampling`, `temp` | the conditions |
| `status`, `rig_error` | `pass`, `fail`, `rig_error` or `skipped` (above), and what the rig error was |
| `server_defaults` | the server's sampling defaults as its `/props` reported them at the start (temperature, seed, top_k, top_p, min_p, typical_p, penalties, max_tokens) |
| `temperature` | `server_default`; `sent`: how many model calls carried which temperature, `(not sent)` for none; `used`: how many were sampled at which, the server's default for those that sent none |
| `cpu`, `started_at` | the runner's processor (GitHub's runners differ, and so does their speed); when the attempt started (UTC) |
| `pass` | `status` is `pass` |
| `workspace_passes` | the grader's verdict alone, also for an attempt out of time |
| `timed_out` | the budget ran out and the container was killed |
| `exit_code`, `seconds` | of the harness's container; `seconds` includes its start |
| `model_calls`, `completed_calls` | calls to a completion path, all of them and those that ended with a complete answer |
| `prompt_tokens`, `cached_tokens`, `generated_tokens` | sums over the completed calls, as llama-server counted them (`timings`: `cache_n + prompt_n`, `cache_n`, `predicted_n`; `usage` only where there were no timings) |
| `aborted_calls`, `aborted_generated_tokens` | calls the harness dropped while it still ran (a client timeout, or a call left behind as it exited), and the pieces of answer they got, about a token each |
| `unfinished_calls` | calls cut off by the end of the attempt: still running when the proxy stopped, or dropped once the kill began. Their tokens are not known |
| `call_seconds` | the wall time of each model call, in order |
| `first_request_tokens`, `first_request_tools`, `first_request_bytes` | of the first model call: system prompt, tool definitions and prompt |
| `request_fields` | per request field other than messages, tools and `response_format`: how many model calls carried which value; `(not sent)` counts calls without it, for which the server's defaults decide. The sampling fields (temperature, seed, top_k, top_p, min_p, max_tokens, max_completion_tokens, chat_template_kwargs, reasoning_effort) are always listed |
| `responses` | model calls by kind: `tool_call` (native), `structured_tool_call` (an answer in the schema the request asked for that names a tool: Singletree's JSON action), `structured` (such an answer that names none: Singletree's final answer), `text_tool_call` (text that looks like a tool call: `<tool_call>`, `<function=`, `"name": ..., "arguments":` and the like), `text`, `empty`, `aborted`, `cut` |
| `finish_reasons`, `reasoning_calls` | finish reasons by count; calls whose answer had reasoning text |
| `blocked_calls`, `other_calls`, `upstream_errors` | refused paths; calls that were not model calls; calls on which the proxy could not reach the server or lost it |
| `call_log_unreadable` | lines of the proxy's log that could not be read |
| `prompt_per_s`, `generated_per_s` | the server's speed over the attempt, to compare runners |
| `grader_output` | the end of what the grader printed |
| `left_out`, `left_out_backups` | the adapter's own folders that were in the workspace, and the backups (`own_suffixes`), left out of the graded copy |
| `extras` | the adapter's `extras`, or `unreadable` with the error |
| `containers_left` | arena containers still there after the attempt: should be empty |
| `logs` | the attempt's folder and the workspace the harness left |

Each attempt's folder holds `prompt.txt`, `launch.json`, `stdout.txt` and `stderr.txt` of the
harness, `server.log`, `proxy/calls.jsonl` (a line per call: request shape, the last message,
when the first bytes of the answer came, which llama-server may send before the first token,
the answer's start, tool calls, tokens, timings, and `client_gone`, `unfinished`,
`upstream_error` or `upstream_reset` when it did not end normally), `proxy/proxy.log`,
`proxy/first_request.json` (the first model call's body, whole), `home/` (the harness's
configuration and own logs), `work/` or the adapter's workspace, and `graded/` (the copy the
grader ran on). `run.json` holds the conditions: harness versions, tasks, the server's flags
(with `REPEAT` for the seed), version and a hash of its unpacked folder (`server_files_sha256`),
thinking, sampling and `temp`, per harness the temperatures its calls were sampled at, each
adapter's own folders and suffixes, the model's sha256, the versions the sandbox image has of
python3, pytest, git and ripgrep (`sandbox_packages`: its Dockerfile does not pin them, and the
grader runs in it), the image ids, the machine (CPU, Docker's version, the runner's image), and
the plan: every attempt, in order. `versions/<harness>.txt` is each image's `VERSIONS.txt`.

`summarise.py` prints, per arm, each harness's planned attempts, conclusive ones (passes and
fails), passes and pass rate over those, timeouts, rig errors, skipped, median seconds, mean
model calls, first-request tokens, prompt, cached and generated tokens, and the attempts in
which no answer asked for a tool (neither a native call, nor a schema action naming one, nor a
call printed as text: the same test for every harness). A second table gives each harness's
passes over the (task, repeat) pairs conclusive for every harness, with the number of pairs
kept and left out; then every rig error and skipped attempt, with why. Files whose attempts
differ in model, thinking, checks, budget, sampling or a harness's version are refused unless
`--arms` keeps them apart; the same attempt twice is an error.
