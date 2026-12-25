"""`singletree bench run` and `bench ablate` from the command line down to the files."""

from __future__ import annotations

import argparse
import json
import os
import signal
from pathlib import Path

import pytest
from bench_fakes import fake_runtime, micro_suite

from singletree.bench import cli
from singletree.bench.profiles import load_profile
from singletree.bench.runner import AttemptRecord
from singletree.bench.tasks import Task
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
    tasks = micro_suite(tmp_path / "suite", 4)
    config = tmp_path / "server.toml"
    config.write_text('database_url = "postgresql://prod/db"\n')

    def solves(task: Task, session: SessionConfig) -> bool:
        return not session.features.stall_guard

    async def build_runtime(server: ServerConfig) -> Runtime:
        assert server.database_url == "memory://"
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
    assert "pass@2 100.0%, pass^2 100.0%" in printed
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
    assert [(s["field"], s["value"], s["helps"]) for s in report["switches"]] == [
        ("repair", False, False),
        ("stall_guard", False, True),
    ]
    markdown = (out / "report.md").read_text()
    assert "| `stall_guard=false` | 100.0% | +100.0 (+100.0 to +100.0) |" in markdown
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
    assert report["pending"] == []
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


def test_bench_ablate_needs_enough_tasks_for_an_interval(
    bench: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = parse("bench", "ablate", *bench, "--out", str(tmp_path / "out"), "--task", "t0")
    assert args.func(args) == 2
    assert "at least 3 tasks" in capsys.readouterr().err
