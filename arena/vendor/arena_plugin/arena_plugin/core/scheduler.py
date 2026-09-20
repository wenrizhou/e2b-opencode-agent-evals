"""Weighted pair scheduling: coverage, closeness, uncertainty, newBoost."""

from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any

from arena_plugin.core.scoring import DefaultScoreProvider, ScoreProvider
from arena_plugin.core.state import ArenaState


class Phase(str, Enum):
    cold_start = "cold_start"
    convergence = "convergence"
    new_model_boost = "new_model_boost"


@dataclass(frozen=True)
class MixCoefficients:
    alpha: float
    beta: float
    gamma: float
    delta: float
    multiplicative_closeness: bool = False
    exploration_floor: float = 0.0

    def to_json_dict(self) -> dict[str, float | bool]:
        return {
            "alpha": self.alpha,
            "beta": self.beta,
            "gamma": self.gamma,
            "delta": self.delta,
            "multiplicative_closeness": self.multiplicative_closeness,
            "exploration_floor": self.exploration_floor,
        }


DEFAULT_MIX_BY_PHASE: dict[Phase, MixCoefficients] = {
    # 冷启动要的是广覆盖：新模型分数还没定位，先跟各个分段都打一点。这里保持加法。
    Phase.cold_start: MixCoefficients(alpha=0.55, beta=0.15, gamma=0.20, delta=0.35),
    # 收敛期和加模型期的目标都是"把相邻名次分开"，走乘性闸门。
    Phase.convergence: MixCoefficients(
        alpha=0.10,
        beta=0.60,
        gamma=0.30,
        delta=0.00,
        multiplicative_closeness=True,
        exploration_floor=0.02,
    ),
    # 原为 beta=0.30 / gamma=0.35，即 uncertainty 比 closeness 还重。榜单成熟后各模型
    # CI 挤在一起，uncertainty 近似常数，在加法里只抬高所有 pair 的地板、把 closeness
    # 摊薄。现在 closeness 主导且转为乘性。
    Phase.new_model_boost: MixCoefficients(
        alpha=0.10,
        beta=0.60,
        gamma=0.20,
        delta=0.40,
        multiplicative_closeness=True,
        exploration_floor=0.02,
    ),
}

DEFAULT_BATCH_SIZE = 32
# 120：打出可用分数后切到 closeness。850 会把整轮加模型锁在均摊覆盖里。
DEFAULT_COLD_START_EXPOSURE_THRESHOLD = 120
DEFAULT_DEDUP_RECENT_BATTLES = 30
DEFAULT_TAU = 60.0


def mix_for_phase(
    phase: Phase,
    overrides: dict[Phase, MixCoefficients] | None = None,
) -> MixCoefficients:
    """Exploration / closeMatch / uncertaintyBoost / newBoost weights (tunable)."""
    if overrides and phase in overrides:
        return overrides[phase]
    return DEFAULT_MIX_BY_PHASE[phase]


@dataclass
class ScheduleConfig:
    """Tunable scheduler hyperparameters."""

    phase: Phase = Phase.cold_start
    cold_start_exposure_threshold: int = DEFAULT_COLD_START_EXPOSURE_THRESHOLD
    tau: float = DEFAULT_TAU
    dedup_recent_battles: int = DEFAULT_DEDUP_RECENT_BATTLES
    max_sample_attempts: int = 5000
    mix_overrides: dict[Phase, MixCoefficients] | None = None
    # 上游没有这个开关：A/B 位就是模型名的字典序，导致裁判的位置偏好被固定分配给
    # 名字靠前的一方。详见 ``ArenaState.orient``。关掉即回到上游行为。
    balance_slots: bool = True


@dataclass
class ScheduledPair:
    model_a: str
    model_b: str
    phase: str
    weight: float
    sampling_probability: float
    components: dict[str, float]
    pair_battles_before: int
    exposure_a_before: int
    exposure_b_before: int
    reason: str

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "model_a": self.model_a,
            "model_b": self.model_b,
            "phase": self.phase,
            "weight": self.weight,
            "sampling_probability": self.sampling_probability,
            "components": self.components,
            "pair_battles_before": self.pair_battles_before,
            "exposure_a_before": self.exposure_a_before,
            "exposure_b_before": self.exposure_b_before,
            "reason": self.reason,
        }


def coverage(n_ij: int) -> float:
    return 1.0 / math.sqrt(1.0 + float(n_ij))


def closeness(r_i: float, r_j: float, tau: float) -> float:
    return math.exp(-abs(r_i - r_j) / tau)


