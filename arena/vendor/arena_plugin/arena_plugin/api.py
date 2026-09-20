"""FastAPI application exposing the ArenaEngine over HTTP.

Routes (all JSON):

| Method | Path                                              | Purpose                       |
|--------|---------------------------------------------------|-------------------------------|
| POST   | ``/sessions``                                     | create a new session          |
| GET    | ``/sessions``                                     | list sessions                 |
| GET    | ``/sessions/{sid}``                               | session status                |
| DELETE | ``/sessions/{sid}``                               | delete a session              |
| POST   | ``/sessions/{sid}/next_batch``                    | schedule a new batch          |
| POST   | ``/sessions/{sid}/batches/{bid}/results``         | submit battle results         |
| GET    | ``/sessions/{sid}/leaderboard``                   | latest leaderboard            |
| GET    | ``/sessions/{sid}/stability_trace``               | stability checkpoints history |
| POST   | ``/sessions/{sid}/models``                        | add new models (post-stable)  |
| POST   | ``/sessions/{sid}/models/{name}/freeze``          | soft-delist a model           |
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from arena_plugin.engine import (
    ArenaEngine,
    EngineConfig,
    SessionConflict,
    SessionNotFound,
    SessionStateError,
)
from arena_plugin.schemas import (
    AddModelsRequest,
    AddModelsResponse,
    CreateSessionRequest,
    DeleteSessionResponse,
    FreezeModelResponse,
    LeaderboardResponse,
    NextBatchRequest,
    NextBatchResponse,
    SessionStatus,
    StabilityTraceResponse,
    SubmitPartialResultsRequest,
    SubmitPartialResultsResponse,
    SubmitResultsRequest,
    SubmitResultsResponse,
)
from arena_plugin.store import SQLiteStore

load_dotenv()

_JSON_NON_FINITE_ABS = 1_000_000_000.0

StoreType = SQLiteStore  # union updated at runtime if MySQL is available


# --- store dependency ------------------------------------------------------


_store_singleton: SQLiteStore | None = None


def _create_store() -> SQLiteStore:
    """Pick store backend based on ``ARENA_PLUGIN_DB_TYPE`` env var.

    - ``sqlite`` (default): uses ``ARENA_PLUGIN_DB`` path
    - ``mysql``: reads ``ARENA_PLUGIN_MYSQL_*`` env vars
    """
    db_type = os.environ.get("ARENA_PLUGIN_DB_TYPE", "sqlite").lower()
    if db_type == "mysql":
        from arena_plugin.mysql_store import MySQLStore
        return MySQLStore()  # type: ignore[return-value]
    db_path = os.environ.get("ARENA_PLUGIN_DB", "arena_plugin_data.sqlite")
    return SQLiteStore(Path(db_path))


def get_store() -> SQLiteStore:
    global _store_singleton
    if _store_singleton is None:
        _store_singleton = _create_store()
    return _store_singleton


def reset_store_for_testing(path: str | Path) -> SQLiteStore:
    """Force a fresh SQLiteStore (used by examples/tests)."""
    global _store_singleton
    if _store_singleton is not None:
        _store_singleton.close()
    _store_singleton = SQLiteStore(Path(path))
    return _store_singleton


def _engine(store: SQLiteStore, sid: str) -> ArenaEngine:
    try:
        return ArenaEngine.load(store, sid)
    except SessionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"session not found: {sid}",
        ) from exc


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        if math.isnan(value):
            return 0.0
        if value > 0:
            return _JSON_NON_FINITE_ABS
        return -_JSON_NON_FINITE_ABS
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


# --- app -------------------------------------------------------------------


app = FastAPI(
    title="Arena Plugin",
    description=(
        "Session-based HTTP API for the Arena scheduler/leaderboard pipeline. "
        "Stability gate: listed active models and "
        "(max(CI/2) <= 18 OR max(rank_spread) < 4)."
    ),
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- error mapping ---------------------------------------------------------


@app.exception_handler(SessionNotFound)
async def _handle_not_found(_request: Any, exc: SessionNotFound) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": str(exc), "code": "session_not_found"},
    )


@app.exception_handler(SessionConflict)
async def _handle_conflict(_request: Any, exc: SessionConflict) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": str(exc), "code": "session_conflict"},
    )


@app.exception_handler(SessionStateError)
async def _handle_state(_request: Any, exc: SessionStateError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": str(exc), "code": "session_state_error"},
    )


# --- meta ------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# --- sessions --------------------------------------------------------------


@app.post(
    "/sessions",
    response_model=SessionStatus,
    status_code=status.HTTP_201_CREATED,
)
def create_session(
    payload: CreateSessionRequest,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    cfg = EngineConfig.from_dict(
        payload.config.model_dump(exclude_none=True) if payload.config else None
    )
    engine = ArenaEngine.create(
        store,
        model_names=payload.model_names,
        session_id=payload.session_id,
        config=cfg,
    )
    return engine.status()


@app.get("/sessions", response_model=list[SessionStatus])
def list_sessions(store: SQLiteStore = Depends(get_store)) -> list[dict[str, Any]]:
    return [ArenaEngine.load(store, s.session_id).status() for s in store.list_sessions()]


@app.get("/sessions/{session_id}", response_model=SessionStatus)
def get_session(session_id: str, store: SQLiteStore = Depends(get_store)) -> dict[str, Any]:
    return _engine(store, session_id).status()


@app.delete("/sessions/{session_id}", response_model=DeleteSessionResponse)
def delete_session(
    session_id: str, store: SQLiteStore = Depends(get_store)
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    engine.delete()
    return {"session_id": session_id, "deleted": True}


# --- batches & results -----------------------------------------------------


@app.post(
    "/sessions/{session_id}/next_batch",
    response_model=NextBatchResponse,
)
def next_batch(
    session_id: str,
    payload: NextBatchRequest = Body(default_factory=NextBatchRequest),
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    return engine.next_batch(
        batch_size=payload.batch_size,
        questions=payload.questions,
        question_tag_level=payload.question_tag_level,
    )


@app.post(
    "/sessions/{session_id}/batches/{batch_id}/results",
    response_model=SubmitResultsResponse,
)
def submit_results(
    session_id: str,
    batch_id: str,
    payload: SubmitResultsRequest,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    rows = [item.model_dump() for item in payload.results]
    return _json_safe(engine.submit_results(batch_id=batch_id, results=rows))


@app.post(
    "/sessions/{session_id}/direct_results",
    response_model=SubmitResultsResponse,
)
def submit_direct_results(
    session_id: str,
    payload: SubmitResultsRequest,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    rows = [item.model_dump() for item in payload.results]
    return _json_safe(engine.submit_direct_results(results=rows))


@app.post(
    "/sessions/{session_id}/batches/{batch_id}/partial_results",
    response_model=SubmitPartialResultsResponse,
)
def submit_partial_results(
    session_id: str,
    batch_id: str,
    payload: SubmitPartialResultsRequest,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    """Buffer per-slot judgments and auto-finalize once completion rate is met.

    Unlike ``/results``, this endpoint accepts incremental submissions: the
    plugin remembers each per-slot row keyed by ``slot_index`` and, once the
    completed count reaches ``EngineConfig.completion_rate_threshold`` of
    ``batch_size``, it finalizes the batch on its own so ``next_batch`` becomes
    callable again. Slots that arrive late (after auto-finalize) are still
    accepted and appended as fresh battles, refreshing the leaderboard.
    """
    engine = _engine(store, session_id)
    rows = [item.model_dump() for item in payload.results]
    return engine.submit_partial_results(batch_id=batch_id, results=rows)


# --- leaderboard / stability ----------------------------------------------


@app.get(
    "/sessions/{session_id}/leaderboard",
    response_model=LeaderboardResponse,
)
def get_leaderboard(
    session_id: str,
    recompute: bool = False,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    return _json_safe(engine.leaderboard(recompute=recompute))


@app.get(
    "/sessions/{session_id}/stability_trace",
    response_model=StabilityTraceResponse,
)
def get_stability_trace(
    session_id: str, store: SQLiteStore = Depends(get_store)
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    return _json_safe({
        "session_id": session_id,
        "checkpoints": engine.stability_trace(),
    })


# --- model management ------------------------------------------------------


@app.post(
    "/sessions/{session_id}/models",
    response_model=AddModelsResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_models(
    session_id: str,
    payload: AddModelsRequest,
    store: SQLiteStore = Depends(get_store),
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    return engine.add_models(
        payload.model_names,
        allow_unstable=payload.allow_unstable,
    )


@app.post(
    "/sessions/{session_id}/models/{name}/freeze",
    response_model=FreezeModelResponse,
)
def freeze_model(
    session_id: str, name: str, store: SQLiteStore = Depends(get_store)
) -> dict[str, Any]:
    engine = _engine(store, session_id)
    return engine.freeze_model(name)
