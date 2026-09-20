"""ArenaEngine: a session-scoped wrapper that drives the Arena scheduler/leaderboard.

Each engine instance is bound to one session id and a backing :class:`SQLiteStore`.
The web frontend interacts with the engine through a small set of verbs:

1. :meth:`ArenaEngine.create` — register the initial pool of N models.
2. :meth:`ArenaEngine.next_batch` — produce the next batch of model pairs.
3. :meth:`ArenaEngine.submit_results` — persist battle outcomes, recompute the
   leaderboard, and refresh the stability checkpoint.
4. :meth:`ArenaEngine.add_models` — extend a stable leaderboard with new models.
5. :meth:`ArenaEngine.freeze_model` — soft-delist a model.

The stability gate follows the configured CI / rank-spread thresholds::

    listed == len(active_models)
    AND (
      max(ci_width / 2)         <= stability_ci_half_width   # default 18.0
      OR max(worst_rank-best_rank) < stability_rank_spread   # default 4
    )
"""

from __future__ import annotations

import math
import random
import time
import uuid
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

from arena_plugin.core.data import BattleRecord
from arena_plugin.core.leaderboard import ListingGates, LeaderboardRow
from arena_plugin.core.question_assignment import (
    QuestionRecord,
    QuestionTagLevel,
    assign_questions_to_pairs,
)
from arena_plugin.core.scheduler import (
    Phase,
    ScheduleConfig,
    ScheduledPair,
    schedule_next_batch,
)
from arena_plugin.core.scoring import (
    ArenaRankScoreProvider,
    DefaultScoreProvider,
    LeaderboardResult,
    build_leaderboard_rows,
    ipw_weight_stabilized,
)
from arena_plugin.core.state import ArenaState, ModelStatus
from arena_plugin.store import (
    SQLiteStore,
    StoredBatch,
    StoredBattle,
    StoredCheckpoint,
    StoredPartialResult,
    StoredSession,
    StoredSnapshot,
)


# --- defaults aligned with tools/leaderboard_909.py (lines 68-75) ---------

DEFAULT_BATCH_SIZE = 32
DEFAULT_COLD_START_EXPOSURE_THRESHOLD = 20
DEFAULT_TAU = 60.0
DEFAULT_DEDUP_RECENT_BATTLES = 3
DEFAULT_STABILITY_CI_HALF_WIDTH = 18.0
DEFAULT_STABILITY_RANK_SPREAD = 4
DEFAULT_SIGNIFICANCE_LEVEL = 0.05
DEFAULT_RATING_HISTORY_LEN = 3
DEFAULT_COMPLETION_RATE_THRESHOLD = 0.90

PHASE_COLD_START = "cold_start"
PHASE_CONVERGENCE = "convergence"
PHASE_NEW_MODEL_BOOST = "new_model_boost"
PHASE_STABLE = "stable"


_OUTCOME_ALIASES = {
    "model_a": "A比B好",
    "a": "A比B好",
    "A": "A比B好",
    "A比B好": "A比B好",
    "model_b": "B比A好",
    "b": "B比A好",
    "B": "B比A好",
    "B比A好": "B比A好",
    "tie": "A和B都好",
    "draw": "A和B都好",
    "A和B都好": "A和B都好",
    "both_bad": "A和B都不好",
    "A和B都不好": "A和B都不好",
    "A、B都不好": "A和B都不好",
    "invalid_question": "题目有问题",
    "题目有问题": "题目有问题",
}


# --- exceptions ------------------------------------------------------------


class SessionNotFound(KeyError):
    """Raised when an engine is loaded for an unknown session id."""


class SessionConflict(RuntimeError):
    """Raised on duplicate session creation or a duplicate batch submission."""


class SessionStateError(RuntimeError):
    """Raised when an operation is invalid for the current session state."""


# --- config ----------------------------------------------------------------


