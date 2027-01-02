# The arena

The arena runs agent harnesses on the tasks of this suite under the same conditions and records
results that can be compared: one model server, one wall clock, one grader. It is plain Python
(standard library only) and Docker. The workflow `.github/workflows/arena.yml` runs it on
GitHub's runners; `tests/bench/test_arena.py` tests the parts that need neither.

```
PYTHONPATH=bench python3 -m arena fetch --model 4B --cache CACHE
docker build -t singletree-sandbox:latest -f deploy/sandbox.Dockerfile deploy
PYTHONPATH=bench python3 -m arena build --harness singletree,pi,mini-swe-agent
PYTHONPATH=bench python3 -m arena run --harness singletree,pi,mini-swe-agent \
  --task read-env-default,edit-median --repeats 1 --budget 1200 --checks none \
  --thinking server-default --model 4B --cache CACHE --out OUT
PYTHONPATH=bench python3 -m arena.summarise OUT/attempts.jsonl
```

`fetch` downloads llama.cpp (build b13368, the Ubuntu x64 CPU archive) and the model
(`Qwen3.5-{0.8B,2B,4B}-Q4_K_M.gguf` from unsloth's repositories, at a fixed revision) and checks
both by sha256. `build` builds `arena-base` on the sandbox image and each harness's image on it.
`run` makes the attempts; `--deadline UNIX_TIME` leaves out attempts that could not end by then
and lists them in `run.json`.

## One attempt

1. A fresh `llama-server` is started: `-m MODEL --alias NAME --host BRIDGE --port 8081 -c 16384
   --parallel 1 --jinja -t THREADS --temp 0.2 --seed REPEAT`, plus `--reasoning off` under
   `--thinking off`, where NAME is the file name without `.gguf`, BRIDGE the address this
   machine has on Docker's default bridge and REPEAT the attempt's repeat (1, 2, ...). A restart
   per attempt empties the KV cache and the host-memory prompt cache (`--cache-ram`, 8 GiB by
   default in this build), so no attempt starts with a prompt another one left. The rig reads
   the server's sampling defaults back from `/props` and records them.
2. The recording proxy (`proxy.py`) starts in its own container, on the bridge and on the
   network `arena`, which is created with `--internal`.
3. The workspace is copied fresh from the task into `attempts/<task>.<repeat>.<harness>/work`,
   byte for byte (it stays empty for a harness that makes its own, as Singletree's runner does),
   and the adapter writes the harness's configuration into `.../home`.
4. The harness's container runs, from `arena-<harness>`, on the network `arena` only, as the
   user `arena`, with `--init --memory 4g --pids-limit 1024`, `work` mounted at `/workspace` (its
   working directory) and `home` at `/home/arena` (its `$HOME`). It gets the prompt; stdin is
   empty.
5. When it exits, or when `--budget` seconds have passed, the container is killed and removed,
   which ends every process it started. Running out of time is a fail, for every harness.
6. The proxy is stopped (it records calls still in flight as unfinished), then the server.
7. A copy of the workspace the harness left, without the harness's own folders (below), is
   graded in a clean container of the plain sandbox image, with no network:
   `.singletree/bench` is removed, the task's grader, original files and `bench/lib` are put
   there, and `sh .singletree/bench/grader/grade.sh` runs from the root under `timeout 180`, as
   `singletree bench` grades. Exit 0 is a pass.

Harnesses run one after another, never two against one server. Within a block (one task and
repeat) the harnesses take turns at going first.

## What is the same for every harness, and what is not

- **Tools.** Every harness's image is `arena-base` plus its own runtime under `/opt/<harness>`,
  off `PATH`: the model's commands find the same programs everywhere (git, python3 with
  pytest, ripgrep, coreutils), not Node or the harness's Python.
- **Network.** The network `arena` is internal: no route out. On it are only the harness and
  the proxy, which forwards only `POST` to `/v1/chat/completions`, `/chat/completions`,
  `/v1/completions`, `/completions`, `/completion`, `/tokenize`, `/detokenize`,
  `/apply-template` and `GET` of `/health`, `/v1/health`, `/props`, `/models`, `/v1/models`.
  Anything else (slot actions, for one) gets 403 and is recorded. The model server listens on
  the bridge only, which the harness's container is not on. Harnesses are told not to call
  home where they have a switch for it (below), so that a blocked call costs them no time.
  The push smoke checks the isolation: a listener on this machine's bridge address answers a
  container on Docker's bridge but not one on `arena`, and pypi.org is not reached from `arena`.
- **Hidden from the agent.** The grader and the original files are not in any container the
  agent can reach; results, other attempts and the server's logs are written outside it. The
  harness's own logs in `home` are writable by the agent's commands, as on a user's machine.
- **Model and accounting.** One server with the flags above; requests and responses pass
  through unchanged. The server's defaults are what Singletree sends, temperature 0.2 and the
  repeat as the seed, so a harness that sends neither samples as Singletree does. A harness
  that sends its own values keeps them; each attempt records, from the proxy's log, how many
  calls carried which value of each field (`request_fields`).
- **Thinking.** `--thinking server-default` leaves it to the chat template and the harness
  (Qwen3.5's template thinks unless told not to). `--thinking off` starts the server with
  `--reasoning off`, which sets the template's `enable_thinking` to false for every request:
  the same switch Singletree sends per request. A request can still turn it back on with its
  own `chat_template_kwargs`; `request_fields` and `reasoning_calls` show whether one did.
  In llama.cpp b13368 `--reasoning-budget 0` is a token budget that ends thinking at once, not
  this switch, and `--chat-template-kwargs '{"enable_thinking":false}'` is deprecated for it.
- **Clock.** The budget is enforced from outside. A harness's own step or turn caps are set
  above anything an attempt can reach where the harness has them (see the adapters).
- **Context window.** 16384 tokens, told to each harness where it has a setting.
- **Prompt.** The task's prompt as it is. With `--checks prompt` the task's completion checks
  are added at its end for every harness: "You can check your work with: `COMMAND`". With
  `--checks none` nobody is told.

- **Grading.** A harness's own folders at the top of the workspace (declared by its adapter:
  `.singletree` for Singletree; `.agent_state.json`, `.agent_state.meta.json`, `.mingbird`,
  `.mingbird_trash` and `todo.json` for Mingbird; none for Pi, mini-swe-agent, OpenCode, Goose
  and little-coder) are left out of the graded copy; the rig refuses a name that any task's
  files use. The suite's grader also ignores
  `.singletree/`, `__pycache__` and `.pytest_cache` when it compares files.

Known differences, left as they are because they are how each harness works: Singletree
switches the model's thinking off where the chat template has a switch and asks for a JSON
action under a schema; the others use native tool calls and send no thinking switch, so under
`--thinking server-default` the model thinks for them. little-coder sends temperature 0.3;
the others send no sampling field and get the server's. Output limits per call differ:
Singletree asks for at most 1024 tokens, little-coder 4096, Mingbird 8192, Pi and OpenCode
for what the window leaves after the prompt, mini-swe-agent and Goose set none. System
prompts and tool sets differ a great deal (the first request of an attempt is about 1.1k
tokens for mini-swe-agent and Singletree, 1.5k for Pi, 2k for Goose and Mingbird, 5.1k for
OpenCode, 5.7k for little-coder), which on a CPU costs time as well as context.

## The adapters

| harness | version | how it runs | set by the arena |
|---|---|---|---|
| `singletree` | this checkout | `singletree bench run` on a suite of one task, `unsafe-process` sandbox driver (commands run in the harness's container) | `--retries 0`, `--seed REPEAT`, `--leave-workspaces`, `--budget max_steps=1000000 max_seconds=1000000 max_tokens=1000000000`, `context_window = 16384`; checks as `[[checks]]` only under `--checks prompt` |
| `pi` | 1.12.0 (npm) | `pi --mode json --no-session --provider arena --model NAME -- PROMPT` | a custom provider (`openai-completions`, `contextWindow` 16384), `compaction.reserveTokens` 4096 and `keepRecentTokens` 8192, `PI_OFFLINE=1` |
| `mini-swe-agent` | 3.1.0 (PyPI) | `mini --yolo --exit-immediately --cost-limit 0 --model openai/NAME -c mini.yaml ... --task PROMPT` | `model.model_kwargs.api_base`, `model.context_window` 16384, `MSWEA_CONFIGURED`, `LITELLM_LOCAL_MODEL_COST_MAP` |
| `opencode` | 2.7.0 (GitHub release, Linux x64 binary) | `opencode run --standalone --auto --format json --title arena --model arena/NAME PROMPT` | a provider in `~/.config/opencode/opencode.json` on the bundled `@opencode/ai/providers/openai-compatible` package, `limit.context` 16384, `compaction.keep.tokens` 8192, `OPENCODE_DISABLE_AUTOUPDATE`, `OPENCODE_DISABLE_MODELS_FETCH` |
| `goose` | 1.64.0 (GitHub release, static Linux x64 build) | `goose run --no-profile --with-builtin developer --no-session --output-format stream-json -t PROMPT` | `GOOSE_PROVIDER=openai`, `OPENAI_HOST` (the proxy), `OPENAI_BASE_PATH=v1/chat/completions`, `GOOSE_CONTEXT_LIMIT=16384`, `GOOSE_MODE=auto`, `GOOSE_DISABLE_KEYRING`, `GOOSE_TELEMETRY_OFF`, `GOOSE_DISABLE_SESSION_NAMING` |
| `little-coder` | 1.21.0 (npm; runs Pi 1.12.0) | `little-coder --no-update-check --mode json --no-session --model llamacpp/NAME -- PROMPT` | an entry for its `llamacpp` provider (`contextWindow` 16384) in the file `LITTLE_CODER_MODELS_FILE` names, `LLAMACPP_BASE_URL`, `LITTLE_CODER_PERMISSION_MODE=accept-all`, `LITTLE_CODER_NO_UPDATE_CHECK`, `PI_OFFLINE=1` |
| `mingbird` | 3.4.2 (source at the tag's commit, from GitHub; the image's python3) | `python3 ollama_agent.py NAME ~/task.md /workspace --new` | `local_backend` `{"type": "openai", "base_url": PROXY}` in `~/.ollama_agent/config.json`, `AGENT_UNATTENDED=1`, `AGENT_CTX=16384`, `AGENT_TIME_BUDGET_PARSE=0` |

Pi's default `reserveTokens` (16384) would compact before every turn in a 16384-token window,
so it is lowered. Pi has no turn cap. mini-swe-agent's `mini.yaml` has no step limit; it ends a
run after three responses in a row without a usable tool call, and gives each command 30
seconds; both are its defaults and are kept. OpenCode has no step cap; its compaction keeps
15000 recent tokens by default, which a 16384-token window cannot hold once it compacts, so
that is lowered to half the window, as for Pi. `--auto` approves what its policy would ask
about (reading `.env` files), which a headless run otherwise refuses; `--title` saves the call
in which it would ask the model for a session title. Goose loads only its developer extension
(write, edit, shell, tree, read_image), as Goose's own benchmark runs name their extensions;
its turn cap stays at the default, 1000, and it compacts at 80% of the window, both defaults;
`GOOSE_DISABLE_SESSION_NAMING` saves its title call. Its static (musl) build is used: Goose's
own Dockerfile gives the glibc build shared libraries (libgomp1, libdbus-1-3, libxcb1) the
sandbox image does not have, and what the static build leaves out (keyring, local inference,
self-update, the models.dev refresh, "code mode") is off or unused here. little-coder keeps
all its own defaults: its system prompt and tools, the compaction it sets for the window, the
temperature of its default profile (0.3), no turn cap, and its thinking budget of 4096
tokens per turn, which ends a headless run when a turn thinks longer (its issue #155).
Mingbird's Linux release download is a build of its desktop app, so its source is used; its
one-shot command needs only Python's standard library. It keeps its defaults (no sampling or
thinking field sent, at most 8192 tokens per answer, its small-model mode for a 4B model, a
200-turn cap fixed in its code) and reads no time budget out of the task's text, as its code
asks of comparison runs. It writes `<file>.bak` next to each file it edits, as a backup the
model is told about; those stay in the graded copy.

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

## Results

`OUT/attempts.jsonl` has one line per attempt:

| field | meaning |
|---|---|
| `harness`, `harness_version`, `adapter` | which harness, and the adapter's `settings` |
| `task`, `repeat`, `checks`, `budget_s`, `model`, `thinking` | the conditions |
| `server_defaults` | the server's sampling defaults as its `/props` reported them at the start (temperature, seed, top_k, top_p, min_p, typical_p, penalties, max_tokens) |
| `cpu`, `started_at` | the runner's processor (GitHub's runners differ, and so does their speed); when the attempt started (UTC) |
| `pass` | graded as solved, in time, with no rig error |
| `workspace_passes` | the grader's verdict alone, also for an attempt out of time |
| `timed_out` | the budget ran out and the container was killed |
| `exit_code`, `seconds` | of the harness's container; `seconds` includes its start |
| `rig_error` | the rig failed (the model server stopped, a container would not start); not a fail of the harness |
| `model_calls` | calls to a completion path, unfinished ones included |
| `prompt_tokens`, `cached_tokens`, `generated_tokens` | sums over the calls, as llama-server counted them (`timings`: `cache_n + prompt_n`, `cache_n`, `predicted_n`; `usage` only where there were no timings) |
| `call_seconds` | the wall time of each model call, in order |
| `first_request_tokens`, `first_request_tools`, `first_request_bytes` | of the first model call: system prompt, tool definitions and prompt |
| `request_fields` | per request field other than messages, tools and `response_format`: how many model calls carried which value; `(not sent)` counts calls without it, for which the server's defaults decide. The sampling fields (temperature, seed, top_k, top_p, min_p, max_tokens, max_completion_tokens, chat_template_kwargs, reasoning_effort) are always listed |
| `responses` | model calls by kind: `tool_call` (native), `structured` (the request asked for a schema; Singletree's JSON action), `text_tool_call` (text that looks like a tool call: `<tool_call>`, `<function=`, `"name": ..., "arguments":` and the like), `text`, `empty`, `cut` (cut off by the end of the attempt) |
| `finish_reasons`, `reasoning_calls` | finish reasons by count; calls whose answer had reasoning text |
| `unfinished_calls`, `blocked_calls`, `other_calls` | model calls cut off by the end of the attempt (their tokens are not counted: the server never reported them); refused paths; calls that were not model calls |
| `prompt_per_s`, `generated_per_s` | the server's speed over the attempt, to compare runners |
| `grader_output` | the end of what the grader printed |
| `left_out` | the adapter's own folders that were in the workspace and so left out of the graded copy |
| `extras` | the adapter's `extras` |
| `containers_left` | arena containers still there after the attempt: should be empty |
| `logs` | the attempt's folder and the workspace the harness left |

Each attempt's folder holds `prompt.txt`, `launch.json`, `stdout.txt` and `stderr.txt` of the
harness, `server.log`, `proxy/calls.jsonl` (a line per call: request shape, the last message,
when the first bytes of the answer came, which llama-server may send before the first token,
the answer's start, tool calls, tokens, timings), `proxy/first_request.json` (the first model
call's body, whole), `home/` (the harness's configuration and own logs), `work/` or the
adapter's workspace, and `graded/` (the copy the grader ran on). `run.json` holds the
conditions: harness versions, tasks, the server's flags (with `REPEAT` for the seed) and
version, thinking, each adapter's own folders, the model's sha256, the machine's CPU, and
attempts not run. `versions/<harness>.txt` is each image's `VERSIONS.txt`.

`summarise.py` prints per harness: attempts, passes, timeouts, rig errors, median seconds, mean
model calls, first-request tokens, prompt, cached and generated tokens, and the attempts with no
tool call (neither a native call nor a structured answer). It refuses files whose attempts ran
under different models, checks, thinking or budgets.
