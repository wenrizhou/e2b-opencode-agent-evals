"""Pydantic v2 schemas for the arena_plugin REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


# --- session creation ------------------------------------------------------


class EngineConfigPayload(_Base):
    batch_size: int | None = Field(default=None, ge=1)
    cold_start_exposure_threshold: int | None = Field(default=None, ge=0)
    tau: float | None = Field(default=None, gt=0)
    dedup_recent_battles: int | None = Field(default=None, ge=0)
    stability_ci_half_width: float | None = Field(default=None, gt=0)
    stability_rank_spread: int | None = Field(default=None, ge=0)
    significance_level: float | None = Field(default=None, gt=0, lt=1)
    rating_history_len: int | None = Field(default=None, ge=1)
    seed: int | None = None
    use_rank_scores: bool | None = None
    use_ipw: bool | None = None
    completion_rate_threshold: float | None = Field(default=None, gt=0, le=1)
    listing_gates: dict[str, float] | None = None


class CreateSessionRequest(_Base):
    session_id: str | None = None
    model_names: list[str] = Field(min_length=2)
    config: EngineConfigPayload | None = None


class ModelInfo(_Base):
    name: str
    added_at: float
    frozen: bool
    is_new: bool


class StabilityCheckpointModel(_Base):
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


class SessionStatus(_Base):
    session_id: str
    created_at: float
    current_phase: str
    stable_at: float | None
    stable: bool
    iteration: int
    config: dict[str, Any]
    models: list[ModelInfo]
    battles_total: int
    batches_total: int
    pending_batch_id: str | None
    stability_checkpoint: StabilityCheckpointModel | None
    leaderboard_iteration: int | None


# --- next_batch ------------------------------------------------------------


class QuestionPayload(_Base):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class NextBatchRequest(_Base):
    batch_size: int | None = Field(default=None, ge=1)
    questions: list[dict[str, Any]] | None = None
    question_tag_level: Literal["auto", "model_tag1", "model_tag2", "model_tag3"] = "auto"


class ScheduledPairOut(_Base):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    model_a: str
    model_b: str
    phase: str
    weight: float
    sampling_probability: float
    components: dict[str, float] = Field(default_factory=dict)
    pair_battles_before: int = 0
    exposure_a_before: int = 0
    exposure_b_before: int = 0
    reason: str = ""


class NextBatchResponse(_Base):
    session_id: str
    batch_id: str
    phase: str
    session_phase: str
    batch_size: int
    cold_start_complete: bool
    pairs: list[dict[str, Any]]


# --- submit_results --------------------------------------------------------


class BattleResultIn(_Base):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    model_a: str
    model_b: str
    outcome: str | None = None
    winner: str | None = None
    result: str | None = None
    pair_id: str | None = None
    question_id: str | None = None
    slot_index: int | None = Field(default=None, ge=0)


class SubmitResultsRequest(_Base):
    results: list[BattleResultIn] = Field(min_length=1)


class PartialResultIn(_Base):
    """Per-slot result row for ``submit_partial_results``.

    Either ``slot_index`` (0-based, into ``batch.pairs``) or a unique
    ``(model_a, model_b)`` pair is required. ``outcome`` may be omitted to
    register a slot as in-progress without counting toward completion.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)
    slot_index: int | None = Field(default=None, ge=0)
    model_a: str | None = None
    model_b: str | None = None
    outcome: str | None = None
    winner: str | None = None
    result: str | None = None
    pair_id: str | None = None
    question_id: str | None = None


class SubmitPartialResultsRequest(_Base):
    results: list[PartialResultIn] = Field(min_length=1)


class SubmitPartialResultsResponse(_Base):
    session_id: str
    batch_id: str
    accepted_slots: list[int] = Field(default_factory=list)
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    completed: int
    total: int
    completion_rate: float
    completion_rate_threshold: float
    required_completed_slots: int
    finalized_now: bool
    batch_finalized: bool
    late_battles_inserted: int = 0
    phase: str
    stable: bool
    stability_checkpoint: StabilityCheckpointModel | None = None
    leaderboard: LeaderboardSnapshotModel | None = None


class LeaderboardSnapshotModel(_Base):
    iteration: int
    created_at: float
    rows_fit: list[dict[str, Any]]
    rows_publication: list[dict[str, Any]] | None = None


class SubmitResultsResponse(_Base):
    session_id: str
    batch_id: str
    accepted: int
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    phase: str
    stable: bool
    stability_checkpoint: StabilityCheckpointModel
    leaderboard: LeaderboardSnapshotModel | None = None


# --- leaderboard / models / freeze ----------------------------------------


class LeaderboardResponse(_Base):
    session_id: str
    phase: str
    stable: bool
    stability_checkpoint: StabilityCheckpointModel | None
    leaderboard: LeaderboardSnapshotModel | None


class StabilityTraceResponse(_Base):
    session_id: str
    checkpoints: list[StabilityCheckpointModel]


class AddModelsRequest(_Base):
    model_names: list[str] = Field(min_length=1)
    allow_unstable: bool = False


class AddModelsResponse(_Base):
    session_id: str
    added: list[str]
    phase: str
    stable: bool


class FreezeModelResponse(_Base):
    session_id: str
    frozen_model: str
    leaderboard: LeaderboardSnapshotModel | None


class DeleteSessionResponse(_Base):
    session_id: str
    deleted: bool


class ErrorResponse(_Base):
    detail: str
    code: str | None = None


__all__ = [
    "AddModelsRequest",
    "AddModelsResponse",
    "BattleResultIn",
    "CreateSessionRequest",
    "DeleteSessionResponse",
    "EngineConfigPayload",
    "ErrorResponse",
    "FreezeModelResponse",
    "LeaderboardResponse",
    "LeaderboardSnapshotModel",
    "ModelInfo",
    "NextBatchRequest",
    "NextBatchResponse",
    "PartialResultIn",
    "ScheduledPairOut",
    "SessionStatus",
    "StabilityCheckpointModel",
    "StabilityTraceResponse",
    "SubmitPartialResultsRequest",
    "SubmitPartialResultsResponse",
    "SubmitResultsRequest",
    "SubmitResultsResponse",
]
