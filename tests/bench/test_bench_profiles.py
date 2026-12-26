"""Profiles survive a round trip to disk and rank below what a request sets explicitly."""

from __future__ import annotations

from pathlib import Path

import pytest

from singletree.bench.profiles import (
    Profile,
    ProfileError,
    apply_profile,
    dump_profile,
    load_profile,
    profile_path,
    write_profile,
)
from singletree.events import Features, SessionConfig

MODEL = "org/tiny-4b:Q4_K_M.gguf"
PROFILE = Profile(model=MODEL, features=Features(grounding="validate", repair=False))


def test_profile_round_trips_through_its_file(tmp_path: Path) -> None:
    path = write_profile(tmp_path / "profiles", PROFILE)
    assert path == tmp_path / "profiles" / "org-tiny-4b-Q4_K_M.gguf.toml"
    assert path.read_text() == (
        'model = "org/tiny-4b:Q4_K_M.gguf"\n\n[features]\ngrounding = "validate"\nrepair = false\n'
    )
    loaded = load_profile(tmp_path / "profiles", MODEL)
    assert loaded == PROFILE
    assert loaded is not None
    assert loaded.switches == {"grounding": "validate", "repair": False}


def test_notes_are_comment_lines_that_loading_ignores(tmp_path: Path) -> None:
    notes = ["Measured on 30 tasks.", 'repair=false: not enough\nmodel = "other"']
    path = write_profile(tmp_path, PROFILE, notes)
    text = path.read_text()
    assert text.startswith(
        '# Measured on 30 tasks.\n# repair=false: not enough model = "other"\nmodel = "org/'
    )
    assert text.endswith(dump_profile(PROFILE))
    assert load_profile(tmp_path, MODEL) == PROFILE


def test_a_profile_names_only_the_fields_it_was_given() -> None:
    assert Profile(model="m", features=Features()).switches == {}
    assert dump_profile(Profile(model="m", features=Features())) == 'model = "m"\n\n[features]\n'
    at_default = Profile(model="m", features=Features(repair=True))
    assert at_default.switches == {"repair": True}


def test_an_empty_profile_round_trips(tmp_path: Path) -> None:
    empty = Profile(model="m", features=Features())
    write_profile(tmp_path, empty)
    loaded = load_profile(tmp_path, "m")
    assert loaded is not None
    assert loaded.switches == {}


def test_profile_paths_stay_inside_the_directory(tmp_path: Path) -> None:
    assert profile_path(tmp_path, "../../etc/passwd") == tmp_path / "etc-passwd.toml"
    assert profile_path(tmp_path, "qwen2.5-coder_7b") == tmp_path / "qwen2.5-coder_7b.toml"
    with pytest.raises(ValueError, match="file name"):
        profile_path(tmp_path, "///")


def test_load_profile_finds_nothing_for_an_unmeasured_model(tmp_path: Path) -> None:
    assert load_profile(tmp_path, MODEL) is None
    write_profile(tmp_path, PROFILE)
    assert load_profile(tmp_path, "org/tiny-4b-Q4_K_M.gguf") is None  # same file name, other model


@pytest.mark.parametrize(
    "text",
    [
        "model = ",
        "[features]\nrepair = false\n",
        'model = "m"\n\n[features]\nturbo = true\n',
        'model = "m"\n\n[features]\ngrounding = "sometimes"\n',
    ],
    ids=["not-toml", "no-model", "unknown-switch", "bad-value"],
)
def test_a_broken_profile_file_is_an_error_not_a_silent_default(tmp_path: Path, text: str) -> None:
    (tmp_path / "m.toml").write_text(text)
    with pytest.raises(ProfileError, match=r"m\.toml"):
        load_profile(tmp_path, "m")


def test_request_beats_profile_and_profile_beats_default() -> None:
    request = SessionConfig.model_validate(
        {"model": "tiny", "seed": 4, "features": {"grounding": "off", "stall_guard": False}}
    )
    applied = apply_profile(request, PROFILE)
    assert applied.features == Features(grounding="off", stall_guard=False, repair=False)
    assert applied.model_copy(update={"features": request.features}) == request


def test_a_request_that_sets_no_features_gets_the_whole_profile() -> None:
    for request in (SessionConfig(), SessionConfig.model_validate({"temperature": 0.7})):
        applied = apply_profile(request, PROFILE)
        assert applied.features == Features(grounding="validate", repair=False)
        assert applied.temperature == request.temperature


def test_a_request_that_asks_for_the_default_value_still_wins() -> None:
    request = SessionConfig.model_validate({"features": {"repair": True}})
    assert apply_profile(request, PROFILE).features == Features(grounding="validate", repair=True)


def test_an_empty_profile_changes_nothing() -> None:
    request = SessionConfig(features=Features(env_brief=False))
    assert apply_profile(request, Profile(model=MODEL, features=Features())) is request
