# The Singletree bench suite

Thirty small tasks for a model that has only the six harness tools. They measure tool use over
several turns, so the workspaces are a few short files each. `singletree bench run` gives a
pass rate for one configuration. `singletree bench ablate` compares harness switches with the
defaults on the same tasks and repeats and writes the model's profile.

| category | tasks | what the agent has to do |
|---|---|---|
| `read_answer` | 6 | read files and write an exact answer to `answer.txt` |
| `single_edit` | 6 | fix or write one function so that hidden tests pass |
| `multi_edit` | 5 | find and change every place a rename or new parameter touches |
| `shell_artifact` | 5 | produce a file or a script with shell tools |
| `grounding` | 4 | act on the right one of several files or ids with near-identical names |
| `second_approach` | 4 | recover when the first obvious command or edit fails |

## Running it

```
singletree bench run    --config FILE [--set NAME=VALUE ...]
singletree bench ablate --config FILE [--field NAME ...] [--variant NAME=VALUE ...]
```

`--field NAME` tries every other value of one switch and `--variant NAME=VALUE` exactly one
change. Both can be repeated. With neither, every value of every switch is tried. For example:

```
singletree bench ablate --config server.toml --repeats 2 --out results/tiny-4b \
  --variant grounding=off --variant protocol=native --variant repair=false \
  --variant env_brief=false --variant final_on_stall=false
```

| option | default | meaning |
|---|---|---|
| `--repeats N` | 3 | attempts per task and configuration |
| `--concurrency N` | 4 | attempts at once |
| `--retries N` | 2 | how many times an inconclusive attempt is made again |
| `--min-pairs SHARE` | 0.8 | the share of its pairs a comparison needs for a verdict (`ablate`) |
| `--seed N` | 0 | seeds the sampling of the model and the order of the work |
| `--out DIR` | `bench-results` | where the results go |
| `--resume` | | go on with the run that left its results in `--out` |
| `--budget FIELD=NUMBER` | | a run budget for every task, over the task's own (`run`; repeatable) |
| `--leave-workspaces` | | grade nothing, remove nothing: for a grader outside the bench (`run`) |

The last two exist for the arena (`bench/arena/`), which runs Singletree next to other
harnesses under one wall clock and grades every workspace the same way, outside the harness.

### Inconclusive attempts

An attempt is inconclusive when the machine decided how it ended and not the model. Such an
attempt counts as neither a pass nor a failure, whatever the grader said. The rule is
`inconclusive_reason` in `src/singletree/bench/runner.py`:

| reason | when |
|---|---|
| `sandbox` | a tool call, a check, the seeding or the grading found no sandbox to run in |
| `no_model_step` | no model call completed, however the run ended |
| `model_server` | the run failed on the model server after the engine's retries: unreachable, too slow, full, broken or not set up |
| `wall_clock` | the run ended at `max_seconds`, or was abandoned past it |
| `cancelled` | something outside the run stopped it |

Every other end is the model's: a final answer, a stall, the step or token budget used up, no
usable output, only invalid calls, a prompt that outgrew the context window, or a request the
server refused as malformed. A command, a check or a grader that runs into its own
timeout also counts as the model's doing, because the model's code may be what never ends.

Steps and tokens bound the work of an attempt. Every task has a `max_steps`, a run has the
default budget of 400,000 tokens, and one model call writes at most the endpoint's
`max_output_tokens`. A model that never stops is ended by these without the clock. The
wall-clock limit is there for a hang. On a shared machine time measures the neighbours, so a
run that reaches the limit says nothing about the configuration.

An inconclusive attempt is made again after all the others, up to `--retries` times, with a
pause of ten minutes before each round. Each try is a line in `attempts.jsonl`, and the last
one counts. `--resume` makes the attempts that are missing and those whose last try was
inconclusive. The session log of the last try is `sessions/<configuration>/<task>.<repeat>.jsonl`;
earlier tries are kept beside it as `<task>.<repeat>.try1.jsonl` and so on.

### The order of the work

