"""MySQL-backed persistence for ArenaEngine sessions.

Drop-in replacement for SQLiteStore — same public interface, backed by MySQL
via PyMySQL. Tables are prefixed with ``ap_`` to avoid collisions with the
existing Java backend tables in the same ``mb_playground`` database.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

import pymysql
from pymysql.cursors import DictCursor

from arena_plugin.store import (
    StoredBatch,
    StoredBattle,
    StoredCheckpoint,
    StoredModel,
    StoredPartialResult,
    StoredSession,
    StoredSnapshot,
)

_UNSET: Any = object()
_MYSQL_NON_FINITE_ABS = 1_000_000_000.0
_TABLE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MYSQL_TABLES: tuple[str, ...] = (
    "ap_sessions",
    "ap_models",
    "ap_batches",
    "ap_battles",
    "ap_leaderboard_snapshots",
    "ap_stability_trace",
    "ap_rating_history",
    "ap_partial_results",
)

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS ap_sessions (
        session_id VARCHAR(255) PRIMARY KEY,
        created_at DOUBLE NOT NULL,
        config_json TEXT NOT NULL,
        current_phase VARCHAR(64) NOT NULL,
        stable_at DOUBLE DEFAULT NULL,
        last_batch_id VARCHAR(255) DEFAULT NULL,
        iteration INT NOT NULL DEFAULT 0
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_models (
        session_id VARCHAR(255) NOT NULL,
        name VARCHAR(255) NOT NULL,
        added_at DOUBLE NOT NULL,
        frozen TINYINT NOT NULL DEFAULT 0,
        is_new TINYINT NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, name)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_batches (
        batch_id VARCHAR(255) PRIMARY KEY,
        session_id VARCHAR(255) NOT NULL,
        created_at DOUBLE NOT NULL,
        submitted_at DOUBLE DEFAULT NULL,
        phase VARCHAR(64) NOT NULL,
        pairs_json LONGTEXT NOT NULL,
        questions_json LONGTEXT DEFAULT NULL,
        INDEX idx_batches_session (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_battles (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(255) NOT NULL,
        batch_id VARCHAR(255) DEFAULT NULL,
        model_a VARCHAR(255) NOT NULL,
        model_b VARCHAR(255) NOT NULL,
        outcome VARCHAR(64) DEFAULT NULL,
        sampling_probability DOUBLE DEFAULT NULL,
        ipw_stab DOUBLE DEFAULT NULL,
        raw_json LONGTEXT,
        created_at DOUBLE NOT NULL,
        INDEX idx_battles_session (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_leaderboard_snapshots (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(255) NOT NULL,
        created_at DOUBLE NOT NULL,
        iteration INT NOT NULL,
        rows_fit_json LONGTEXT NOT NULL,
        rows_pub_json LONGTEXT DEFAULT NULL,
        INDEX idx_snapshots_session (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_stability_trace (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(255) NOT NULL,
        iteration INT NOT NULL,
        total_battles INT NOT NULL,
        listed_models INT NOT NULL,
        max_ci_half_width DOUBLE NOT NULL,
        median_ci_half_width DOUBLE NOT NULL,
        max_rank_spread INT NOT NULL,
        top_rank_spread INT NOT NULL,
        min_exposure INT NOT NULL,
        max_exposure INT NOT NULL,
        is_stable TINYINT NOT NULL,
        created_at DOUBLE NOT NULL,
        INDEX idx_trace_session (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_rating_history (
        session_id VARCHAR(255) NOT NULL,
        model VARCHAR(255) NOT NULL,
        ratings_json LONGTEXT NOT NULL,
        PRIMARY KEY (session_id, model)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ap_partial_results (
        batch_id VARCHAR(255) NOT NULL,
        slot_index INT NOT NULL,
        session_id VARCHAR(255) NOT NULL,
        model_a VARCHAR(255) NOT NULL,
        model_b VARCHAR(255) NOT NULL,
        outcome VARCHAR(64) DEFAULT NULL,
        row_json LONGTEXT NOT NULL,
        battle_id BIGINT DEFAULT NULL,
        created_at DOUBLE NOT NULL,
        updated_at DOUBLE NOT NULL,
        PRIMARY KEY (batch_id, slot_index),
        INDEX idx_partial_results_session (session_id),
        INDEX idx_partial_results_batch (batch_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)


def _mysql_conn_params() -> dict[str, Any]:
    return {
        "host": os.environ.get("ARENA_PLUGIN_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("ARENA_PLUGIN_MYSQL_PORT", "3306")),
        "user": os.environ.get("ARENA_PLUGIN_MYSQL_USER", "root"),
        "password": os.environ.get("ARENA_PLUGIN_MYSQL_PASSWORD", ""),
        "database": os.environ.get("ARENA_PLUGIN_MYSQL_DATABASE", "mb_playground"),
        "charset": "utf8mb4",
        "cursorclass": DictCursor,
        "autocommit": False,
    }


def _mysql_table_prefix() -> str:
    prefix = os.environ.get("ARENA_PLUGIN_MYSQL_TABLE_PREFIX", "ap_")
    if not prefix:
        raise ValueError("ARENA_PLUGIN_MYSQL_TABLE_PREFIX cannot be empty")
    sample_name = f"{prefix}sessions"
    if _TABLE_NAME_RE.fullmatch(sample_name) is None:
        raise ValueError(
            "ARENA_PLUGIN_MYSQL_TABLE_PREFIX must produce valid MySQL identifiers"
        )
    return prefix


def _mysql_float(value: float) -> float:
    """Convert non-finite floats to MySQL-safe sentinel values."""
    numeric = float(value)
    if math.isfinite(numeric):
        return numeric
    if math.isnan(numeric):
        return 0.0
    if numeric > 0:
        return _MYSQL_NON_FINITE_ABS
    return -_MYSQL_NON_FINITE_ABS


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


class _PrefixingCursor:
    def __init__(self, cursor: pymysql.cursors.DictCursor, rewrite_sql: Any) -> None:
        self._cursor = cursor
        self._rewrite_sql = rewrite_sql

    def execute(self, query: str, args: Any = None) -> Any:
        return self._cursor.execute(self._rewrite_sql(query), args)

    def executemany(self, query: str, args: Any = None) -> Any:
        return self._cursor.executemany(self._rewrite_sql(query), args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class MySQLStore:
    """Thread-safe MySQL wrapper — same public API as SQLiteStore."""

    def __init__(self, **overrides: Any) -> None:
        self._params = {**_mysql_conn_params(), **overrides}
        self._table_prefix = _mysql_table_prefix()
        self._table_names = {
            table: f"{self._table_prefix}{table.removeprefix('ap_')}"
            for table in _MYSQL_TABLES
        }
        self._lock = threading.RLock()
        self._conn: pymysql.Connection = pymysql.connect(**self._params)
        self._init_schema()

    def _rewrite_sql(self, sql: str) -> str:
        for source, target in self._table_names.items():
            sql = sql.replace(source, target)
        return sql

    def _cursor(self, cursor: pymysql.cursors.DictCursor) -> _PrefixingCursor:
        return _PrefixingCursor(cursor, self._rewrite_sql)

    def _get_conn(self) -> pymysql.Connection:
        if not self._conn.open:
            self._conn = pymysql.connect(**self._params)
        else:
            self._conn.ping(reconnect=True)
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn.open:
                self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            for stmt in _SCHEMA_STATEMENTS:
                cur.execute(stmt)
            conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[pymysql.cursors.DictCursor]:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            try:
                yield cur
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()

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
        with self.transaction() as cur:
            cur.execute(
                "SELECT 1 FROM ap_sessions WHERE session_id = %s", (session_id,)
            )
            if cur.fetchone() is not None:
                raise KeyError(f"session already exists: {session_id}")
            cur.execute(
                "INSERT INTO ap_sessions(session_id, created_at, config_json, current_phase, iteration)"
                " VALUES (%s, %s, %s, %s, 0)",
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT session_id, created_at, config_json, current_phase, stable_at, last_batch_id, iteration"
                " FROM ap_sessions WHERE session_id = %s",
                (session_id,),
            )
            row = cur.fetchone()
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT session_id, created_at, config_json, current_phase, stable_at, last_batch_id, iteration"
                " FROM ap_sessions ORDER BY created_at DESC"
            )
            rows = cur.fetchall()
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
            sets.append("current_phase = %s")
            params.append(current_phase)
        if stable_at is not _UNSET:
            sets.append("stable_at = %s")
            params.append(stable_at)
        if last_batch_id is not _UNSET:
            sets.append("last_batch_id = %s")
            params.append(last_batch_id)
        if iteration is not None:
            sets.append("iteration = %s")
            params.append(iteration)
        if not sets:
            return
        params.append(session_id)
        with self.transaction() as cur:
            cur.execute(
                f"UPDATE ap_sessions SET {', '.join(sets)} WHERE session_id = %s",
                tuple(params),
            )

    def delete_session(self, session_id: str) -> None:
        with self.transaction() as cur:
            for table in (
                "ap_rating_history",
                "ap_stability_trace",
                "ap_leaderboard_snapshots",
                "ap_partial_results",
                "ap_battles",
                "ap_batches",
                "ap_models",
                "ap_sessions",
            ):
                cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (session_id,))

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
        with self.transaction() as cur:
            for name in names:
                cur.execute(
                    "INSERT IGNORE INTO ap_models(session_id, name, added_at, frozen, is_new)"
                    " VALUES (%s, %s, %s, 0, %s)",
                    (session_id, name, now, 1 if is_new else 0),
                )
                out.append(StoredModel(name=name, added_at=now, frozen=False, is_new=is_new))
        return out

    def list_models(self, session_id: str) -> list[StoredModel]:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT name, added_at, frozen, is_new FROM ap_models"
                " WHERE session_id = %s ORDER BY added_at, name",
                (session_id,),
            )
            rows = cur.fetchall()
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
        with self.transaction() as cur:
            cur.execute(
                "UPDATE ap_models SET frozen = 1 WHERE session_id = %s AND name = %s",
                (session_id, name),
            )
            if cur.rowcount == 0:
                raise KeyError(f"model not in session: {name}")

    def clear_new_flags(self, session_id: str) -> None:
        with self.transaction() as cur:
            cur.execute(
                "UPDATE ap_models SET is_new = 0 WHERE session_id = %s",
                (session_id,),
            )

    # ------------------------------------------------------------------
    # batches
    # ------------------------------------------------------------------

    def insert_batch(self, batch: StoredBatch) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_batches(batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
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
            cur.execute(
                "UPDATE ap_sessions SET last_batch_id = %s WHERE session_id = %s",
                (batch.batch_id, batch.session_id),
            )

    def get_batch(self, batch_id: str) -> StoredBatch | None:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json"
                " FROM ap_batches WHERE batch_id = %s",
                (batch_id,),
            )
            row = cur.fetchone()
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT batch_id, session_id, created_at, submitted_at, phase, pairs_json, questions_json"
                " FROM ap_batches WHERE session_id = %s AND submitted_at IS NULL"
                " ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            )
            row = cur.fetchone()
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
        with self.transaction() as cur:
            cur.execute(
                "UPDATE ap_batches SET submitted_at = %s WHERE batch_id = %s",
                (time.time(), batch_id),
            )

    def count_batches(self, session_id: str) -> int:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT COUNT(*) AS n FROM ap_batches WHERE session_id = %s",
                (session_id,),
            )
            row = cur.fetchone()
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
        with self.transaction() as cur:
            cur.executemany(
                "INSERT INTO ap_battles(session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT id, session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at"
                " FROM ap_battles WHERE session_id = %s ORDER BY id",
                (session_id,),
            )
            rows = cur.fetchall()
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
        now = time.time()
        payload = json.dumps(row, ensure_ascii=False)
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_partial_results(batch_id, slot_index, session_id,"
                " model_a, model_b, outcome, row_json, battle_id, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s, %s)"
                " ON DUPLICATE KEY UPDATE"
                "   model_a = VALUES(model_a),"
                "   model_b = VALUES(model_b),"
                "   outcome = VALUES(outcome),"
                "   row_json = VALUES(row_json),"
                "   updated_at = VALUES(updated_at)",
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT batch_id, slot_index, session_id, model_a, model_b,"
                " outcome, row_json, battle_id, created_at, updated_at"
                " FROM ap_partial_results WHERE batch_id = %s AND slot_index = %s",
                (batch_id, slot_index),
            )
            row = cur.fetchone()
        return _row_to_partial_result(row)

    def list_partial_results(self, batch_id: str) -> list[StoredPartialResult]:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT batch_id, slot_index, session_id, model_a, model_b,"
                " outcome, row_json, battle_id, created_at, updated_at"
                " FROM ap_partial_results WHERE batch_id = %s ORDER BY slot_index",
                (batch_id,),
            )
            rows = cur.fetchall()
        return [pr for r in rows if (pr := _row_to_partial_result(r)) is not None]

    def materialize_partial_result_battle(
        self,
        *,
        session_id: str,
        batch_id: str,
        slot_index: int,
        battle: StoredBattle,
        mark_batch_submitted: bool = False,
    ) -> int:
        now = time.time()
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_battles(session_id, batch_id, model_a, model_b, outcome,"
                " sampling_probability, ipw_stab, raw_json, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
            cur.execute(
                "UPDATE ap_partial_results SET battle_id = %s, updated_at = %s"
                " WHERE batch_id = %s AND slot_index = %s",
                (battle_id, now, batch_id, slot_index),
            )
            if mark_batch_submitted:
                cur.execute(
                    "UPDATE ap_batches SET submitted_at = %s WHERE batch_id = %s",
                    (now, batch_id),
                )
        return battle_id

    # ------------------------------------------------------------------
    # leaderboard snapshots + stability trace + rating history
    # ------------------------------------------------------------------

    def save_snapshot(self, session_id: str, snapshot: StoredSnapshot) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_leaderboard_snapshots(session_id, created_at, iteration, rows_fit_json, rows_pub_json)"
                " VALUES (%s, %s, %s, %s, %s)",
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT created_at, iteration, rows_fit_json, rows_pub_json"
                " FROM ap_leaderboard_snapshots WHERE session_id = %s"
                " ORDER BY id DESC LIMIT 1",
                (session_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return StoredSnapshot(
            iteration=int(row["iteration"]),
            created_at=row["created_at"],
            rows_fit=json.loads(row["rows_fit_json"]),
            rows_pub=json.loads(row["rows_pub_json"]) if row["rows_pub_json"] else None,
        )

    def append_checkpoint(self, session_id: str, cp: StoredCheckpoint) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_stability_trace(session_id, iteration, total_battles, listed_models,"
                " max_ci_half_width, median_ci_half_width, max_rank_spread, top_rank_spread,"
                " min_exposure, max_exposure, is_stable, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    session_id,
                    cp.iteration,
                    cp.total_battles,
                    cp.listed_models,
                    _mysql_float(cp.max_ci_half_width),
                    _mysql_float(cp.median_ci_half_width),
                    cp.max_rank_spread,
                    cp.top_rank_spread,
                    cp.min_exposure,
                    cp.max_exposure,
                    1 if cp.is_stable else 0,
                    _mysql_float(cp.created_at),
                ),
            )

    def list_checkpoints(self, session_id: str) -> list[StoredCheckpoint]:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT iteration, total_battles, listed_models, max_ci_half_width,"
                " median_ci_half_width, max_rank_spread, top_rank_spread, min_exposure,"
                " max_exposure, is_stable, created_at"
                " FROM ap_stability_trace WHERE session_id = %s ORDER BY iteration",
                (session_id,),
            )
            rows = cur.fetchall()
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
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT iteration, total_battles, listed_models, max_ci_half_width,"
                " median_ci_half_width, max_rank_spread, top_rank_spread, min_exposure,"
                " max_exposure, is_stable, created_at"
                " FROM ap_stability_trace WHERE session_id = %s"
                " ORDER BY iteration DESC LIMIT 1",
                (session_id,),
            )
            row = cur.fetchone()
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
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO ap_rating_history(session_id, model, ratings_json)"
                " VALUES (%s, %s, %s)"
                " ON DUPLICATE KEY UPDATE ratings_json = VALUES(ratings_json)",
                (session_id, model, payload),
            )

    def load_rating_history(self, session_id: str) -> dict[str, list[float]]:
        with self._lock:
            conn = self._get_conn()
            cur = self._cursor(conn.cursor())
            cur.execute(
                "SELECT model, ratings_json FROM ap_rating_history WHERE session_id = %s",
                (session_id,),
            )
            rows = cur.fetchall()
        return {r["model"]: list(json.loads(r["ratings_json"])) for r in rows}


__all__ = ["MySQLStore"]
