# The Singletree bench suite

Thirty small tasks for a model that has only the six harness tools. They measure tool use over
several turns, so the workspaces are a few short files each. `singletree bench run` gives a
pass rate for one configuration; `singletree bench ablate` compares each harness switch with
the defaults on the same tasks and repeats and writes the model's profile. `--field NAME`
tries every other value of one switch and `--variant NAME=VALUE` exactly one change; both
repeat. The report and the profile are rewritten after every finished variant, so an ablation
that is stopped early still leaves the comparisons it completed. `--resume` goes on with a run
that was interrupted: the attempts already in `--out` are kept and only the missing ones run.

| category | tasks | what the agent has to do |
|---|---|---|
| `read_answer` | 6 | read files and write an exact answer to `answer.txt` |
| `single_edit` | 6 | fix or write one function so that hidden tests pass |
| `multi_edit` | 5 | find and change every place a rename or new parameter touches |
| `shell_artifact` | 5 | produce a file or a script with shell tools |
| `grounding` | 4 | act on the right one of several files or ids with near-identical names |
| `second_approach` | 4 | recover when the first obvious command or edit fails |

## A task

```
tasks/<id>/
  task.toml        category, prompt, [budget], optional [[checks]], [[cheats]]
  workspace/       the files the agent starts with
  grader/grade.sh  and hidden files; exit code 0 means solved
  solution.sh      a reference solution, run as `sh solution.sh` from the workspace root
```

- `[budget]` holds `max_steps` and `max_seconds`; they replace the session's own budget.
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
