"""Leaderboard rows, rank spread, and listing gates (design doc §2)."""

from __future__ import annotations

from dataclasses import dataclass, field

from arena_plugin.core.state import ModelStatus


@dataclass(frozen=True)
class ListingGates:
    """Formal listing thresholds from Arena式评测设计-0422."""

    min_votes: int = 2500
    max_ci_width: float = 120.0
    max_rating_delta_last3: float = 25.0


@dataclass
class LeaderboardRow:
    """One row on the leaderboard (fit or publication view)."""

    model: str
    rating: float
    rating_lower: float
    rating_upper: float
    ci_width: float
    variance: float
    raw_rank: int
    best_rank: int
    worst_rank: int
    n_vote: int
    status: ModelStatus
    rating_history: tuple[float, ...] = field(default_factory=tuple)

    @property
    def rank_spread(self) -> tuple[int, int]:
        return (self.best_rank, self.worst_rank)

    def to_json_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "r_i": self.rating,
            "r_lower_i": self.rating_lower,
            "r_upper_i": self.rating_upper,
            "CIWidth_i": self.ci_width,
            "variance_i": self.variance,
            "rawRank_i": self.raw_rank,
            "bestRank_i": self.best_rank,
            "worstRank_i": self.worst_rank,
            "rankSpread_i": list(self.rank_spread),
            "N_vote_i": self.n_vote,
            "status_i": self.status.value,
            "rating_history_last3": list(self.rating_history),
        }


def compute_ranks_for_publication(
    models: list[str],
    ratings: dict[str, float],
    lowers: dict[str, float],
    uppers: dict[str, float],
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """
    rawRank, bestRank, worstRank over the given model set (design doc §2.4 / §3.4).

    - rawRank_i = 1 + #{ j != i : r_j > r_i }
    - bestRank_i = 1 + #{ j != i : r_lower_j > r_upper_i }
    - worstRank_i = 1 + #{ j != i : r_upper_j > r_lower_i }
    """
    raw: dict[str, int] = {}
    best: dict[str, int] = {}
    worst: dict[str, int] = {}
    for i in models:
        r_i = ratings[i]
        lo_i = lowers[i]
        up_i = uppers[i]
        raw[i] = 1 + sum(1 for j in models if j != i and ratings[j] > r_i)
        best[i] = 1 + sum(1 for j in models if j != i and lowers[j] > up_i)
        worst[i] = 1 + sum(1 for j in models if j != i and uppers[j] > lo_i)
    return raw, best, worst


def status_from_gates(
    *,
    n_vote: int,
    ci_width: float,
    rating_history: tuple[float, ...],
    frozen: bool,
    gates: ListingGates,
) -> ModelStatus:
    if frozen:
        return ModelStatus.frozen
    # Doc: last 3 recomputes — use last 3 point estimates and max adjacent jump.
    if len(rating_history) < 3:
        return ModelStatus.observing
    r0, r1, r2 = rating_history[-3], rating_history[-2], rating_history[-1]
    max_delta = max(abs(r1 - r0), abs(r2 - r1))
    if (
        n_vote >= gates.min_votes
        and ci_width <= gates.max_ci_width
        and max_delta < gates.max_rating_delta_last3
    ):
        return ModelStatus.listed
    return ModelStatus.observing
