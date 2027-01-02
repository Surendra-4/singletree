"""`singletree bench run` and `bench ablate` from the command line down to the files."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
from pathlib import Path

import pytest
from bench_fakes import fake_runtime, micro_suite

from singletree.bench import ablate, cli, runner
from singletree.bench.profiles import load_profile
from singletree.bench.runner import AttemptRecord
from singletree.bench.tasks import Task, load_suite
from singletree.config import ServerConfig
from singletree.events import Event, SessionConfig
from singletree.runtime import Runtime


def parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="singletree")
    cli.add_bench_commands(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A suite of four tiny tasks and a runtime that solves a task only without the stall
    guard. Returns the arguments every command needs."""
    monkeypatch.setattr(runner, "RETRY_PAUSE_S", 0.0)
    monkeypatch.setattr(ablate, "RESAMPLES", 500)  # nothing here depends on the far tails
    tasks = micro_suite(tmp_path / "suite", 4)
    config = tmp_path / "server.toml"
    config.write_text(
        'database_url = "postgresql://prod/db"\n'
        '[[endpoints]]\nname = "default"\nbase_url = "http://a"\nmodel = "a"\nfallback = "b"\n'
        '[[endpoints]]\nname = "b"\nbase_url = "http://b"\nmodel = "b"\n'
    )

    def solves(task: Task, session: SessionConfig) -> bool:
        return not session.features.stall_guard

    async def build_runtime(server: ServerConfig) -> Runtime:
        assert server.database_url == "memory://"
        # A fallback would have another model finish an attempt of the one that is measured.
        assert [endpoint.fallback for endpoint in server.endpoints] == [None, None]
        runtime, _ = fake_runtime(tmp_path / "runtime", tasks, solves=solves)
        return runtime

    monkeypatch.setattr(cli, "build_runtime", build_runtime)
    return ["--config", str(config), "--suite", str(tmp_path / "suite"), "--repeats", "2"]


