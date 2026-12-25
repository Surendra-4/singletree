"""Replay: the real engine run again over a recorded session, with no model and no sandbox.

A session log holds every model step and every tool result, so the engine can be made to walk
the same path again and each event it produces compared with the recorded one. A recorded
session is then a regression test that costs no tokens: after a change to the harness, the
first event that differs, and which digest of the model request changed, says what the change
does to real sessions.
"""

from __future__ import annotations

from singletree.replay.cli import add_replay_commands
from singletree.replay.log import RecordingError
from singletree.replay.report import Divergence, ReplayReport
from singletree.replay.run import replay

__all__ = ["Divergence", "RecordingError", "ReplayReport", "add_replay_commands", "replay"]
