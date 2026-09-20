"""SQLite-backed persistence for ArenaEngine sessions.

The store is intentionally tiny: schemas mirror the engine's domain objects
(session, model pool, scheduled batch, recorded battle, leaderboard snapshot,
stability checkpoint, rating history). All JSON-shaped fields are stored as
TEXT to keep migrations trivial.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

DEFAULT_DB_PATH = Path(os.environ.get("ARENA_PLUGIN_DB", "arena_plugin_data.sqlite"))

_UNSET: Any = object()


_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        created_at REAL NOT NULL,
        config_json TEXT NOT NULL,
        current_phase TEXT NOT NULL,
        stable_at REAL,
        last_batch_id TEXT,
        iteration INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS models (
        session_id TEXT NOT NULL,
        name TEXT NOT NULL,
        added_at REAL NOT NULL,
        frozen INTEGER NOT NULL DEFAULT 0,
        is_new INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS batches (
        batch_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        submitted_at REAL,
        phase TEXT NOT NULL,
        pairs_json TEXT NOT NULL,
        questions_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS battles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        batch_id TEXT,
        model_a TEXT NOT NULL,
        model_b TEXT NOT NULL,
        outcome TEXT,
        sampling_probability REAL,
        ipw_stab REAL,
        raw_json TEXT,
        created_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS leaderboard_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        iteration INTEGER NOT NULL,
        rows_fit_json TEXT NOT NULL,
        rows_pub_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stability_trace (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        iteration INTEGER NOT NULL,
        total_battles INTEGER NOT NULL,
        listed_models INTEGER NOT NULL,
        max_ci_half_width REAL NOT NULL,
        median_ci_half_width REAL NOT NULL,
        max_rank_spread INTEGER NOT NULL,
        top_rank_spread INTEGER NOT NULL,
        min_exposure INTEGER NOT NULL,
        max_exposure INTEGER NOT NULL,
        is_stable INTEGER NOT NULL,
        created_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rating_history (
        session_id TEXT NOT NULL,
        model TEXT NOT NULL,
        ratings_json TEXT NOT NULL,
        PRIMARY KEY (session_id, model)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS partial_results (
        batch_id TEXT NOT NULL,
        slot_index INTEGER NOT NULL,
        session_id TEXT NOT NULL,
        model_a TEXT NOT NULL,
        model_b TEXT NOT NULL,
        outcome TEXT,
        row_json TEXT NOT NULL,
        battle_id INTEGER,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (batch_id, slot_index)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_battles_session ON battles(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_batches_session ON batches(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_models_session ON models(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_session ON leaderboard_snapshots(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_trace_session ON stability_trace(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_partial_results_session ON partial_results(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_partial_results_batch ON partial_results(batch_id)",
)


@dataclass
class StoredSession:
    session_id: str
    created_at: float
    config: dict[str, Any]
    current_phase: str
    stable_at: float | None
    last_batch_id: str | None
    iteration: int


@dataclass
class StoredModel:
    name: str
    added_at: float
    frozen: bool
    is_new: bool


@dataclass
class StoredBatch:
    batch_id: str
    session_id: str
    created_at: float
    submitted_at: float | None
    phase: str
    pairs: list[dict[str, Any]]
    questions: list[dict[str, Any]] | None


@dataclass
class StoredBattle:
    id: int
    session_id: str
    batch_id: str | None
    model_a: str
    model_b: str
    outcome: str | None
    sampling_probability: float | None
    ipw_stab: float | None
    raw: dict[str, Any]
    created_at: float


@dataclass
class StoredCheckpoint:
    iteration: int
    total_battles: int
    listed_models: int
    max_ci_half_width: float
    median_ci_half_width: float
    max_rank_spread: int
    top_rank_spread: int
    min_exposure: int
    max_exposure: int
    is_stable: bool
    created_at: float

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "iteration": self.iteration,
            "total_battles": self.total_battles,
            "listed_models": self.listed_models,
            "max_ci_half_width": self.max_ci_half_width,
            "median_ci_half_width": self.median_ci_half_width,
            "max_rank_spread": self.max_rank_spread,
            "top_rank_spread": self.top_rank_spread,
            "min_exposure": self.min_exposure,
            "max_exposure": self.max_exposure,
            "is_stable": self.is_stable,
            "created_at": self.created_at,
        }


@dataclass
class StoredSnapshot:
    iteration: int
    created_at: float
    rows_fit: list[dict[str, Any]]
    rows_pub: list[dict[str, Any]] | None = field(default=None)


@dataclass
class StoredPartialResult:
    """One judged-or-pending row inside a still-open or recently-closed batch.

    Acts as a buffer between ``submit_partial_results`` and the final ``battles``
    table: each row tracks the slot's identity, the latest payload submitted by
    the caller, and the ``battle_id`` once the row has been materialized into a
    battle (either at auto-finalize time or as a late result).
    """

    batch_id: str
    slot_index: int
    session_id: str
    model_a: str
    model_b: str
    outcome: str | None
    row: dict[str, Any]
    battle_id: int | None
    created_at: float
    updated_at: float


def _row_to_partial_result(row: Any) -> StoredPartialResult | None:
    if row is None:
        return None
    return StoredPartialResult(
        batch_id=row["batch_id"],
        slot_index=int(row["slot_index"]),
        session_id=row["session_id"],
        model_a=row["model_a"],
        model_b=row["model_b"],
        outcome=row["outcome"],
        row=json.loads(row["row_json"]) if row["row_json"] else {},
        battle_id=int(row["battle_id"]) if row["battle_id"] is not None else None,
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


class SQLiteStore:
    """Thread-safe SQLite wrapper with a single shared connection.

    SQLite's default check_same_thread=True is disabled because FastAPI runs
    request handlers from a thread pool; a process-wide lock guards every
    write. Connections are lightweight enough that we open one per store.
    """

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.RLock()
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            for stmt in _SCHEMA_STATEMENTS:
                self._conn.execute(stmt)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------

    def create_session(
        self,
        session_id: str,
        config: dict[str, Any],
        current_phase: str,
    ) -> StoredSession:
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if existing is not None:
                raise KeyError(f"session already exists: {session_id}")
            conn.execute(
                "INSERT INTO sessions(session_id, created_at, config_json, current_phase, iteration)"
                " VALUES (?, ?, ?, ?, 0)",
                (session_id, now, json.dumps(config, ensure_ascii=False), current_phase),
            )
        return StoredSession(
            session_id=session_id,
            created_at=now,
            config=config,
            current_phase=current_phase,
            stable_at=None,
            last_batch_id=None,
            iteration=0,
        )

    def get_session(self, session_id: str) -> StoredSession | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, created_at, config_json, current_phase, stable_at, last_batch_id, iteration"
                " FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredSession(
            session_id=row["session_id"],
            created_at=row["created_at"],
            config=json.loads(row["config_json"]),
            current_phase=row["current_phase"],
            stable_at=row["stable_at"],
            last_batch_id=row["last_batch_id"],
            iteration=int(row["iteration"]),
        )

    def list_sessions(self) -> list[StoredSession]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, created_at, config_json, current_phase, stable_at, last_batch_id, iteration"
                " FROM sessions ORDER BY created_at DESC"
            ).fetchall()
        return [
            StoredSession(
                session_id=r["session_id"],
                created_at=r["created_at"],
                config=json.loads(r["config_json"]),
                current_phase=r["current_phase"],
                stable_at=r["stable_at"],
                last_batch_id=r["last_batch_id"],
                iteration=int(r["iteration"]),
            )
            for r in rows
        ]

    def update_session(
        self,
        session_id: str,
        *,
        current_phase: str | None = None,
        stable_at: Any = _UNSET,
        last_batch_id: Any = _UNSET,
        iteration: int | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if current_phase is not None:
            sets.append("current_phase = ?")
            params.append(current_phase)
        if stable_at is not _UNSET:
            sets.append("stable_at = ?")
            params.append(stable_at)
        if last_batch_id is not _UNSET:
            sets.append("last_batch_id = ?")
            params.append(last_batch_id)
        if iteration is not None:
            sets.append("iteration = ?")
            params.append(iteration)
        if not sets:
            return
        params.append(session_id)
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE session_id = ?",
                tuple(params),
            )

    def delete_session(self, session_id: str) -> None:
        with self.transaction() as conn:
            for table in (
                "rating_history",
                "stability_trace",
                "leaderboard_snapshots",
                "partial_results",
                "battles",
                "batches",
                "models",
                "sessions",
            ):
                conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))

    # ------------------------------------------------------------------
    # models
    # ------------------------------------------------------------------

    def add_models(
        self,
        session_id: str,
        names: Sequence[str],
        *,
        is_new: bool = False,
    ) -> list[StoredModel]:
        now = time.time()
        out: list[StoredModel] = []
        with self.transaction() as conn:
            for name in names:
                conn.execute(
                    "INSERT OR IGNORE INTO models(session_id, name, added_at, frozen, is_new)"
                    " VALUES (?, ?, ?, 0, ?)",
                    (session_id, name, now, 1 if is_new else 0),
                )
                out.append(StoredModel(name=name, added_at=now, frozen=False, is_new=is_new))
        return out

    def list_models(self, session_id: str) -> list[StoredModel]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, added_at, frozen, is_new FROM models"
                " WHERE session_id = ? ORDER BY added_at, name",
                (session_id,),
            ).fetchall()
        return [
            StoredModel(
                name=r["name"],
                added_at=r["added_at"],
                frozen=bool(r["frozen"]),
                is_new=bool(r["is_new"]),
            )
            for r in rows
        ]

    def freeze_model(self, session_id: str, name: str) -> None:
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE models SET frozen = 1 WHERE session_id = ? AND name = ?",
                (session_id, name),
            )
            if cur.rowcount == 0:
                raise KeyError(f"model not in session: {name}")

    def clear_new_flags(self, session_id: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE models SET is_new = 0 WHERE session_id = ?",
                (session_id,),
            )

    # ------------------------------------------------------------------
    # batches
    # ------------------------------------------------------------------

    def insert_batch(
        self,
        batch: StoredBatch,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO batches(batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    batch.batch_id,
                    batch.session_id,
                    batch.created_at,
                    batch.submitted_at,
                    batch.phase,
                    json.dumps(batch.pairs, ensure_ascii=False),
                    json.dumps(batch.questions, ensure_ascii=False)
                    if batch.questions is not None
                    else None,
                ),
            )
            conn.execute(
                "UPDATE sessions SET last_batch_id = ? WHERE session_id = ?",
                (batch.batch_id, batch.session_id),
            )

    def get_batch(self, batch_id: str) -> StoredBatch | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json"
                " FROM batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredBatch(
            batch_id=row["batch_id"],
            session_id=row["session_id"],
            created_at=row["created_at"],
            submitted_at=row["submitted_at"],
            phase=row["phase"],
            pairs=json.loads(row["pairs_json"]),
            questions=json.loads(row["questions_json"]) if row["questions_json"] else None,
        )

    def get_pending_batch(self, session_id: str) -> StoredBatch | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json"
                " FROM batches WHERE session_id = ? AND submitted_at IS NULL"
                " ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredBatch(
            batch_id=row["batch_id"],
            session_id=row["session_id"],
            created_at=row["created_at"],
            submitted_at=row["submitted_at"],
            phase=row["phase"],
            pairs=json.loads(row["pairs_json"]),
            questions=json.loads(row["questions_json"]) if row["questions_json"] else None,
        )

    def mark_batch_submitted(self, batch_id: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE batches SET submitted_at = ? WHERE batch_id = ?",
                (time.time(), batch_id),
            )

    def count_batches(self, session_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM batches WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------------
    # battles
    # ------------------------------------------------------------------

    def insert_battles(
        self,
        session_id: str,
        batch_id: str | None,
        battles: Sequence[StoredBattle],
    ) -> None:
        if not battles:
            return
        now = time.time()
        with self.transaction() as conn:
            conn.executemany(
                "INSERT INTO battles(session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        session_id,
                        batch_id,
                        b.model_a,
                        b.model_b,
                        b.outcome,
                        b.sampling_probability,
                        b.ipw_stab,
                        json.dumps(b.raw, ensure_ascii=False),
                        b.created_at or now,
                    )
                    for b in battles
                ],
            )

    def list_battles(self, session_id: str) -> list[StoredBattle]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at"
                " FROM battles WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
        return [
            StoredBattle(
                id=int(r["id"]),
                session_id=r["session_id"],
                batch_id=r["batch_id"],
                model_a=r["model_a"],
                model_b=r["model_b"],
                outcome=r["outcome"],
                sampling_probability=r["sampling_probability"],
                ipw_stab=r["ipw_stab"],
                raw=json.loads(r["raw_json"]) if r["raw_json"] else {},
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # partial results (per-slot completion buffer)
    # ------------------------------------------------------------------

    def upsert_partial_result(
        self,
        *,
        session_id: str,
        batch_id: str,
        slot_index: int,
        model_a: str,
        model_b: str,
        outcome: str | None,
        row: dict[str, Any],
    ) -> StoredPartialResult:
        """Idempotent upsert keyed by ``(batch_id, slot_index)``.

        Once a slot has been materialized into a battle (``battle_id`` is set),
        subsequent upserts only refresh the cached payload metadata; the
        ``battle_id`` link and the original ``created_at`` are preserved so we
        never double-count a slot.
        """
        now = time.time()
        payload = json.dumps(row, ensure_ascii=False)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO partial_results(batch_id, slot_index, session_id,"
                " model_a, model_b, outcome, row_json, battle_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)"
                " ON CONFLICT(batch_id, slot_index) DO UPDATE SET"
                "   model_a = excluded.model_a,"
                "   model_b = excluded.model_b,"
                "   outcome = excluded.outcome,"
                "   row_json = excluded.row_json,"
                "   updated_at = excluded.updated_at",
                (
                    batch_id,
                    slot_index,
                    session_id,
                    model_a,
                    model_b,
                    outcome,
                    payload,
                    now,
                    now,
                ),
            )
        result = self.get_partial_result(batch_id, slot_index)
        assert result is not None
        return result

    def get_partial_result(
        self, batch_id: str, slot_index: int
    ) -> StoredPartialResult | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id, slot_index, session_id, model_a, model_b,"
                " outcome, row_json, battle_id, created_at, updated_at"
                " FROM partial_results WHERE batch_id = ? AND slot_index = ?",
                (batch_id, slot_index),
            ).fetchone()
        return _row_to_partial_result(row)

    def list_partial_results(self, batch_id: str) -> list[StoredPartialResult]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT batch_id, slot_index, session_id, model_a, model_b,"
                " outcome, row_json, battle_id, created_at, updated_at"
                " FROM partial_results WHERE batch_id = ? ORDER BY slot_index",
                (batch_id,),
            ).fetchall()
        return [_row_to_partial_result(r) for r in rows if r is not None]

    def materialize_partial_result_battle(
        self,
        *,
        session_id: str,
        batch_id: str,
        slot_index: int,
        battle: StoredBattle,
        mark_batch_submitted: bool = False,
    ) -> int:
        """Insert one battle, link it to the partial_result row, return battle_id.

        Used both during auto-finalize (looped over each completed slot) and for
        late results that arrive after a batch has been auto-finalized. Set
        ``mark_batch_submitted`` only on the call that closes the batch.
        """
        now = time.time()
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO battles(session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    batch_id,
                    battle.model_a,
                    battle.model_b,
                    battle.outcome,
                    battle.sampling_probability,
                    battle.ipw_stab,
                    json.dumps(battle.raw, ensure_ascii=False),
                    battle.created_at or now,
                ),
            )
            battle_id = int(cur.lastrowid)
            conn.execute(
                "UPDATE partial_results SET battle_id = ?, updated_at = ?"
                " WHERE batch_id = ? AND slot_index = ?",
                (battle_id, now, batch_id, slot_index),
            )
            if mark_batch_submitted:
                conn.execute(
                    "UPDATE batches SET submitted_at = ? WHERE batch_id = ?",
                    (now, batch_id),
                )
        return battle_id

    # ------------------------------------------------------------------
    # leaderboard snapshots + stability trace + rating history
    # ------------------------------------------------------------------

    def save_snapshot(
        self,
        session_id: str,
        snapshot: StoredSnapshot,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO leaderboard_snapshots(session_id, created_at, iteration, rows_fit_json, rows_pub_json)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    session_id,
                    snapshot.created_at,
                    snapshot.iteration,
                    json.dumps(snapshot.rows_fit, ensure_ascii=False),
                    json.dumps(snapshot.rows_pub, ensure_ascii=False)
                    if snapshot.rows_pub is not None
                    else None,
                ),
            )

    def latest_snapshot(self, session_id: str) -> StoredSnapshot | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at, iteration, rows_fit_json, rows_pub_json"
                " FROM leaderboard_snapshots WHERE session_id = ?"
                " ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredSnapshot(
            iteration=int(row["iteration"]),
            created_at=row["created_at"],
            rows_fit=json.loads(row["rows_fit_json"]),
            rows_pub=json.loads(row["rows_pub_json"]) if row["rows_pub_json"] else None,
        )

    def append_checkpoint(
        self,
        session_id: str,
        cp: StoredCheckpoint,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO stability_trace(session_id, iteration, total_battles, listed_models,"
                " max_ci_half_width, median_ci_half_width, max_rank_spread, top_rank_spread,"
                " min_exposure, max_exposure, is_stable, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    cp.iteration,
                    cp.total_battles,
                    cp.listed_models,
                    cp.max_ci_half_width,
                    cp.median_ci_half_width,
                    cp.max_rank_spread,
                    cp.top_rank_spread,
                    cp.min_exposure,
                    cp.max_exposure,
                    1 if cp.is_stable else 0,
                    cp.created_at,
                ),
            )

    def list_checkpoints(self, session_id: str) -> list[StoredCheckpoint]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT iteration, total_battles, listed_models, max_ci_half_width,"
                " median_ci_half_width, max_rank_spread, top_rank_spread, min_exposure,"
                " max_exposure, is_stable, created_at"
                " FROM stability_trace WHERE session_id = ? ORDER BY iteration",
                (session_id,),
            ).fetchall()
        return [
            StoredCheckpoint(
                iteration=int(r["iteration"]),
                total_battles=int(r["total_battles"]),
                listed_models=int(r["listed_models"]),
                max_ci_half_width=float(r["max_ci_half_width"]),
                median_ci_half_width=float(r["median_ci_half_width"]),
                max_rank_spread=int(r["max_rank_spread"]),
                top_rank_spread=int(r["top_rank_spread"]),
                min_exposure=int(r["min_exposure"]),
                max_exposure=int(r["max_exposure"]),
                is_stable=bool(r["is_stable"]),
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def latest_checkpoint(self, session_id: str) -> StoredCheckpoint | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT iteration, total_battles, listed_models, max_ci_half_width,"
                " median_ci_half_width, max_rank_spread, top_rank_spread, min_exposure,"
                " max_exposure, is_stable, created_at"
                " FROM stability_trace WHERE session_id = ?"
                " ORDER BY iteration DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredCheckpoint(
            iteration=int(row["iteration"]),
            total_battles=int(row["total_battles"]),
            listed_models=int(row["listed_models"]),
            max_ci_half_width=float(row["max_ci_half_width"]),
            median_ci_half_width=float(row["median_ci_half_width"]),
            max_rank_spread=int(row["max_rank_spread"]),
            top_rank_spread=int(row["top_rank_spread"]),
            min_exposure=int(row["min_exposure"]),
            max_exposure=int(row["max_exposure"]),
            is_stable=bool(row["is_stable"]),
            created_at=float(row["created_at"]),
        )

    def upsert_rating_history(
        self,
        session_id: str,
        model: str,
        ratings: Sequence[float],
    ) -> None:
        payload = json.dumps(list(ratings))
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO rating_history(session_id, model, ratings_json)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(session_id, model) DO UPDATE SET ratings_json = excluded.ratings_json",
                (session_id, model, payload),
            )

    def load_rating_history(self, session_id: str) -> dict[str, list[float]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT model, ratings_json FROM rating_history WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {r["model"]: list(json.loads(r["ratings_json"])) for r in rows}


__all__ = [
    "DEFAULT_DB_PATH",
    "SQLiteStore",
    "StoredBatch",
    "StoredBattle",
    "StoredCheckpoint",
    "StoredModel",
    "StoredPartialResult",
    "StoredSession",
    "StoredSnapshot",
]