def test_bench_run_writes_one_line_per_attempt_and_each_session_log(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    args = parse("bench", "run", *bench, "--out", str(out), "--set", "stall_guard=false")

    assert args.func(args) == 0

    lines = (out / "attempts.jsonl").read_text().splitlines()
    records = [AttemptRecord.model_validate_json(line) for line in lines]
    assert sorted((r.task, r.repeat) for r in records) == [
        (f"t{task}", repeat) for task in range(4) for repeat in range(2)
    ]
    assert {r.config for r in records} == {"stall_guard=false"}
    assert all(json.loads(line)["pass"] is True for line in lines)
    for record in records:
        log = out / "sessions" / "stall_guard=false" / f"{record.task}.{record.repeat}.jsonl"
        events = [Event.model_validate_json(line) for line in log.read_text().splitlines()]
        assert [event.seq for event in events] == list(range(1, len(events) + 1))
        assert events[0].data.type == "session.created"
        assert events[-1].data.type == "run.completed"
    printed = capsys.readouterr().out
    assert "stall_guard=false on test: 4 tasks x 2 repeats, pass rate 100.0%" in printed
    assert "over 8 conclusive attempts of 8, pass@2 100.0%, pass^2 100.0%" in printed
    assert "inconclusive," not in printed
    assert "median speed: 20.0 tokens/s, first token 0.30 s" in printed
    assert f"results: {out / 'attempts.jsonl'}" in printed


def test_bench_run_defaults_to_the_baseline_and_takes_a_label_and_a_task_filter(
    bench: list[str], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    args = parse("bench", "run", *bench, "--out", str(out), "--task", "t1", "--task", "t3")
    assert args.func(args) == 0
    records = [
        AttemptRecord.model_validate_json(line)
        for line in (out / "attempts.jsonl").read_text().splitlines()
    ]
    assert {(r.task, r.config, r.passed) for r in records} == {
        ("t1", "baseline", False),
        ("t3", "baseline", False),
    }

    labelled = parse("bench", "run", *bench, "--out", str(tmp_path / "b"), "--label", "try-2")
    assert labelled.func(labelled) == 0
    assert (tmp_path / "b" / "sessions" / "try-2").is_dir()


def test_bench_run_can_leave_every_workspace_to_a_grader_outside_the_bench(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    flags = ["--set", "stall_guard=false", "--budget", "max_tokens=9", "--leave-workspaces"]
    args = parse("bench", "run", *bench, "--out", str(out), *flags)

    assert args.func(args) == 0

    lines = (out / "attempts.jsonl").read_text().splitlines()
    assert [json.loads(line)["pass"] for line in lines] == [False] * 8
    workspaces = list((tmp_path / "runtime" / "sandboxes").iterdir())
    assert len(workspaces) == 8
    assert all((workspace / "answer.txt").is_file() for workspace in workspaces)
    assert "not graded: the workspaces are left under" in capsys.readouterr().out


def test_bench_refuses_to_mix_results_or_run_on_bad_input(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    first = parse("bench", "run", *bench, "--out", str(out), "--task", "t0")
    assert first.func(first) == 0
    assert first.func(first) == 2
    assert "already holds results" in capsys.readouterr().err

    for extra, message in (
        (["--task", "nope"], "no such task: nope"),
        (["--model", "missing"], "endpoint missing"),
        (["--set", "turbo=true"], "turbo"),
        (["--budget", "max_turns=9"], "max_turns"),
    ):
        args = parse("bench", "run", *bench, "--out", str(tmp_path / "other"), *extra)
        assert args.func(args) == 2
        assert message in capsys.readouterr().err
    assert not (tmp_path / "other" / "attempts.jsonl").exists()


def test_an_environment_override_reaches_the_bench_except_for_its_private_store(
    bench: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = tmp_path / "set-in-the-environment"
    monkeypatch.setenv("SINGLETREE_PROFILES_DIR", str(profiles))
    monkeypatch.setenv("SINGLETREE_DATABASE_URL", "postgresql://elsewhere/db")
    out = str(tmp_path / "out")
    args = parse("bench", "ablate", *bench, "--out", out, "--field", "stall_guard")

    assert args.func(args) == 0  # the fixture's runtime checks that the store is memory://

    profile = load_profile(profiles, "test")
    assert profile is not None
    assert profile.switches == {"stall_guard": False}


def test_bench_run_reports_a_bad_environment_override_like_the_server_does(
    bench: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SINGLETREE_PROT", "9000")
    args = parse("bench", "run", *bench, "--out", str(tmp_path / "out"))

    assert args.func(args) == 2

    assert "singletree bench: SINGLETREE_PROT: there is no option prot" in capsys.readouterr().err
    assert not (tmp_path / "out" / "attempts.jsonl").exists()


def test_sigterm_stops_a_bench_and_leaves_no_sandbox_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks = micro_suite(tmp_path / "suite", 4)
    config = tmp_path / "server.toml"
    config.write_text("")

    def solves(task: Task, session: SessionConfig) -> bool:
        os.kill(os.getpid(), signal.SIGTERM)
        return True

    async def build_runtime(server: ServerConfig) -> Runtime:
        runtime, _ = fake_runtime(tmp_path / "runtime", tasks, solves=solves, work_s=0.01)
        return runtime

    monkeypatch.setattr(cli, "build_runtime", build_runtime)
    suite, out = str(tmp_path / "suite"), str(tmp_path / "out")
    args = parse("bench", "run", "--config", str(config), "--suite", suite, "--out", out)

    assert args.func(args) == 128 + signal.SIGTERM

    assert "stopped by SIGTERM" in capsys.readouterr().err
    assert list((tmp_path / "runtime" / "sandboxes").iterdir()) == []


@pytest.mark.parametrize(
    "argv",
    [
        ["bench"],
        ["bench", "run"],
        ["bench", "run", "--config", "c.toml", "--set", "repair"],
        ["bench", "run", "--config", "c.toml", "--label", "../escape"],
        ["bench", "run", "--config", "c.toml", "--repeats", "0"],
        ["bench", "ablate", "--config", "c.toml", "--concurrency", "0"],
        ["bench", "run", "--config", "c.toml", "--retries", "-1"],
        ["bench", "run", "--config", "c.toml", "--budget", "max_seconds=-1"],
        ["bench", "ablate", "--config", "c.toml", "--min-pairs", "0"],
        ["bench", "ablate", "--config", "c.toml", "--min-pairs", "1.5"],
    ],
)
def test_malformed_command_lines_are_rejected_by_the_parser(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        parse(*argv)
    assert stopped.value.code == 2


def test_bench_ablate_writes_the_report_and_the_profile(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, profiles = tmp_path / "out", tmp_path / "profiles"
    switches = ["--field", "stall_guard", "--field", "repair"]
    args = parse(
        "bench", "ablate", *bench, "--out", str(out), "--profiles", str(profiles), *switches
    )

    assert args.func(args) == 0

    lines = (out / "attempts.jsonl").read_text().splitlines()
    assert len(lines) == 3 * 4 * 2
    report = json.loads((out / "report.json").read_text())
    assert (report["model"], report["tasks"], report["repeats"]) == ("test", 4, 2)
    assert [(s["field"], s["value"], s["pairs"], s["verdict"]) for s in report["switches"]] == [
        ("repair", False, 8, "no clear difference"),
        ("stall_guard", False, 8, "helps"),
    ]
    markdown = (out / "report.md").read_text()
    assert "| `stall_guard=false` | 8 of 8 | 100.0% (" in markdown
    assert "| 20.0 | 0.30 s |" in markdown
    assert "| `stall_guard=false` | 8 of 8 | +100.0 (+100.0 to +100.0) |" in markdown
    assert "Profile: `stall_guard = false`." in markdown
    profile = load_profile(profiles, "test")
    assert profile is not None
    assert profile.switches == {"stall_guard": False}
    printed = capsys.readouterr().out
    assert markdown in printed
    assert f"profile: {profiles / 'test.toml'}" in printed


def test_bench_ablate_runs_exactly_the_named_variants(bench: list[str], tmp_path: Path) -> None:
    out = tmp_path / "out"
    named = ["--variant", "grounding=off", "--variant", "stall_guard=false"]
    args = parse("bench", "ablate", *bench, "--out", str(out), "--profiles", str(out), *named)

    assert args.func(args) == 0

    report = json.loads((out / "report.json").read_text())
    assert [(s["field"], s["value"]) for s in report["switches"]] == [
        ("grounding", "off"),
        ("stall_guard", False),
    ]
    lines = (out / "attempts.jsonl").read_text().splitlines()
    assert {json.loads(line)["config"] for line in lines} == {
        "baseline",
        "grounding=off",
        "stall_guard=false",
    }


def test_bench_ablate_refuses_a_variant_that_changes_nothing(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    args = parse("bench", "ablate", *bench, "--out", str(out), "--variant", "repair=true")

    assert args.func(args) == 2
    assert "repair=true is the baseline" in capsys.readouterr().err
    assert not (out / "attempts.jsonl").exists()


def test_bench_ablate_refuses_to_sweep_the_mcp_servers_with_a_sentence(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    args = parse("bench", "ablate", *bench, "--out", str(out), "--field", "mcp")

    assert args.func(args) == 2
    assert "mcp takes server names and cannot be swept" in capsys.readouterr().err
    assert not (out / "attempts.jsonl").exists()


def test_resume_keeps_the_attempts_already_recorded_and_runs_only_the_rest(
    bench: list[str], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    first = parse("bench", "run", *bench, "--out", str(out), "--task", "t0", "--task", "t1")
    assert first.func(first) == 0
    recorded = (out / "attempts.jsonl").read_text()

    named = ["--variant", "stall_guard=false", "--profiles", str(out), "--resume"]
    rest = parse("bench", "ablate", *bench, "--out", str(out), *named)
    assert rest.func(rest) == 0

    text = (out / "attempts.jsonl").read_text()
    assert text.startswith(recorded)
    attempts = [json.loads(line) for line in text.splitlines()]
    seen = sorted((a["config"], a["task"], a["repeat"]) for a in attempts)
    assert seen == [
        (config, f"t{task}", repeat)
        for config in ("baseline", "stall_guard=false")
        for task in range(4)
        for repeat in range(2)
    ]
    report = json.loads((out / "report.json").read_text())
    assert (report["tasks"], report["repeats"], len(report["switches"])) == (4, 2, 1)


@pytest.fixture
def busy(bench: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Makes the machine of `bench` too busy for a task's next runs, as many as its count says,
    under every configuration that has the repair switch off."""
    spells: dict[str, int] = {}

    def stuck(task: Task, session: SessionConfig) -> bool:
        if session.features.repair or not spells.get(task.id):
            return False
        spells[task.id] -= 1
        return True

    async def build_runtime(server: ServerConfig) -> Runtime:
        tasks = load_suite(tmp_path / "suite")
        runtime, _ = fake_runtime(tmp_path / "runtime", tasks, stuck=stuck)
        return runtime

    monkeypatch.setattr(cli, "build_runtime", build_runtime)
    return spells


def test_bench_run_tries_inconclusive_attempts_again_and_keeps_every_try(
    bench: list[str], busy: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    busy["t1"] = 1
    args = parse("bench", "run", *bench, "--out", str(out), "--set", "repair=false")

    assert args.func(args) == 0

    tries = [json.loads(line) for line in (out / "attempts.jsonl").read_text().splitlines()]
    assert len(tries) == 9
    assert [t["inconclusive"] for t in tries if t["inconclusive"]] == ["no_model_step"]
    spoiled = next(t for t in tries if t["inconclusive"])
    assert (tries[-1]["task"], tries[-1]["repeat"]) == ("t1", spoiled["repeat"])
    assert "over 8 conclusive attempts of 8" in capsys.readouterr().out
    logs = out / "sessions" / "repair=false"
    last, first = (
        logs / f"t1.{spoiled['repeat']}.jsonl",
        logs / f"t1.{spoiled['repeat']}.try1.jsonl",
    )
    assert "model.completed" in last.read_text()
    assert "model.completed" not in first.read_text()
    assert len(list(logs.iterdir())) == 9


def test_bench_run_says_which_attempts_it_could_not_measure_and_resume_makes_them(
    bench: list[str], busy: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    busy["t1"] = busy["t2"] = 2
    command = ["bench", "run", *bench, "--out", str(out), "--set", "repair=false"]
    args = parse(*command, "--retries", "0")
    assert args.func(args) == 0
    printed = capsys.readouterr().out
    assert "over 4 conclusive attempts of 8, pass@2 100.0%, pass^2 100.0%" in printed
    assert "inconclusive, no model step completed (4): t1.0, t2.0, t1.1, t2.1" in printed

    args = parse(*command, "--resume")
    assert args.func(args) == 0
    assert "over 8 conclusive attempts of 8" in capsys.readouterr().out
    assert len((out / "attempts.jsonl").read_text().splitlines()) == 12


def test_bench_run_without_one_conclusive_attempt_gives_no_pass_rate(
    bench: list[str], busy: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    busy.update({f"t{number}": 99 for number in range(4)})
    out = str(tmp_path / "out")
    args = parse("bench", "run", *bench, "--out", out, "--set", "repair=false", "--retries", "0")
    assert args.func(args) == 0
    printed = capsys.readouterr().out
    assert "4 tasks x 2 repeats, no conclusive attempt among 8, so no pass rate." in printed
    assert "median speed: not recorded tokens/s, first token not recorded" in printed


def test_a_spoiled_ablation_gives_no_verdict_and_sets_nothing(
    bench: list[str], busy: dict[str, int], tmp_path: Path
) -> None:
    out, profiles = tmp_path / "out", tmp_path / "profiles"
    busy["t1"] = 99
    named = ["--variant", "repair=false", "--variant", "final_on_stall=false"]
    command = ["bench", "ablate", *bench, "--out", str(out), "--profiles", str(profiles), *named]
    args = parse(*command, "--seed", "7")

    assert args.func(args) == 0

    assert len((out / "attempts.jsonl").read_text().splitlines()) == 3 * 8 + 2 * 2
    report = json.loads((out / "report.json").read_text())
    assert (report["seed"], report["min_pairs"]) == (7, 0.8)
    assert [(s["pairs"], s["verdict"]) for s in report["switches"]] == [
        (6, "not enough conclusive pairs"),
        (8, "no clear difference"),
    ]
    refused = "repair=false: not enough conclusive pairs (6 of 8 pairs), left at the default"
    assert f"- {refused}." in (out / "report.md").read_text()
    profile = load_profile(profiles, "test")
    assert profile is not None
    assert profile.switches == {}
    lines = (profiles / "test.toml").read_text().splitlines()
    written = r"# Written by `singletree bench ablate` on \d{4}-\d\d-\d\d, "
    assert re.fullmatch(written + r"singletree [\d.]+, commit .+\.", lines[0])
    assert lines[1:] == [
        "# Measured on 4 tasks x 2 repeats per configuration, seed 7. Against the defaults:",
        f"# {refused}",
        "# final_on_stall=false: no clear difference (8 of 8 pairs), left at the default",
        'model = "test"',
        "",
        "[features]",
    ]

    enough = parse(*command, "--seed", "7", "--resume", "--retries", "0", "--min-pairs", "0.75")
    assert enough.func(enough) == 0
    report = json.loads((out / "report.json").read_text())
    assert report["switches"][0]["verdict"] == "no clear difference"


def test_an_ablation_that_is_stopped_leaves_a_report_and_no_profile(
    bench: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = 0

    def solves(task: Task, session: SessionConfig) -> bool:
        nonlocal ran
        ran += 1
        if ran == 12:
            os.kill(os.getpid(), signal.SIGTERM)
        return True

    async def build_runtime(server: ServerConfig) -> Runtime:
        tasks = load_suite(tmp_path / "suite")
        runtime, _ = fake_runtime(tmp_path / "runtime", tasks, solves=solves, work_s=0.01)
        return runtime

    monkeypatch.setattr(cli, "build_runtime", build_runtime)
    out, profiles = tmp_path / "out", tmp_path / "profiles"
    named = ["--variant", "repair=false", "--concurrency", "1", "--profiles", str(profiles)]
    args = parse("bench", "ablate", *bench, "--out", str(out), *named)

    assert args.func(args) == 128 + signal.SIGTERM

    report = (out / "report.md").read_text()
    # The stop comes in the 12th attempt, so the fifth block is the last one finished. Its report
    # counts the 10 attempts up to there, or 11 where it had to wait for the report before it
    # while the 11th was made: each counts what was recorded when it was written.
    assert re.search(r"still running when this was written: 1[01] of 16 attempts are", report)
    assert not profiles.exists()


def test_a_report_is_replaced_whole_so_that_a_reader_never_sees_half_of_one(tmp_path: Path) -> None:
    report = tmp_path / "report.md"
    cli._write_whole(report, "the report of one block\n")

    with report.open() as reader:
        cli._write_whole(report, "the report of two\n")
        assert reader.read() == "the report of one block\n"

    assert report.read_text() == "the report of two\n"
    assert list(tmp_path.iterdir()) == [report]


def test_the_commit_is_known_only_where_git_tracks_the_source(tmp_path: Path) -> None:
    source = tmp_path / "package" / "module.py"
    source.parent.mkdir()
    source.write_text("")
    assert cli._commit(source) is None

    def git(*args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        command = ["git", "-C", str(tmp_path), *identity, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    assert cli._commit(source) is None  # some other repository, as around a virtual environment
    git("add", ".")
    git("commit", "-q", "-m", "first")
    assert cli._commit(source) == git("rev-parse", "--short", "HEAD")
    source.write_text("changed")
    assert cli._commit(source) == git("rev-parse", "--short", "HEAD") + "-dirty"


def test_bench_ablate_needs_enough_tasks_for_an_interval(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = parse("bench", "ablate", *bench, "--out", str(tmp_path / "out"), "--task", "t0")
    assert args.func(args) == 2
    assert "at least 3 tasks" in capsys.readouterr().err
