"""Per-model feature profiles: the switch settings the bench found to help one model.

A profile is a small TOML file, `<profiles dir>/<model>.toml`:

    model = "gemma-3-4b-it"

    [features]
    grounding = "validate"

It names only the `Features` fields that differ from the defaults for a measured reason. The
comment lines above say what it was measured on and why every other switch stayed at its default.
They are for people: loading a profile ignores them.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from singletree.events import Features, Frozen, SessionConfig
from singletree.protocols import SingletreeError


class ProfileError(SingletreeError):
    """A profile file exists but cannot be used."""


class Profile(Frozen):
    model: str  # the model id sent to the server, `EndpointConfig.model`
    features: Features  # only the fields that were set explicitly belong to the profile

    @property
    def switches(self) -> dict[str, bool | str]:
        names = sorted(self.features.model_fields_set)
        return {name: getattr(self.features, name) for name in names}


def profile_path(directory: Path, model: str) -> Path:
    """Where a model's profile lives. Model ids hold slashes and colons; file names do not."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-.")
    if not name:
        raise ValueError(f"model id {model!r} has no characters a file name can keep")
    return directory / f"{name}.toml"


def dump_profile(profile: Profile, notes: Sequence[str] = ()) -> str:
    """The profile as TOML, with each of `notes` as a comment line at the top."""
    lines = [f"# {' '.join(note.split())}" for note in notes]
    lines += [f"model = {json.dumps(profile.model, ensure_ascii=False)}", "", "[features]"]
    for name, value in profile.switches.items():
        lines.append(f"{name} = {json.dumps(value)}")
    return "\n".join(lines) + "\n"


def write_profile(directory: Path, profile: Profile, notes: Sequence[str] = ()) -> Path:
    path = profile_path(directory, profile.model)
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_profile(profile, notes), encoding="utf-8")
    return path


def load_profile(directory: Path, model: str) -> Profile | None:
    """The profile measured for `model`, or None when there is none.

    A file that was written for another model whose id maps to the same file name is not this
    model's profile, so it is ignored. A file that cannot be read as a profile raises.
    This reads a file: from the event loop, call it through `asyncio.to_thread`.
    """
    path = profile_path(directory, model)
    if not path.is_file():
        return None
    try:
        profile = Profile.model_validate(tomllib.loads(path.read_text("utf-8")))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise ProfileError(f"{path} is not a valid profile: {error}") from error
    return profile if profile.model == model else None


def apply_profile(config: SessionConfig, profile: Profile) -> SessionConfig:
    """Fill in the profile's switches where the request left the default.

    A field the request set explicitly wins over the profile, and the profile wins over the
    built-in default. "Set explicitly" is what pydantic recorded when it validated the request,
    so pass the `SessionConfig` exactly as it was validated from the request body: a config
    that was dumped and loaded again counts every field as explicit.
    """
    explicit = config.features.model_fields_set
    updates = {name: value for name, value in profile.switches.items() if name not in explicit}
    if not updates:
        return config
    features = config.features.model_copy(update=updates)
    return config.model_copy(update={"features": features})
