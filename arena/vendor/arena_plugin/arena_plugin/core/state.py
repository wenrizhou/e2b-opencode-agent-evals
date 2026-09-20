"""Arena model/pair state derived from battle history."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from random import Random
from typing import Iterable

from arena_plugin.core.data import BattleRecord


def pair_key(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))


class ModelStatus(str, Enum):
    """Lifecycle; scheduler skips frozen models."""

    observing = "observing"
    listed = "listed"
    frozen = "frozen"


@dataclass
class ModelState:
    name: str
    exposure: int = 0
    battle_count: int = 0
    status: ModelStatus = ModelStatus.observing

    def inc_exposure(self, n: int = 1) -> None:
        self.exposure += n

    def inc_battles(self, n: int = 1) -> None:
        self.battle_count += n


@dataclass
class ArenaState:
    """Counts and model registry built from historical battles."""

    models: dict[str, ModelState] = field(default_factory=dict)
    pair_battles: dict[tuple[str, str], int] = field(default_factory=dict)
    # 每对模型里"字典序在前的那个站 A 位"的场次。用来把 A/B 位配平回 50/50。
    pair_a_first: dict[tuple[str, str], int] = field(default_factory=dict)

    @classmethod
    def from_battles(
        cls,
        battles: Iterable[BattleRecord],
        *,
        frozen_models: frozenset[str] | None = None,
    ) -> ArenaState:
        st = cls()
        for b in battles:
            st.apply_battle(b.model_a, b.model_b)
        frozen = frozen_models or frozenset()
        for name in frozen:
            if name in st.models:
                st.models[name].status = ModelStatus.frozen
        return st

    def ensure_model(self, name: str) -> ModelState:
        if name not in self.models:
            self.models[name] = ModelState(name=name)
        return self.models[name]

    def apply_battle(self, model_a: str, model_b: str) -> None:
        """Increment exposure (per side), pair battle count and A/B slot count."""
        for m in (model_a, model_b):
            self.ensure_model(m).inc_exposure(1)
        pk = pair_key(model_a, model_b)
        self.pair_battles[pk] = self.pair_battles.get(pk, 0) + 1
        if model_a == pk[0]:
            self.pair_a_first[pk] = self.pair_a_first.get(pk, 0) + 1
        for m in (model_a, model_b):
            self.ensure_model(m).inc_battles(1)

    def active_models(self) -> list[str]:
        return sorted(
            m for m, ms in self.models.items() if ms.status != ModelStatus.frozen
        )

    def pair_count(self, a: str, b: str) -> int:
        return self.pair_battles.get(pair_key(a, b), 0)

    def slot_counts(self, a: str, b: str) -> tuple[int, int]:
        """这一对历史上 ``(字典序在前者站 A 位, 站 B 位)`` 各多少场。"""
        pk = pair_key(a, b)
        total = self.pair_battles.get(pk, 0)
        first = self.pair_a_first.get(pk, 0)
        return first, total - first

    def orient(self, a: str, b: str, rng: Random | None = None) -> tuple[str, str]:
        """决定这一场谁站 A 位，往 50/50 收敛。

        ``active_models()`` 返回的是 ``sorted()`` 的结果，而 ``_all_candidate_pairs``
        取 ``active[i], active[j]``（i<j），所以在上游实现里 A/B 位**完全等于模型名的
        字典序**，从来没有随机化过。这不是小事：裁判对 A 位有约 +5.7pp 的系统性偏好
        （本仓库两次受控实验分别测得 55.6% / 55.7%），而 Python 的字符串排序把大写字母
        全排在小写之前——于是 ``MiniCPM5-*`` / ``Qwen3*`` 这类自训模型对上
        ``claude-*`` / ``glm-*`` / ``gpt-*`` / ``kimi-*`` 时永远站 A 位，白拿位置红利，
        自训模型和前沿模型的真实差距被系统性低估。

        这里按历史缺口决定朝向（少的那边补），持平时用 rng 掷硬币。所以它不只是
        "以后不再累积偏差"，还会主动把已经偏掉的对慢慢拉回来。
        """
        first, second = self.slot_counts(a, b)
        pk = pair_key(a, b)
        if first < second:
            left, right = pk[0], pk[1]
        elif first > second:
            left, right = pk[1], pk[0]
        else:
            left, right = (pk[0], pk[1]) if (rng or Random()).random() < 0.5 else (pk[1], pk[0])
        return left, right
