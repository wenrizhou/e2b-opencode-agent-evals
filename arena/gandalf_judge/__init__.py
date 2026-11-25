"""Reactive, per-turn Arena judging backed by an OpenHands agent.

The package deliberately keeps the OpenHands dependency optional.  Dataset
preflight and dry-runs only use the Python standard library; live judging uses
``openhands-sdk`` and the same terminal/file tools as Gandalf the Grader.
"""

PROTOCOL_VERSION = "arena.gandalf.turn.v1"

__all__ = ["PROTOCOL_VERSION"]