@dataclass
class EngineConfig:
    """Tunable parameters for one session.

    Defaults intentionally mirror ``tools/leaderboard_909`` so the production
    settings used to compute the 909/2650 leaderboards are reproduced verbatim.
    """

    batch_size: int = DEFAULT_BATCH_SIZE
    cold_start_exposure_threshold: int = DEFAULT_COLD_START_EXPOSURE_THRESHOLD
    tau: float = DEFAULT_TAU
    dedup_recent_battles: int = DEFAULT_DEDUP_RECENT_BATTLES
    stability_ci_half_width: float = DEFAULT_STABILITY_CI_HALF_WIDTH
    stability_rank_spread: int = DEFAULT_STABILITY_RANK_SPREAD
    significance_level: float = DEFAULT_SIGNIFICANCE_LEVEL
    rating_history_len: int = DEFAULT_RATING_HISTORY_LEN
    seed: int | None = None
    use_rank_scores: bool = True
    use_ipw: bool = True
    completion_rate_threshold: float = DEFAULT_COMPLETION_RATE_THRESHOLD
    listing_gates: dict[str, float] = field(
        default_factory=lambda: {
            "min_votes": 30,
            "max_ci_width": 2 * DEFAULT_STABILITY_CI_HALF_WIDTH,
            "max_rating_delta_last3": 25.0,
        }
    )

    def __post_init__(self) -> None:
        if not (0.0 < float(self.completion_rate_threshold) <= 1.0):
            raise ValueError(
                "completion_rate_threshold must satisfy 0 < threshold <= 1"
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> EngineConfig:
        if not data:
            return cls()
        merged = cls().to_dict()
        for k, v in data.items():
            if k in merged:
                merged[k] = v
        return cls(**merged)

    def required_completed_slots(self, batch_size: int) -> int:
        """Minimum number of completed slots before a pending batch can be auto-finalized."""
        if batch_size <= 0:
            return 0
        return max(1, math.ceil(batch_size * float(self.completion_rate_threshold)))

    def gates(self) -> ListingGates:
        return ListingGates(
            min_votes=int(self.listing_gates.get("min_votes", 30)),
            max_ci_width=float(
                self.listing_gates.get("max_ci_width", 2 * self.stability_ci_half_width)
            ),
            max_rating_delta_last3=float(
                self.listing_gates.get("max_rating_delta_last3", 25.0)
            ),
        )


# --- helpers ---------------------------------------------------------------


def normalize_outcome(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _OUTCOME_ALIASES.get(text, text)


def _stored_battles_to_records(rows: Sequence[StoredBattle]) -> list[BattleRecord]:
    out: list[BattleRecord] = []
    for r in rows:
        record = BattleRecord(
            row_id=r.id,
            unique_id=r.id,
            model_a=r.model_a,
            model_b=r.model_b,
            outcome=r.outcome,
            primary_tag=None,
            secondary_tag=None,
            raw=dict(r.raw) if r.raw else {},
        )
        # Make sure ipw_stab survives round trip into scoring.
        if r.ipw_stab is not None:
            record = record.with_metadata(
                ipw_stab=r.ipw_stab,
                sampling_probability=r.sampling_probability,
            )
        out.append(record)
    return out


def _question_id_from_battle_raw(raw: Mapping[str, Any]) -> str | None:
    for obj in (raw.get("result_row"), raw.get("scheduled_pair"), raw):
        if isinstance(obj, Mapping):
            qid = obj.get("question_id")
            if qid not in (None, ""):
                return str(qid)
    return None


def _pair_question_counts_from_battles(
    rows: Sequence[StoredBattle],
) -> dict[tuple[str, str], Counter[str]]:
    counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for row in rows:
        qid = _question_id_from_battle_raw(row.raw or {})
        if qid is None:
            continue
        pair_key = tuple(sorted((str(row.model_a), str(row.model_b))))
        counts[pair_key][qid] += 1
    return counts


def _question_records_from_payload(
    payload: Sequence[Mapping[str, Any]],
) -> list[QuestionRecord]:
    out: list[QuestionRecord] = []
    for index, row in enumerate(payload, start=1):
        tags_raw = row.get("tags") if isinstance(row, Mapping) else None
        tags: dict[str, str | None] = {}
        for key in ("model_tag1", "model_tag2", "model_tag3"):
            value = None
            if isinstance(tags_raw, Mapping):
                value = tags_raw.get(key)
            if value is None:
                value = row.get(key)
            tags[key] = str(value).strip() if value not in (None, "") else None
        question_id = row.get("question_id") or f"q{index:06d}"
        out.append(
            QuestionRecord(
                question_id=str(question_id),
                source_question_id=row.get("source_question_id") or row.get("序号"),
                question=str(row.get("question") or row.get("题目") or "").strip(),
                reference_answer=row.get("reference_answer") or row.get("参考答案"),
                tags=tags,
                raw=dict(row),
            )
        )
    return out


def _anchor_subset(sorted_pool: list[str]) -> list[str]:
    """Same anchor selection rule as the lifecycle simulation (M2/3/5/6/8/10)."""
    idxs = (1, 2, 4, 5, 7, 9)
    return [sorted_pool[i] for i in idxs if i < len(sorted_pool)]


def _graph_connected(models: set[str], edges: set[tuple[str, str]]) -> bool:
    if len(models) <= 1:
        return True
    adj: dict[str, set[str]] = {m: set() for m in models}
    for a, b in edges:
        if a in models and b in models:
            adj[a].add(b)
            adj[b].add(a)
    start = next(iter(models))
    seen = {start}
    stack = [start]
    while stack:
        u = stack.pop()
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                stack.append(v)
    return seen == models


# --- engine ----------------------------------------------------------------


@dataclass
class _PhaseAssessment:
    phase: Phase
    next_phase_label: str
    cold_start_complete: bool


class ArenaEngine:
    """Session-scoped controller; one instance per active session id."""

    def __init__(self, store: SQLiteStore, session: StoredSession, config: EngineConfig) -> None:
        self.store = store
        self.session_id = session.session_id
        self.config = config
        self._session = session

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        store: SQLiteStore,
        *,
        model_names: Sequence[str],
        session_id: str | None = None,
        config: EngineConfig | None = None,
    ) -> ArenaEngine:
        cleaned = [str(name).strip() for name in model_names if str(name).strip()]
        unique = list(dict.fromkeys(cleaned))
        if len(unique) < 2:
            raise SessionStateError("at least two distinct model_names are required")
        sid = session_id or uuid.uuid4().hex
        cfg = config or EngineConfig()
        try:
            session = store.create_session(
                session_id=sid,
                config=cfg.to_dict(),
                current_phase=PHASE_COLD_START,
            )
        except KeyError as exc:
            raise SessionConflict(str(exc)) from exc
        store.add_models(sid, unique, is_new=False)
        return cls(store, session, cfg)

    @classmethod
    def load(cls, store: SQLiteStore, session_id: str) -> ArenaEngine:
        session = store.get_session(session_id)
        if session is None:
            raise SessionNotFound(session_id)
        cfg = EngineConfig.from_dict(session.config)
        return cls(store, session, cfg)

    # ------------------------------------------------------------------
    # public verbs
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        models = self.store.list_models(self.session_id)
        latest_cp = self.store.latest_checkpoint(self.session_id)
        latest_snap = self.store.latest_snapshot(self.session_id)
        battles = self.store.list_battles(self.session_id)
        pending = self.store.get_pending_batch(self.session_id)
        return {
            "session_id": self.session_id,
            "created_at": self._session.created_at,
            "current_phase": self._session.current_phase,
            "stable_at": self._session.stable_at,
            "stable": self._session.stable_at is not None,
            "iteration": self._session.iteration,
            "config": self.config.to_dict(),
            "models": [
                {
                    "name": m.name,
                    "added_at": m.added_at,
                    "frozen": m.frozen,
                    "is_new": m.is_new,
                }
                for m in models
            ],
            "battles_total": len(battles),
            "batches_total": self.store.count_batches(self.session_id),
            "pending_batch_id": pending.batch_id if pending else None,
            "stability_checkpoint": latest_cp.to_json_dict() if latest_cp else None,
            "leaderboard_iteration": latest_snap.iteration if latest_snap else None,
        }

    def next_batch(
        self,
        *,
        batch_size: int | None = None,
        questions: Sequence[Mapping[str, Any]] | None = None,
        question_tag_level: QuestionTagLevel = "auto",
    ) -> dict[str, Any]:
        pending = self.store.get_pending_batch(self.session_id)
        if pending is not None:
            raise SessionConflict(
                f"previous batch {pending.batch_id} is not submitted yet"
            )

        size = int(batch_size or self.config.batch_size)
        if size <= 0:
            raise SessionStateError("batch_size must be positive")

        models = self.store.list_models(self.session_id)
        active_names = sorted(m.name for m in models if not m.frozen)
        if len(active_names) < 2:
            raise SessionStateError("session needs at least two non-frozen models")

        battles = self.store.list_battles(self.session_id)
        battle_records = _stored_battles_to_records(battles)
        frozen = frozenset(m.name for m in models if m.frozen)

        state = ArenaState.from_battles(battle_records, frozen_models=frozen)
        for name in active_names:
            state.ensure_model(name)
        # Make sure frozen models present in pool but not in history are tagged.
        for name in frozen:
            state.ensure_model(name).status = ModelStatus.frozen

        assessment = self._assess_phase(active_names, battle_records, models)

        rng = random.Random(self.config.seed) if self.config.seed is not None else random.Random()
        provider = (
            ArenaRankScoreProvider(
                battle_records,
                significance_level=self.config.significance_level,
                use_ipw=self.config.use_ipw,
            )
            if self.config.use_rank_scores
            else DefaultScoreProvider()
        )

        sched_cfg = ScheduleConfig(
            phase=assessment.phase,
            cold_start_exposure_threshold=self.config.cold_start_exposure_threshold,
            tau=self.config.tau,
            dedup_recent_battles=self.config.dedup_recent_battles,
        )

        new_models = {m.name for m in models if m.is_new and not m.frozen}
        scheduled = schedule_next_batch(
            state,
            config=sched_cfg,
            score_provider=provider,
            rng=rng,
            batch_size=size,
        )

        if assessment.phase == Phase.new_model_boost and new_models:
            scheduled = self._reorder_for_new_models(
                scheduled,
                state=state,
                provider=provider,
                rng=rng,
                size=size,
                new_models=new_models,
                active_names=active_names,
                sched_cfg=sched_cfg,
            )

        if not scheduled:
            raise SessionStateError("scheduler returned no pairs")

        pair_dicts = [sp.to_json_dict() for sp in scheduled]
        for idx, d in enumerate(pair_dicts):
            d["slot_index"] = idx

        assigned_dicts: list[dict[str, Any]] | None = None
        if questions:
            qrecords = _question_records_from_payload(questions)
            if not qrecords:
                raise SessionStateError("no usable question rows in payload")
            assigned = assign_questions_to_pairs(
                scheduled,
                qrecords,
                rng=rng,
                tag_level=question_tag_level,
                pair_question_counts=_pair_question_counts_from_battles(battles),
            )
            assigned_dicts = [item.to_json_dict() for item in assigned]
            # ``assign_questions_to_pairs`` preserves the order of ``scheduled``,
            # so the slot indices line up with ``pair_dicts``.
            for idx, d in enumerate(assigned_dicts):
                d["slot_index"] = idx

        batch_id = uuid.uuid4().hex
        now = time.time()
        stored_batch = StoredBatch(
            batch_id=batch_id,
            session_id=self.session_id,
            created_at=now,
            submitted_at=None,
            phase=assessment.phase.value,
            pairs=pair_dicts,
            questions=assigned_dicts,
        )
        self.store.insert_batch(stored_batch)

        if self._session.current_phase != assessment.next_phase_label:
            self.store.update_session(
                self.session_id, current_phase=assessment.next_phase_label
            )
            self._session.current_phase = assessment.next_phase_label

        return {
            "session_id": self.session_id,
            "batch_id": batch_id,
            "phase": assessment.phase.value,
            "session_phase": assessment.next_phase_label,
            "batch_size": len(pair_dicts),
            "pairs": assigned_dicts if assigned_dicts is not None else pair_dicts,
            "cold_start_complete": assessment.cold_start_complete,
        }

    def submit_results(
        self,
        *,
        batch_id: str,
        results: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        batch = self.store.get_batch(batch_id)
        if batch is None or batch.session_id != self.session_id:
            raise SessionNotFound(f"batch not in session: {batch_id}")
        if batch.submitted_at is not None:
            raise SessionConflict(f"batch already submitted: {batch_id}")

        pairs_index: dict[tuple[str, str], dict[str, Any]] = {}
        for pair in batch.pairs:
            key = self._pair_key(pair["model_a"], pair["model_b"])
            pairs_index.setdefault(key, []).append(pair)

        ordered_pairs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for key, vals in pairs_index.items():
            ordered_pairs[key] = list(vals)

        prepared: list[StoredBattle] = []
        accepted = 0
        skipped: list[dict[str, Any]] = []

        # First pass — compute mean inverse sampling probability for IPW stabilization
        # over the rows that we'll actually accept. We need a known list, so do
        # a quick prevalidation pass to decide which rows match.
        prevalidated: list[tuple[Mapping[str, Any], dict[str, Any], str]] = []
        consumed_local = {k: 0 for k in ordered_pairs}
        for row in results:
            ma = row.get("model_a")
            mb = row.get("model_b")
            if not ma or not mb:
                skipped.append({"row": dict(row), "reason": "missing model_a/model_b"})
                continue
            key = self._pair_key(str(ma), str(mb))
            if key not in ordered_pairs:
                skipped.append({"row": dict(row), "reason": "pair not part of batch"})
                continue
            outcome = normalize_outcome(row.get("outcome") or row.get("winner") or row.get("result"))
            if outcome is None:
                skipped.append({"row": dict(row), "reason": "missing/invalid outcome"})
                continue
            idx = consumed_local[key]
            if idx >= len(ordered_pairs[key]):
                skipped.append({"row": dict(row), "reason": "more results than scheduled for this pair"})
                continue
            consumed_local[key] += 1
            prevalidated.append((row, ordered_pairs[key][idx], outcome))

        if not prevalidated:
            raise SessionStateError(
                "no result rows matched the scheduled pairs (check model names/outcome)"
            )

        sampling_probs = [
            float(pair.get("sampling_probability") or 0.0) for _row, pair, _oc in prevalidated
        ]
        inv_ps = [1.0 / max(p, 1e-12) for p in sampling_probs]
        mean_inv = sum(inv_ps) / len(inv_ps) if inv_ps else 1.0

        for (row, pair, outcome), inv_p in zip(prevalidated, inv_ps):
            ipw_stab = ipw_weight_stabilized(inv_p, mean_inv)
            raw = {
                "scheduled_pair": pair,
                "result_row": dict(row),
                "ipw_stab": ipw_stab,
            }
            prepared.append(
                StoredBattle(
                    id=0,
                    session_id=self.session_id,
                    batch_id=batch_id,
                    model_a=pair["model_a"],
                    model_b=pair["model_b"],
                    outcome=outcome,
                    sampling_probability=pair.get("sampling_probability"),
                    ipw_stab=ipw_stab,
                    raw=raw,
                    created_at=time.time(),
                )
            )
            accepted += 1

        self.store.insert_battles(self.session_id, batch_id, prepared)
        self.store.mark_batch_submitted(batch_id)

        new_iteration = self._session.iteration + 1
        snapshot, checkpoint = self._recompute_after_results(new_iteration)

        next_phase = self._update_phase_after_submit(checkpoint)
        self.store.update_session(
            self.session_id,
            current_phase=next_phase,
            iteration=new_iteration,
        )
        self._session.current_phase = next_phase
        self._session.iteration = new_iteration

        if checkpoint.is_stable and self._session.stable_at is None:
            now = time.time()
            self.store.update_session(self.session_id, stable_at=now)
            self._session.stable_at = now
            # Once stable, treat newly added models as fully integrated.
            self.store.clear_new_flags(self.session_id)
        elif not checkpoint.is_stable and self._session.stable_at is not None:
            # If a fresh add_models call already cleared stable_at this is a no-op.
            pass

        return {
            "session_id": self.session_id,
            "batch_id": batch_id,
            "accepted": accepted,
            "skipped": skipped,
            "phase": next_phase,
            "stable": self._session.stable_at is not None,
            "stability_checkpoint": checkpoint.to_json_dict(),
            "leaderboard": self._snapshot_payload(snapshot),
        }

    def submit_direct_results(
        self,
        *,
        results: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Persist standalone battle results and refresh the leaderboard.

        This is used by callers that already chose a concrete pair outside the
        scheduler, for example a "specified model vs random model" battle.
        """
        prepared: list[StoredBattle] = []
        skipped: list[dict[str, Any]] = []
        for row in results:
            ma = row.get("model_a")
            mb = row.get("model_b")
            if not ma or not mb:
                skipped.append({"row": dict(row), "reason": "missing model_a/model_b"})
                continue
            outcome = normalize_outcome(row.get("outcome") or row.get("winner") or row.get("result"))
            if outcome is None:
                skipped.append({"row": dict(row), "reason": "missing/invalid outcome"})
                continue
            prepared.append(
                StoredBattle(
                    id=0,
                    session_id=self.session_id,
                    batch_id=None,
                    model_a=str(ma),
                    model_b=str(mb),
                    outcome=outcome,
                    sampling_probability=None,
                    ipw_stab=None,
                    raw={"result_row": dict(row), "direct_result": True},
                    created_at=time.time(),
                )
            )

        if not prepared:
            raise SessionStateError("no direct result rows could be recorded")

        self.store.insert_battles(self.session_id, None, prepared)
        checkpoint, snapshot = self._post_results_recompute()
        return {
            "session_id": self.session_id,
            "batch_id": "",
            "accepted": len(prepared),
            "skipped": skipped,
            "phase": self._session.current_phase,
            "stable": self._session.stable_at is not None,
            "stability_checkpoint": checkpoint.to_json_dict(),
            "leaderboard": self._snapshot_payload(snapshot),
        }

    def submit_partial_results(
        self,
        *,
        batch_id: str,
        results: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Accept per-slot results and refresh rankings for each completed slot.

        Each row is keyed by ``slot_index`` (0-based, into ``batch.pairs``); when
        the caller omits ``slot_index`` we fall back to the first slot whose
        ``(model_a, model_b)`` matches and is not yet linked to a battle. Each
        completed slot is materialized immediately so the public leaderboard can
        update after every vote. The completion threshold still controls when
        the batch is marked submitted, releasing ``next_batch`` for the next
        push. Late submissions for an already-finalized batch are accepted and
        appended as standalone battles so no judged answer is wasted.
        """
        batch = self.store.get_batch(batch_id)
        if batch is None or batch.session_id != self.session_id:
            raise SessionNotFound(f"batch not in session: {batch_id}")

        total_slots = len(batch.pairs)
        if total_slots <= 0:
            raise SessionStateError(f"batch has no scheduled slots: {batch_id}")

        slot_pair_index: dict[int, dict[str, Any]] = {}
        for idx, pair in enumerate(batch.pairs):
            slot_idx = int(pair.get("slot_index", idx))
            slot_pair_index[slot_idx] = pair

        existing = {pr.slot_index: pr for pr in self.store.list_partial_results(batch_id)}

        accepted_slots: list[int] = []
        skipped: list[dict[str, Any]] = []
        consumed_slots: set[int] = set()

        for raw_row in results:
            row = dict(raw_row)
            slot = self._resolve_slot_for_partial(
                row, slot_pair_index, existing, consumed_slots
            )
            if slot is None:
                skipped.append({"row": row, "reason": "no_matching_slot"})
                continue
            pair = slot_pair_index[slot]
            ma = str(row.get("model_a") or pair["model_a"])
            mb = str(row.get("model_b") or pair["model_b"])
            if self._pair_key(ma, mb) != self._pair_key(pair["model_a"], pair["model_b"]):
                skipped.append(
                    {
                        "row": row,
                        "reason": "model_a/model_b do not match scheduled pair",
                    }
                )
                continue
            existing_pr = existing.get(slot)
            if existing_pr is not None and existing_pr.battle_id is not None:
                # Already materialized -> idempotent duplicate, do not mutate.
                skipped.append(
                    {"row": row, "slot_index": slot, "reason": "already_materialized"}
                )
                consumed_slots.add(slot)
                continue
            outcome = normalize_outcome(
                row.get("outcome") or row.get("winner") or row.get("result")
            )
            if (
                existing_pr is not None
                and existing_pr.outcome is not None
                and outcome is None
            ):
                # Don't erase a previously recorded valid outcome with a blank one.
                skipped.append(
                    {
                        "row": row,
                        "slot_index": slot,
                        "reason": "existing_outcome_preserved",
                    }
                )
                consumed_slots.add(slot)
                continue
            row.setdefault("model_a", pair["model_a"])
            row.setdefault("model_b", pair["model_b"])
            row["slot_index"] = slot
            updated = self.store.upsert_partial_result(
                session_id=self.session_id,
                batch_id=batch_id,
                slot_index=slot,
                model_a=pair["model_a"],
                model_b=pair["model_b"],
                outcome=outcome,
                row=row,
            )
            existing[slot] = updated
            consumed_slots.add(slot)
            accepted_slots.append(slot)

        partial_rows = self.store.list_partial_results(batch_id)
        completed = sum(
            1
            for pr in partial_rows
            if pr.outcome is not None and normalize_outcome(pr.outcome) is not None
        )
        completion_rate = completed / total_slots if total_slots else 0.0
        required = self.config.required_completed_slots(total_slots)

        finalized_now = False
        late_battles_inserted = 0
        leaderboard_payload: dict[str, Any] | None = None
        checkpoint: StoredCheckpoint | None = None

        # Refresh batch view after potential upserts.
        batch = self.store.get_batch(batch_id) or batch
        already_submitted = batch.submitted_at is not None

        if not already_submitted and completed >= required:
            checkpoint, snapshot = self._auto_finalize_batch(batch_id, partial_rows)
            finalized_now = True
            leaderboard_payload = self._snapshot_payload(snapshot)
        elif not already_submitted:
            ready_rows = [
                pr
                for pr in partial_rows
                if pr.battle_id is None and pr.outcome is not None
                and normalize_outcome(pr.outcome) is not None
            ]
            if ready_rows:
                checkpoint, snapshot = self._append_incremental_battles(batch_id, ready_rows)
                leaderboard_payload = self._snapshot_payload(snapshot)
        elif already_submitted:
            # Late results for a batch that was already auto-finalized.
            late_rows = [
                pr
                for pr in partial_rows
                if pr.battle_id is None and pr.outcome is not None
                and normalize_outcome(pr.outcome) is not None
            ]
            if late_rows:
                checkpoint, snapshot = self._append_late_battles(batch_id, late_rows)
                late_battles_inserted = len(late_rows)
                leaderboard_payload = self._snapshot_payload(snapshot)

        if checkpoint is None:
            checkpoint = self.store.latest_checkpoint(self.session_id)
        if leaderboard_payload is None:
            snapshot_existing = self.store.latest_snapshot(self.session_id)
            leaderboard_payload = self._snapshot_payload(snapshot_existing)

        # Refresh batch one more time so submitted_at reflects auto-finalize.
        batch = self.store.get_batch(batch_id) or batch

        return {
            "session_id": self.session_id,
            "batch_id": batch_id,
            "accepted_slots": accepted_slots,
            "skipped": skipped,
            "completed": completed,
            "total": total_slots,
            "completion_rate": completion_rate,
            "completion_rate_threshold": float(self.config.completion_rate_threshold),
            "required_completed_slots": required,
            "finalized_now": finalized_now,
            "batch_finalized": batch.submitted_at is not None,
            "late_battles_inserted": late_battles_inserted,
            "phase": self._session.current_phase,
            "stable": self._session.stable_at is not None,
            "stability_checkpoint": (
                checkpoint.to_json_dict() if checkpoint is not None else None
            ),
            "leaderboard": leaderboard_payload,
        }

    def add_models(
        self,
        model_names: Sequence[str],
        *,
        allow_unstable: bool = False,
    ) -> dict[str, Any]:
        was_stable = self._session.stable_at is not None
        if not was_stable and not allow_unstable:
            raise SessionStateError(
                "add_models requires the leaderboard to be stable first"
            )
        cleaned = [str(name).strip() for name in model_names if str(name).strip()]
        unique = list(dict.fromkeys(cleaned))
        if not unique:
            raise SessionStateError("model_names must contain at least one entry")
        existing = {m.name for m in self.store.list_models(self.session_id)}
        new_only = [name for name in unique if name not in existing]
        if not new_only:
            raise SessionStateError("all model_names already in session pool")

        self.store.add_models(self.session_id, new_only, is_new=True)
        next_phase = PHASE_NEW_MODEL_BOOST if was_stable else self._session.current_phase
        self.store.update_session(
            self.session_id,
            current_phase=next_phase,
            stable_at=None,
        )
        self._session.current_phase = next_phase
        self._session.stable_at = None
        return {
            "session_id": self.session_id,
            "added": new_only,
            "phase": next_phase,
            "stable": False,
        }

    def freeze_model(self, name: str) -> dict[str, Any]:
        try:
            self.store.freeze_model(self.session_id, name)
        except KeyError as exc:
            raise SessionNotFound(str(exc)) from exc
        latest = self.store.latest_snapshot(self.session_id)
        return {
            "session_id": self.session_id,
            "frozen_model": name,
            "leaderboard": self._snapshot_payload(latest) if latest else None,
        }

    def leaderboard(
        self,
        *,
        publish_exclude: Sequence[str] | None = None,
        recompute: bool = False,
    ) -> dict[str, Any]:
        if recompute:
            iteration = self._session.iteration  # do not bump on read
            snapshot, checkpoint = self._recompute_after_results(iteration)
        else:
            snapshot = self.store.latest_snapshot(self.session_id)
            checkpoint = self.store.latest_checkpoint(self.session_id)

        return {
            "session_id": self.session_id,
            "phase": self._session.current_phase,
            "stable": self._session.stable_at is not None,
            "stability_checkpoint": checkpoint.to_json_dict() if checkpoint else None,
            "leaderboard": self._snapshot_payload(snapshot) if snapshot else None,
        }

    def stability_trace(self) -> list[dict[str, Any]]:
        return [cp.to_json_dict() for cp in self.store.list_checkpoints(self.session_id)]

    def delete(self) -> None:
        self.store.delete_session(self.session_id)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    @staticmethod
    def _pair_key(a: str, b: str) -> tuple[str, str]:
        return tuple(sorted((str(a), str(b))))

    def _resolve_slot_for_partial(
        self,
        row: Mapping[str, Any],
        slot_pair_index: Mapping[int, Mapping[str, Any]],
        existing: Mapping[int, StoredPartialResult],
        consumed_slots: set[int],
    ) -> int | None:
        """Pick a stable slot index for a partial-result row.

        Honors an explicit ``slot_index`` when valid. Otherwise prefers an
        existing partial-result row for the same pair (caller refreshing an
        outcome) before falling back to the lowest unfilled slot whose models
        match.
        """
        explicit = row.get("slot_index")
        if explicit is not None:
            try:
                idx = int(explicit)
            except (TypeError, ValueError):
                return None
            if idx not in slot_pair_index:
                return None
            return idx
        ma = row.get("model_a")
        mb = row.get("model_b")
        if not ma or not mb:
            return None
        target = self._pair_key(str(ma), str(mb))
        for idx in sorted(existing):
            if idx in consumed_slots:
                continue
            pr = existing[idx]
            if pr.battle_id is not None:
                continue
            if self._pair_key(pr.model_a, pr.model_b) == target:
                return idx
        for idx in sorted(slot_pair_index):
            if idx in consumed_slots or idx in existing:
                continue
            pair = slot_pair_index[idx]
            if self._pair_key(pair["model_a"], pair["model_b"]) == target:
                return idx
        return None

    def _build_battle_from_partial(
        self,
        *,
        batch_id: str,
        slot_index: int,
        partial: StoredPartialResult,
        pair: Mapping[str, Any],
        ipw_inv_p: float,
        ipw_mean_inv: float,
    ) -> StoredBattle:
        outcome = normalize_outcome(partial.outcome)
        if outcome is None:
            raise SessionStateError(
                f"slot {slot_index} of batch {batch_id} has no usable outcome"
            )
        ipw_stab = ipw_weight_stabilized(ipw_inv_p, ipw_mean_inv)
        raw = {
            "scheduled_pair": dict(pair),
            "result_row": dict(partial.row),
            "ipw_stab": ipw_stab,
            "slot_index": slot_index,
        }
        return StoredBattle(
            id=0,
            session_id=self.session_id,
            batch_id=batch_id,
            model_a=pair["model_a"],
            model_b=pair["model_b"],
            outcome=outcome,
            sampling_probability=pair.get("sampling_probability"),
            ipw_stab=ipw_stab,
            raw=raw,
            created_at=time.time(),
        )

    def _auto_finalize_batch(
        self,
        batch_id: str,
        partial_rows: Sequence[StoredPartialResult],
    ) -> tuple[StoredCheckpoint, StoredSnapshot]:
        """Materialize completed slots into battles, mark the batch submitted,
        and recompute the leaderboard / phase / stability checkpoint.
        """
        batch = self.store.get_batch(batch_id)
        if batch is None:
            raise SessionNotFound(f"batch missing during finalize: {batch_id}")
        slot_pair_index: dict[int, Mapping[str, Any]] = {}
        for idx, pair in enumerate(batch.pairs):
            slot_pair_index[int(pair.get("slot_index", idx))] = pair

        completed = [
            pr
            for pr in partial_rows
            if pr.battle_id is None
            and pr.outcome is not None
            and normalize_outcome(pr.outcome) is not None
        ]
        if not completed:
            raise SessionStateError(
                f"batch {batch_id} has no completed slots to finalize"
            )

        sampling_probs = [
            float(slot_pair_index[pr.slot_index].get("sampling_probability") or 0.0)
            for pr in completed
        ]
        inv_ps = [1.0 / max(p, 1e-12) for p in sampling_probs]
        mean_inv = sum(inv_ps) / len(inv_ps) if inv_ps else 1.0

        for i, pr in enumerate(completed):
            pair = slot_pair_index[pr.slot_index]
            battle = self._build_battle_from_partial(
                batch_id=batch_id,
                slot_index=pr.slot_index,
                partial=pr,
                pair=pair,
                ipw_inv_p=inv_ps[i],
                ipw_mean_inv=mean_inv,
            )
            self.store.materialize_partial_result_battle(
                session_id=self.session_id,
                batch_id=batch_id,
                slot_index=pr.slot_index,
                battle=battle,
                mark_batch_submitted=(i == len(completed) - 1),
            )

        return self._post_results_recompute()

    def _append_late_battles(
        self,
        batch_id: str,
        late_rows: Sequence[StoredPartialResult],
    ) -> tuple[StoredCheckpoint, StoredSnapshot]:
        """Insert late-arriving results as new battles and refresh the leaderboard."""
        return self._append_incremental_battles(batch_id, late_rows)

    def _append_incremental_battles(
        self,
        batch_id: str,
        partial_rows: Sequence[StoredPartialResult],
    ) -> tuple[StoredCheckpoint, StoredSnapshot]:
        """Insert completed partial rows as battles and refresh the leaderboard."""
        batch = self.store.get_batch(batch_id)
        if batch is None:
            raise SessionNotFound(f"batch missing during incremental append: {batch_id}")
        slot_pair_index: dict[int, Mapping[str, Any]] = {}
        for idx, pair in enumerate(batch.pairs):
            slot_pair_index[int(pair.get("slot_index", idx))] = pair

        sampling_probs = [
            float(slot_pair_index[pr.slot_index].get("sampling_probability") or 0.0)
            for pr in partial_rows
        ]
        inv_ps = [1.0 / max(p, 1e-12) for p in sampling_probs]
        mean_inv = sum(inv_ps) / len(inv_ps) if inv_ps else 1.0

        for i, pr in enumerate(partial_rows):
            pair = slot_pair_index[pr.slot_index]
            battle = self._build_battle_from_partial(
                batch_id=batch_id,
                slot_index=pr.slot_index,
                partial=pr,
                pair=pair,
                ipw_inv_p=inv_ps[i],
                ipw_mean_inv=mean_inv,
            )
            self.store.materialize_partial_result_battle(
                session_id=self.session_id,
                batch_id=batch_id,
                slot_index=pr.slot_index,
                battle=battle,
                mark_batch_submitted=False,
            )
        return self._post_results_recompute()

    def _post_results_recompute(self) -> tuple[StoredCheckpoint, StoredSnapshot]:
        """Bump iteration and recompute leaderboard / phase / stability state.

        Mirrors the post-insert logic of ``submit_results`` so partial-results
        finalize and late-battle append paths produce the same observable
        side-effects on the session.
        """
        new_iteration = self._session.iteration + 1
        snapshot, checkpoint = self._recompute_after_results(new_iteration)
        next_phase = self._update_phase_after_submit(checkpoint)
        self.store.update_session(
            self.session_id,
            current_phase=next_phase,
            iteration=new_iteration,
        )
        self._session.current_phase = next_phase
        self._session.iteration = new_iteration
        if checkpoint.is_stable and self._session.stable_at is None:
            now = time.time()
            self.store.update_session(self.session_id, stable_at=now)
            self._session.stable_at = now
            self.store.clear_new_flags(self.session_id)
        return checkpoint, snapshot

    def _assess_phase(
        self,
        active_names: list[str],
        battles: list[BattleRecord],
        models: list[Any],
    ) -> _PhaseAssessment:
        """Decide which Phase the scheduler should run in for the next batch."""
        active_set = set(active_names)
        new_models = {m.name for m in models if m.is_new and not m.frozen}

        exposures = Counter()
        edges: set[tuple[str, str]] = set()
        for b in battles:
            if b.model_a in active_set:
                exposures[b.model_a] += 1
            if b.model_b in active_set:
                exposures[b.model_b] += 1
            if b.model_a in active_set and b.model_b in active_set:
                edges.add(self._pair_key(b.model_a, b.model_b))
        for name in active_names:
            exposures.setdefault(name, 0)
        min_exp = min(exposures.values()) if exposures else 0
        cold_done = (
            min_exp >= self.config.cold_start_exposure_threshold
            and _graph_connected(active_set, edges)
        )

        if not cold_done:
            phase = Phase.cold_start
            label = PHASE_COLD_START
        elif new_models:
            phase = Phase.new_model_boost
            label = PHASE_NEW_MODEL_BOOST
        else:
            phase = Phase.convergence
            label = (
                PHASE_STABLE
                if self._session.stable_at is not None
                else PHASE_CONVERGENCE
            )

        return _PhaseAssessment(
            phase=phase,
            next_phase_label=label,
            cold_start_complete=cold_done,
        )

    def _reorder_for_new_models(
        self,
        scheduled: list[ScheduledPair],
        *,
        state: ArenaState,
        provider: Any,
        rng: random.Random,
        size: int,
        new_models: set[str],
        active_names: list[str],
        sched_cfg: ScheduleConfig,
    ) -> list[ScheduledPair]:
        """Front-load new-vs-anchor pairs in a new_model_boost batch.

        We take whatever the weighted scheduler produced and bias it towards
        ``(new_model, anchor)`` and ``(new_model, *)`` pairs by re-sampling
        until either every active anchor has been paired with each new model
        once, or the batch is exhausted.
        """
        if not scheduled:
            return scheduled
        anchors = _anchor_subset([m for m in active_names if m not in new_models])
        anchor_set = set(anchors) | new_models
        priority = [sp for sp in scheduled if (sp.model_a in new_models or sp.model_b in new_models)]
        if not priority:
            return scheduled
        priority_pairs = {self._pair_key(sp.model_a, sp.model_b) for sp in priority}
        rest = [sp for sp in scheduled if self._pair_key(sp.model_a, sp.model_b) not in priority_pairs]
        # Prefer pairs whose other side is an anchor, then any new-model pair, then the rest.
        anchor_first = [
            sp for sp in priority
            if (sp.model_a in anchor_set and sp.model_b in anchor_set)
        ]
        anchor_pair_keys = {self._pair_key(sp.model_a, sp.model_b) for sp in anchor_first}
        other_priority = [
            sp for sp in priority
            if self._pair_key(sp.model_a, sp.model_b) not in anchor_pair_keys
        ]
        merged = anchor_first + other_priority + rest
        return merged[:size]

    def _recompute_after_results(
        self, iteration: int
    ) -> tuple[StoredSnapshot, StoredCheckpoint]:
        models = self.store.list_models(self.session_id)
        active_models = [m for m in models if not m.frozen]
        active_names = sorted(m.name for m in active_models)
        frozen = frozenset(m.name for m in models if m.frozen)
        battles = self.store.list_battles(self.session_id)
        battle_records = _stored_battles_to_records(battles)

        history_map = self.store.load_rating_history(self.session_id)
        rating_histories = {k: tuple(v) for k, v in history_map.items()}

        gates = self.config.gates()

        result: LeaderboardResult = build_leaderboard_rows(
            battle_records,
            significance_level=self.config.significance_level,
            frozen_models=frozen,
            publish_exclude=frozen if frozen else None,
            gates=gates,
            rating_histories=rating_histories,
            use_ipw=self.config.use_ipw,
        )

        rows_fit = [row.to_json_dict() for row in result.rows_fit]
        rows_pub = (
            [row.to_json_dict() for row in result.rows_publication]
            if result.rows_publication is not None
            else None
        )
        snapshot = StoredSnapshot(
            iteration=iteration,
            created_at=time.time(),
            rows_fit=rows_fit,
            rows_pub=rows_pub,
        )
        self.store.save_snapshot(self.session_id, snapshot)

        # Refresh rating history (last N values per model)
        self._refresh_rating_history(result.rows_fit)

        checkpoint = self._build_checkpoint(
            iteration=iteration,
            active_names=active_names,
            battle_records=battle_records,
            rows=result.rows_fit,
        )
        self.store.append_checkpoint(self.session_id, checkpoint)
        return snapshot, checkpoint

    def _refresh_rating_history(self, rows: list[LeaderboardRow]) -> None:
        history_map = self.store.load_rating_history(self.session_id)
        max_len = max(1, self.config.rating_history_len)
        for row in rows:
            cur = list(history_map.get(row.model, []))
            cur.append(float(row.rating))
            cur = cur[-max_len:]
            self.store.upsert_rating_history(self.session_id, row.model, cur)

    def _build_checkpoint(
        self,
        *,
        iteration: int,
        active_names: list[str],
        battle_records: list[BattleRecord],
        rows: list[LeaderboardRow],
    ) -> StoredCheckpoint:
        active_set = set(active_names)
        exposures: Counter[str] = Counter()
        for b in battle_records:
            if b.model_a in active_set:
                exposures[b.model_a] += 1
            if b.model_b in active_set:
                exposures[b.model_b] += 1
        for name in active_names:
            exposures.setdefault(name, 0)

        listed = [r for r in rows if r.model in active_set]
        now = time.time()

        if not listed:
            return StoredCheckpoint(
                iteration=iteration,
                total_battles=len(battle_records),
                listed_models=0,
                max_ci_half_width=float("inf"),
                median_ci_half_width=float("inf"),
                max_rank_spread=len(active_names),
                top_rank_spread=len(active_names),
                min_exposure=min(exposures.values()) if exposures else 0,
                max_exposure=max(exposures.values()) if exposures else 0,
                is_stable=False,
                created_at=now,
            )

        half_widths = sorted(r.ci_width / 2.0 for r in listed)
        spreads = [r.worst_rank - r.best_rank for r in listed]
        mid = len(half_widths) // 2
        median_hw = (
            half_widths[mid]
            if len(half_widths) % 2
            else 0.5 * (half_widths[mid - 1] + half_widths[mid])
        )
        top_model = min(listed, key=lambda r: (r.raw_rank, r.model))
        top_spread = top_model.worst_rank - top_model.best_rank
        is_stable = (
            len(listed) == len(active_names)
            and (
                max(half_widths) <= self.config.stability_ci_half_width
                or max(spreads) < self.config.stability_rank_spread
            )
        )
        return StoredCheckpoint(
            iteration=iteration,
            total_battles=len(battle_records),
            listed_models=len(listed),
            max_ci_half_width=max(half_widths),
            median_ci_half_width=median_hw,
            max_rank_spread=max(spreads),
            top_rank_spread=top_spread,
            min_exposure=min(exposures.values()) if exposures else 0,
            max_exposure=max(exposures.values()) if exposures else 0,
            is_stable=is_stable,
            created_at=now,
        )

    def _update_phase_after_submit(self, checkpoint: StoredCheckpoint) -> str:
        if checkpoint.is_stable:
            return PHASE_STABLE
        if checkpoint.min_exposure < self.config.cold_start_exposure_threshold:
            return PHASE_COLD_START
        models = self.store.list_models(self.session_id)
        if any(m.is_new and not m.frozen for m in models):
            return PHASE_NEW_MODEL_BOOST
        if (
            checkpoint.min_exposure >= self.config.cold_start_exposure_threshold
            and checkpoint.listed_models > 0
        ):
            return PHASE_CONVERGENCE
        return PHASE_COLD_START

    @staticmethod
    def _snapshot_payload(snapshot: StoredSnapshot | None) -> dict[str, Any] | None:
        if snapshot is None:
            return None
        return {
            "iteration": snapshot.iteration,
            "created_at": snapshot.created_at,
            "rows_fit": snapshot.rows_fit,
            "rows_publication": snapshot.rows_pub,
        }


__all__ = [
    "ArenaEngine",
    "EngineConfig",
    "PHASE_COLD_START",
    "PHASE_CONVERGENCE",
    "PHASE_NEW_MODEL_BOOST",
    "PHASE_STABLE",
    "SessionConflict",
    "SessionNotFound",
    "SessionStateError",
    "normalize_outcome",
]