def uncertainty(w_i: float, w_j: float, w_max: float, w_min: float = 0.0) -> float:
    """双方 CI 宽度的相对值，按 ``[w_min, w_max]`` 线性拉伸到 ``[0, 1]``。

    只除以 ``w_max``（``w_min=0``，旧行为）在冷启动阶段没问题：那时有的模型一场没打、
    CI 极宽，有的已经很窄，比值本身就有区分度。但榜单成熟后所有模型的 CI 会挤到一个
    窄区间（实测 18–34），此时这一项对每个 pair 都是 0.7~0.95，**近似常数**。加权和里
    的常数项不改变任何 pair 的相对优势，只是把所有权重一起抬高——而权重是拿去做
    ``rng.choices`` 归一化采样的，抬高地板等于把分布往均匀推，closeness 再大也被摊薄。

    减掉候选池里的最小值之后，这一项才真正表达"这一对比别人更需要多打"。
    """
    if w_max <= w_min:
        return 0.0
    avg = (w_i + w_j) / 2.0
    return min(1.0, max(0.0, (avg - w_min) / (w_max - w_min)))


def pair_weight(
    *,
    n_ij: int,
    r_i: float,
    r_j: float,
    w_ci_i: float,
    w_ci_j: float,
    w_ci_max: float,
    new_boost: bool,
    mix: MixCoefficients,
    tau: float,
    w_ci_min: float = 0.0,
) -> tuple[float, dict[str, float]]:
    cov = coverage(n_ij)
    clo = closeness(r_i, r_j, tau)
    unc = uncertainty(w_ci_i, w_ci_j, w_ci_max, w_ci_min)
    nb = 1.0 if new_boost else 0.0
    if mix.multiplicative_closeness:
        # closeness 作为乘性闸门，而不是加权和里的一项。
        #
        # 加法形式下，coverage / uncertainty 这些与"分差"无关的项会构成一个权重地板：
        # 分差 200 分的 pair 实测 w≈0.176，其中 closeness 只贡献 0.022（13%）。而权重是
        # 拿去做归一化采样的，地板越高分布越接近均匀——于是分差 400 分的组合和相邻名次
        # 拿到的场次是同一量级，实测 44% 的预算打在 200+ 分差上。这类对战的结果几乎必然，
        # 对分开相邻名次没有信息量。
        #
        # 乘上去之后，"值不值得打"（分差）和"打了收益多大"（场次少 / CI 宽 / 新模型）
        # 分成两层：远距离 pair 无论 coverage 多高都会被 clo 压下去。
        # exploration_floor 留一条均匀底噪，保证长程 pair 不会彻底断供——BT 的分数尺度
        # 需要跨分段的比较来锚定，全打相邻名次会让长程分差靠链式传递累积噪声。
        w = mix.exploration_floor + clo * (
            mix.beta + mix.alpha * cov + mix.gamma * unc + mix.delta * nb
        )
    else:
        w = (
            mix.alpha * cov
            + mix.beta * clo
            + mix.gamma * unc
            + mix.delta * nb
        )
    comp = {
        "coverage": cov,
        "closeness": clo,
        "uncertainty": unc,
        "new_boost": nb,
    }
    return w, comp


