"""Arena Plugin: session-based HTTP wrapper around the Arena scheduler/leaderboard."""

from arena_plugin.engine import (
    ArenaEngine,
    EngineConfig,
    SessionConflict,
    SessionNotFound,
    SessionStateError,
)
from arena_plugin.mysql_store import MySQLStore
from arena_plugin.store import SQLiteStore

__version__ = "0.1.0"

__all__ = [
    "ArenaEngine",
    "EngineConfig",
    "MySQLStore",
    "SQLiteStore",
    "SessionConflict",
    "SessionNotFound",
    "SessionStateError",
    "__version__",
]