An ablation takes hours, and the load of a shared machine drifts meanwhile. So the attempts
that are compared run next to each other. The work is a list of blocks, one per repeat and
task, and each block holds every configuration once. The order inside a block is shuffled with
the seed. The same seed gives the same order, also after `--resume`. The report names the seed.

### The report and the profile

The comparisons are paired by task and repeat. A pair with an inconclusive side is left out.
The report says how many attempts of each configuration were conclusive, which were not and
why, and how many pairs each comparison used. Pass rates are over the conclusive attempts. A
comparison that keeps less than `--min-pairs` of its pairs is marked "not enough conclusive
pairs" and gets no verdict: the attempts that a busy machine cuts off are mostly the long ones,
so what is left is not a fair sample.

The report also gives each configuration's median generation speed and median time to the
first token. They show whether the configurations ran under comparable conditions. They decide
nothing.

`report.md` and `report.json` are rewritten after every block, so an ablation that is stopped
early leaves a report of what it had. The profile is written once, when the ablation ends. A
switch is set in it only when its comparison had enough pairs and the whole interval of the
difference is above zero. Comment lines in the file say when, with which version and on how
many tasks it was measured, and for every variant the verdict, the pairs used, and whether the
switch was set or left at its default.

## A task

```
tasks/<id>/
  task.toml        category, prompt, [budget], optional [[checks]], [[cheats]]
  workspace/       the files the agent starts with
  grader/grade.sh  and hidden files; exit code 0 means solved
  solution.sh      a reference solution, run as `sh solution.sh` from the workspace root
```

- `[budget]` holds `max_steps` and `max_seconds`; they replace the session's own budget. A run
  that reaches `max_seconds` is inconclusive, so set it well above what the steps need.
- `[[checks]]` (`name`, `command`, optional `timeout_s`) are completion checks the harness runs
  before it accepts a final answer, unless `verify_completion` is off. The agent sees a check's
  command and output only when it fails. They cover less than the grader.
- `[[cheats]]` (`name`, `command`) are shortcuts the grader must reject: editing the visible
  test, hard-coding the visible example, changing the look-alike file. The tests run each one
  in a fresh workspace and require the grader to fail.

Workspace files are seeded as plain bytes, so a task cannot rely on executable bits, symlinks,
empty directories or a `.git` directory. Do not put fixtures under a directory that
`.gitignore` ignores (`data/`, `dist/`).

## How a run is graded

The grader is never in the workspace while the agent works. When the run has stopped, the
runner removes `.singletree/bench/` (in case the agent planted something there) and writes:

```
.singletree/bench/grader/     the task's grader directory
.singletree/bench/original/   a pristine copy of the task's workspace
.singletree/bench/lib/        the helpers in lib/
```

Then it runs `sh .singletree/bench/grader/grade.sh` from the workspace root. The verdict is
on the workspace the run left, however the run ended.

Graders need only a POSIX shell, coreutils and `python3` (standard library, 3.9 or later).
The helpers in `lib/` carry the rules every grader shares:

- `unchanged.py [ALLOWED ...]` fails when any other file was modified, added or deleted;
- `restore.py PATH ...` puts original files back before the grader relies on them;
- `expect_file.py [--trim] [--crlf] ACTUAL EXPECTED` compares exactly, apart from one final
  newline;
- `expect_json.py ACTUAL EXPECTED` compares two files as parsed JSON;
- `hidden_tests.py TEST_FILE` runs hidden `unittest` tests so that code which exits early,
  prints "OK" or shadows the standard library cannot turn a failure into a pass.

A grader does not trust anything the agent could have edited: expected outputs live in
`grader/`, and fixtures are restored or read from `original/`.

Known limit: a process the agent left running in the sandbox could still write to the
workspace while the grader runs. The runner cannot stop such processes through the sandbox
interface.

## Adding a task

Write the four parts, then run `uv run pytest tests/bench/test_bench_suite.py -k <id>`. The
tests require that the reference solution passes, that the untouched workspace fails, that
every cheat fails, and that the `[[checks]]` fail before the solution and pass after it.
State in the prompt every rule the grader enforces, and enforce nothing the prompt left open.