def _all_candidate_pairs(active: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            out.append((active[i], active[j]))
    return out


def _cold_start_pairs(
    candidates: list[tuple[str, str]],
    state: ArenaState,
    threshold: int,
    *,
    include_uncovered_pairs: bool = False,
) -> list[tuple[str, str]]:
    return [
        (a, b)
        for a, b in candidates
        if state.models[a].exposure < threshold
        or state.models[b].exposure < threshold
        or (include_uncovered_pairs and state.pair_count(a, b) == 0)
    ]


def _dedup_window_models(recent: deque[str], max_battles: int) -> frozenset[str]:
    """Last `max_battles` battles contributed two models each (ordered)."""
    cap = max(0, max_battles) * 2
    if cap == 0:
        return frozenset()
    items = list(recent)[-cap:] if len(recent) > cap else list(recent)
    return frozenset(items)


def schedule_next_batch(
    state: ArenaState,
    *,
    config: ScheduleConfig,
    score_provider: ScoreProvider | None = None,
    rng: random.Random | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    recent_models: deque[str] | None = None,
) -> list[ScheduledPair]:
    """
    Sample `batch_size` pairs from the weighted distribution.

    The passed ``state`` is updated after each sampled pair, so later rows in
    the same batch see incremented exposure and pair-battle counts.
    """
    rng = rng or random.Random()
    provider = score_provider or DefaultScoreProvider()
    active = state.active_models()
    if len(active) < 2:
        return []

    mix = mix_for_phase(config.phase, config.mix_overrides)
    snap = provider.snapshot(active)
    w_max = snap.max_ci_width()
    # uncertainty 要按候选池的实际跨度归一化，否则 CI 挤在一起时它退化成常数。
    # 用模型级最小值（而不是 pair 平均的最小值）当下界：pair 平均本身已经是两个模型的
    # 均值，再拿平均值的极差归一会把区分度放大到失真。
    w_min = min(snap.ci_widths.values()) if snap.ci_widths else 0.0

    all_pairs = _all_candidate_pairs(active)

    recent = recent_models if recent_models is not None else deque()
    maxlen = max(0, config.dedup_recent_battles * 2)
    if recent_models is None and maxlen > 0:
        recent = deque(maxlen=maxlen)

    out: list[ScheduledPair] = []
    for _ in range(batch_size):
        cold_pairs = _cold_start_pairs(
            all_pairs,
            state,
            config.cold_start_exposure_threshold,
            include_uncovered_pairs=(
                config.phase == Phase.cold_start
                and config.cold_start_exposure_threshold > 0
            ),
        )
        use_cold = len(cold_pairs) > 0
        pool = cold_pairs if use_cold else all_pairs
        reason_base = "cold_start_priority" if use_cold else "weighted_sample"
        reason = reason_base

        pair_weights: list[float] = []
        pair_comps: list[dict[str, float]] = []
        valid_pool: list[tuple[str, str]] = []

        for a, b in pool:
            n_ij = state.pair_count(a, b)
            r_i = snap.ratings[a]
            r_j = snap.ratings[b]
            w_i = snap.ci_widths.get(a, w_max)
            w_j = snap.ci_widths.get(b, w_max)
            thr = config.cold_start_exposure_threshold
            new_b = (
                state.models[a].exposure < thr or state.models[b].exposure < thr
            )
            w, comp = pair_weight(
                n_ij=n_ij,
                r_i=r_i,
                r_j=r_j,
                w_ci_i=w_i,
                w_ci_j=w_j,
                w_ci_max=w_max,
                w_ci_min=w_min,
                new_boost=new_b,
                mix=mix,
                tau=config.tau,
            )
            valid_pool.append((a, b))
            pair_weights.append(max(w, 1e-12))
            pair_comps.append(comp)

        banned = _dedup_window_models(recent, config.dedup_recent_battles)
        filtered: list[tuple[int, float]] = []
        for idx, w in enumerate(pair_weights):
            a, b = valid_pool[idx]
            if config.dedup_recent_battles <= 0 or (a not in banned and b not in banned):
                filtered.append((idx, w))

        if use_cold:
            min_pool_pair_battles = min(
                state.pair_count(*valid_pool[idx]) for idx in range(len(valid_pool))
            )
            lowest_count_pairs = [
                (idx, w)
                for idx, w in enumerate(pair_weights)
                if state.pair_count(*valid_pool[idx]) == min_pool_pair_battles
            ]
            dedup_lowest_count_pairs = [
                (idx, w)
                for idx, w in lowest_count_pairs
                if config.dedup_recent_battles <= 0
                or (valid_pool[idx][0] not in banned and valid_pool[idx][1] not in banned)
            ]
            if dedup_lowest_count_pairs:
                filtered = dedup_lowest_count_pairs
            else:
                # In cold start, model-level dedup can otherwise lock 12 models
                # into a fixed matching and starve most pair edges.
                filtered = lowest_count_pairs
                reason = "cold_start_coverage_relaxed_dedup"
        elif not filtered:
            filtered = list(enumerate(pair_weights))

        idxs = [i for i, _ in filtered]
        fweights = [w for _, w in filtered]
        total_fw = sum(fweights)
        chosen_local = rng.choices(range(len(idxs)), weights=fweights, k=1)[0]
        chosen_idx = idxs[chosen_local]
        a, b = valid_pool[chosen_idx]
        w_sel = fweights[chosen_local]
        p_sel = w_sel / total_fw if total_fw > 0 else 0.0
        pair_battles_before = state.pair_count(a, b)
        exposure_a_before = state.models[a].exposure
        exposure_b_before = state.models[b].exposure

        if config.balance_slots:
            # 这一步只定"谁站 A 位"，不改选中的是哪一对：权重的三个分量
            # （coverage / closeness / uncertainty）都是对称的，朝向不影响采样。
            a, b = state.orient(a, b, rng)
            exposure_a_before = state.models[a].exposure
            exposure_b_before = state.models[b].exposure

        if maxlen > 0:
            recent.append(a)
            recent.append(b)

        out.append(
            ScheduledPair(
                model_a=a,
                model_b=b,
                phase=config.phase.value,
                weight=w_sel,
                sampling_probability=p_sel,
                components=pair_comps[chosen_idx],
                pair_battles_before=pair_battles_before,
                exposure_a_before=exposure_a_before,
                exposure_b_before=exposure_b_before,
                reason=reason,
            )
        )
        state.apply_battle(a, b)

    return out
