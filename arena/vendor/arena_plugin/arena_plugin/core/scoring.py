"""
Bradley–Terry via ``arena-rank``, IPW helpers, and leaderboard construction.

``arena-rank`` / JAX are imported lazily so scheduler-only workflows can run
without them; install deps (Python >= 3.11) for full BT + CI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import numpy as np

from arena_plugin.core.data import (
    BattleRecord,
    battle_records_to_pair_dataframe,
    count_n_votes_per_model,
)
from arena_plugin.core.leaderboard import (
    LeaderboardRow,
    ListingGates,
    compute_ranks_for_publication,
    status_from_gates,
)


def ipw_weight_stabilized(inv_p: float, mean_inv_p: float) -> float:
    """w_t_stab = (1/p_t) / mean(1/p); for offline BT reweighting."""
    if mean_inv_p <= 0:
        return 1.0
    return inv_p / mean_inv_p


@dataclass(frozen=True)
class ScoringSnapshot:
    """Immutable view for one scheduling tick."""

    ratings: dict[str, float]
    ci_widths: dict[str, float]

    def max_ci_width(self) -> float:
        if not self.ci_widths:
            return 1.0
        return max(self.ci_widths.values())


@runtime_checkable
class ScoreProvider(Protocol):
    """Pluggable BT / Elo mapping."""

    def snapshot(self, model_names: list[str]) -> ScoringSnapshot:
        ...


@dataclass
class DefaultScoreProvider:
    """Flat ratings until enough data exists for BT."""

    default_rating: float = 1000.0
    default_ci_width: float = 120.0

    def snapshot(self, model_names: list[str]) -> ScoringSnapshot:
        ratings = {m: self.default_rating for m in model_names}
        ci_widths = {m: self.default_ci_width for m in model_names}
        return ScoringSnapshot(ratings=ratings, ci_widths=ci_widths)


@dataclass
class LeaderboardResult:
    """BT fit on ``V_fit``; optional publication ranks excluding soft-delisted."""

    rows_fit: list[LeaderboardRow]
    rows_publication: list[LeaderboardRow] | None = None
    competitors: tuple[str, ...] = ()
    raw_results: dict[str, Any] = field(default_factory=dict)


def _competitor_names_from_results(results: dict[str, Any]) -> list[str]:
    ca = results["competitors"]
    arr = np.asarray(ca)
    return [str(x) for x in arr.reshape(-1).tolist()]


def _pair_dataset_from_battles(
    battles: list[BattleRecord],
    *,
    use_ipw: bool = True,
) -> Any | None:
    try:
        import jax.numpy as jnp
        from arena_rank.utils.data_utils import (
            PairDataset,
            default_outcome_map,
            get_matchups_and_competitors,
            get_outcomes,
        )
    except ImportError:
        return None
    df = battle_records_to_pair_dataframe(
        battles, include_sample_weight=use_ipw
    )
    if len(df) == 0:
        return None
    if not use_ipw or "sample_weight" not in df.columns:
        return PairDataset.from_pandas(
            df,
            competitor_cols=["model_a", "model_b"],
            outcome_col="winner",
            outcome_map=default_outcome_map,
            reweighted=False,
        )

    raw_weights = np.asarray(df["sample_weight"].to_numpy(dtype=float), dtype=np.float64)
    if raw_weights.size == 0:
        return None
    mean_weight = float(np.mean(raw_weights[raw_weights > 0])) if np.any(raw_weights > 0) else 1.0
    if mean_weight <= 0:
        mean_weight = 1.0
    norm_weights = np.maximum(raw_weights / mean_weight, 1e-12)

    matchups, competitors = get_matchups_and_competitors(df, ["model_a", "model_b"])
    outcomes = get_outcomes(df, "winner", default_outcome_map)
    buckets: dict[tuple[int, int, float], list[float]] = {}
    for (a, b), y, w in zip(np.asarray(matchups), np.asarray(outcomes), norm_weights):
        key = (int(a), int(b), float(y))
        if key not in buckets:
            buckets[key] = [0.0, 0.0]
        buckets[key][0] += 1.0
        buckets[key][1] += float(w)

    pairs: list[tuple[int, int]] = []
    ys: list[float] = []
    counts: list[float] = []
    opt_weights: list[float] = []
    for (a, b, y), (count, weight_sum) in sorted(buckets.items()):
        pairs.append((a, b))
        ys.append(y)
        counts.append(count)
        opt_weights.append(weight_sum)
    counts_arr = np.asarray(counts, dtype=np.float64)
    opt_arr = np.asarray(opt_weights, dtype=np.float64)
    weights_arr = np.divide(
        opt_arr,
        np.maximum(counts_arr, 1.0),
        out=np.ones_like(opt_arr),
        where=counts_arr > 0,
    )
    return PairDataset(
        competitors=competitors,
        pairs=jnp.asarray(pairs, dtype=jnp.int32),
        outcomes=jnp.asarray(ys, dtype=jnp.float64),
        counts=jnp.asarray(counts_arr, dtype=jnp.float64),
        weights=jnp.asarray(weights_arr, dtype=jnp.float64),
        opt_weights=jnp.asarray(opt_arr, dtype=jnp.float64),
    )


def fit_bradley_terry(
    battles: list[BattleRecord],
    *,
    significance_level: float = 0.05,
    use_ipw: bool = True,
) -> tuple[dict[str, Any], Any] | None:
    """Fit BT once; returns arena_rank results dict and dataset, or None."""
    try:
        import jax
        from arena_rank.models.bradley_terry import BradleyTerry
    except ImportError:
        return None

    dataset = _pair_dataset_from_battles(battles, use_ipw=use_ipw)
    if dataset is None or len(dataset.competitors) < 2:
        return None
    n = len(dataset.competitors)
    bt = BradleyTerry(n_competitors=n, verbose=False)
    results = bt.compute_ratings_and_cis(dataset, significance_level=significance_level)

    def jax_to_numpy(x: Any) -> np.ndarray:
        return np.asarray(jax.device_get(x), dtype=np.float64)

    out: dict[str, Any] = {}
    for k, v in results.items():
        if k == "competitors":
            out[k] = np.asarray(jax.device_get(v))
        elif hasattr(v, "shape"):
            out[k] = jax_to_numpy(v)
        else:
            out[k] = v
    return out, dataset


def build_leaderboard_rows(
    battles: list[BattleRecord],
    *,
    significance_level: float = 0.05,
    frozen_models: frozenset[str] = frozenset(),
    publish_exclude: frozenset[str] | None = None,
    gates: ListingGates | None = None,
    rating_histories: dict[str, tuple[float, ...]] | None = None,
    use_ipw: bool = True,
) -> LeaderboardResult:
    """
    Compute ratings/CIs via ``arena-rank`` BradleyTerry + sandwich CIs.

    ``publish_exclude``: models removed from *ranking denominator* only
    (doc §3.4 soft delist); ratings/CIs still from the joint fit on full data.
    """
    gates = gates or ListingGates()
    rating_histories = rating_histories or {}
    n_votes = count_n_votes_per_model(battles)
    fitted = fit_bradley_terry(
        battles, significance_level=significance_level, use_ipw=use_ipw
    )
    if fitted is None:
        return LeaderboardResult(rows_fit=[], rows_publication=None, competitors=())

    results, _dataset = fitted
    comps = _competitor_names_from_results(results)
    ratings = {comps[i]: float(results["ratings"][i]) for i in range(len(comps))}
    lowers = {comps[i]: float(results["rating_lower"][i]) for i in range(len(comps))}
    uppers = {comps[i]: float(results["rating_upper"][i]) for i in range(len(comps))}
    variances = {comps[i]: float(results["variances"][i]) for i in range(len(comps))}

    raw_r, best_r, worst_r = compute_ranks_for_publication(
        comps, ratings, lowers, uppers
    )

    rows_fit: list[LeaderboardRow] = []
    for m in comps:
        ci_w = uppers[m] - lowers[m]
        hist = rating_histories.get(m, ())
        st = status_from_gates(
            n_vote=n_votes.get(m, 0),
            ci_width=ci_w,
            rating_history=hist,
            frozen=m in frozen_models,
            gates=gates,
        )
        rows_fit.append(
            LeaderboardRow(
                model=m,
                rating=ratings[m],
                rating_lower=lowers[m],
                rating_upper=uppers[m],
                ci_width=ci_w,
                variance=variances[m],
                raw_rank=raw_r[m],
                best_rank=best_r[m],
                worst_rank=worst_r[m],
                n_vote=n_votes.get(m, 0),
                status=st,
                rating_history=hist,
            )
        )

    rows_pub: list[LeaderboardRow] | None = None
    if publish_exclude:
        pub_models = [m for m in comps if m not in publish_exclude]
        pr, pb, pw = compute_ranks_for_publication(
            pub_models, ratings, lowers, uppers
        )
        rows_pub = []
        for m in comps:
            ci_w = uppers[m] - lowers[m]
            hist = rating_histories.get(m, ())
            st = status_from_gates(
                n_vote=n_votes.get(m, 0),
                ci_width=ci_w,
                rating_history=hist,
                frozen=m in frozen_models,
                gates=gates,
            )
            if m in publish_exclude:
                rows_pub.append(
                    LeaderboardRow(
                        model=m,
                        rating=ratings[m],
                        rating_lower=lowers[m],
                        rating_upper=uppers[m],
                        ci_width=ci_w,
                        variance=variances[m],
                        raw_rank=raw_r[m],
                        best_rank=best_r[m],
                        worst_rank=worst_r[m],
                        n_vote=n_votes.get(m, 0),
                        status=st,
                        rating_history=hist,
                    )
                )
            else:
                rows_pub.append(
                    LeaderboardRow(
                        model=m,
                        rating=ratings[m],
                        rating_lower=lowers[m],
                        rating_upper=uppers[m],
                        ci_width=ci_w,
                        variance=variances[m],
                        raw_rank=pr[m],
                        best_rank=pb[m],
                        worst_rank=pw[m],
                        n_vote=n_votes.get(m, 0),
                        status=st,
                        rating_history=hist,
                    )
                )

    return LeaderboardResult(
        rows_fit=rows_fit,
        rows_publication=rows_pub,
        competitors=tuple(comps),
        raw_results=results,
    )


@dataclass
class ArenaRankScoreProvider:
    """
    BT-backed :class:`ScoreProvider` using the current battle list.

    Pass the same battle list the :class:`~arena_scheduler.state.ArenaState`
    was built from so ratings/CIs align with observed comparisons.
    """

    battles: list[BattleRecord]
    significance_level: float = 0.05
    use_ipw: bool = True
    default_rating: float = 1000.0
    default_ci_width: float = 120.0

    def snapshot(self, model_names: list[str]) -> ScoringSnapshot:
        if len(model_names) < 2:
            return DefaultScoreProvider(
                default_rating=self.default_rating,
                default_ci_width=self.default_ci_width,
            ).snapshot(model_names)

        lb = build_leaderboard_rows(
            self.battles,
            significance_level=self.significance_level,
            use_ipw=self.use_ipw,
        )
        if not lb.rows_fit:
            return DefaultScoreProvider(
                default_rating=self.default_rating,
                default_ci_width=self.default_ci_width,
            ).snapshot(model_names)

        by_model = {r.model: r for r in lb.rows_fit}
        ratings: dict[str, float] = {}
        ci_widths: dict[str, float] = {}
        for m in model_names:
            if m in by_model:
                ratings[m] = by_model[m].rating
                ci_widths[m] = by_model[m].ci_width
            else:
                ratings[m] = self.default_rating
                ci_widths[m] = self.default_ci_width
        return ScoringSnapshot(ratings=ratings, ci_widths=ci_widths)


class LeaderboardComputer:
    """Thin wrapper for tests and CLI; delegates to :func:`build_leaderboard_rows`."""

    def compute(
        self,
        battles: list[BattleRecord],
        *,
        significance_level: float = 0.05,
        frozen_models: frozenset[str] = frozenset(),
        publish_exclude: frozenset[str] | None = None,
        gates: ListingGates | None = None,
        rating_histories: dict[str, tuple[float, ...]] | None = None,
        use_ipw: bool = True,
    ) -> LeaderboardResult:
        return build_leaderboard_rows(
            battles,
            significance_level=significance_level,
            frozen_models=frozen_models,
            publish_exclude=publish_exclude,
            gates=gates,
            rating_histories=rating_histories,
            use_ipw=use_ipw,
        )
