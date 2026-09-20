"""Load and normalize Arena JSONL battle records."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


@dataclass(frozen=True)
class BattleRecord:
    """One row from demo JSONL."""

    row_id: int | None
    unique_id: int | None
    model_a: str
    model_b: str
    outcome: str | None
    primary_tag: str | None
    secondary_tag: str | None
    raw: dict[str, Any]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BattleRecord:
        return cls(
            row_id=d.get("行id"),
            unique_id=d.get("唯一id"),
            model_a=str(d["A name"]).strip(),
            model_b=str(d["B name"]).strip(),
            outcome=_norm_str(d.get("对战结果")),
            primary_tag=_norm_str(d.get("一级标签")),
            secondary_tag=_norm_str(d.get("二级标签")),
            raw=dict(d),
        )

    @classmethod
    def synthetic(
        cls,
        model_a: str,
        model_b: str,
        outcome: str,
        *,
        row_id: int | None = None,
        unique_id: int | None = None,
    ) -> BattleRecord:
        """Synthetic row for simulation when history is exhausted."""
        return cls(
            row_id=row_id,
            unique_id=unique_id,
            model_a=model_a,
            model_b=model_b,
            outcome=outcome,
            primary_tag=None,
            secondary_tag=None,
            raw={"synthetic": True},
        )

    def with_metadata(self, **metadata: Any) -> BattleRecord:
        """Return a copy with scheduler/scoring metadata added to ``raw``."""
        return BattleRecord(
            row_id=self.row_id,
            unique_id=self.unique_id,
            model_a=self.model_a,
            model_b=self.model_b,
            outcome=self.outcome,
            primary_tag=self.primary_tag,
            secondary_tag=self.secondary_tag,
            raw={**self.raw, **metadata},
        )


def _norm_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def load_battles(path: str | Path) -> list[BattleRecord]:
    """Load JSONL; one JSON object per line."""
    p = Path(path)
    out: list[BattleRecord] = []
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            out.append(BattleRecord.from_dict(json.loads(line)))
    return out


def iter_battles(path: str | Path) -> Iterator[BattleRecord]:
    p = Path(path)
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            yield BattleRecord.from_dict(json.loads(line))


def outcome_to_evidence_y(outcome: str | None) -> float | None:
    """
    Map 对战结果 to win evidence y in [0, 1] for side A (per design doc).

    Not used by the scheduler demo; reserved for weighted BT / IPW pipeline.
    """
    if outcome is None:
        return None
    mapping = {
        "A比B好": 1.0,
        "B比A好": 0.0,
        "A和B都好": 0.5,
        "A和B都不好": 0.5,
        "A、B都不好": 0.5,
        "题目有问题": 0.5,
    }
    return mapping.get(outcome)


def outcome_to_arena_winner_code(outcome: str | None) -> str | None:
    """
    Map Chinese 对战结果 to arena-rank PairDataset winner strings.

    Uses the same semantics as ``default_outcome_map`` in arena_rank:
    model_a / model_b / tie / both_bad.
    """
    if outcome is None:
        return None
    mapping = {
        "A比B好": "model_a",
        "B比A好": "model_b",
        "A和B都好": "tie",
        "A和B都不好": "both_bad",
        "A、B都不好": "both_bad",
        "题目有问题": "tie",
    }
    return mapping.get(outcome)


def battle_records_to_pair_dataframe(
    records: list[BattleRecord],
    *,
    include_sample_weight: bool = False,
) -> Any:
    """Build a DataFrame suitable for ``PairDataset.from_pandas``."""
    import pandas as pd

    rows: list[dict[str, Any]] = []
    for b in records:
        w = outcome_to_arena_winner_code(b.outcome)
        if w is None:
            continue
        row = {"model_a": b.model_a, "model_b": b.model_b, "winner": w}
        if include_sample_weight:
            row["sample_weight"] = sample_weight_from_raw(b.raw)
        rows.append(row)
    return pd.DataFrame(rows)


def sample_weight_from_raw(raw: dict[str, Any]) -> float:
    """
    Stable IPW weight for a scheduled battle, defaulting to 1 for legacy rows.

    ``simulation`` writes the stabilized inverse sampling probability as
    ``ipw_stab``. If only a raw sampling probability is available, use its
    inverse; callers can renormalize across a dataset.
    """
    for key in ("ipw_stab", "_ipw_stab"):
        v = raw.get(key)
        if v is not None:
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            return f if f > 0 else 1.0
    p = raw.get("sampling_probability") or raw.get("_sampling_probability")
    if p is not None:
        try:
            f = float(p)
        except (TypeError, ValueError):
            return 1.0
        return 1.0 / max(f, 1e-12)
    return 1.0


def count_n_votes_per_model(records: list[BattleRecord]) -> dict[str, int]:
    """Each battle counts once per participating model (N_vote / exposure)."""
    counts: dict[str, int] = {}
    for b in records:
        if outcome_to_arena_winner_code(b.outcome) is None:
            continue
        for m in (b.model_a, b.model_b):
            counts[m] = counts.get(m, 0) + 1
    return counts


def top_models_by_n_votes(records: list[BattleRecord], k: int) -> list[str]:
    """Return top ``k`` model names by N_vote (descending, then name)."""
    c = count_n_votes_per_model(records)
    ranked = sorted(c.items(), key=lambda x: (-x[1], x[0]))
    return [name for name, _ in ranked[:k]]
