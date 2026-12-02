"""阵容成型模型：当前盟约统计 → 目标盟约，靠「加人」和「转职」补齐。

游戏规则（2026-12 版本）：

    转职 = 给干员**追加**一个盟约，不改动原有盟约。
    - 盟约可以是核心盟约，也可以是附加盟约；追加后该干员对两条盟约各计 1。
    - 因为只加不减，干员特质正文里点名的【盟约】不会失效。
    - 一次转职要占两个道具位：「变形同构体」+「一个对应盟约的道具」，
      所以干员默认只能转 1 次；变形同构体总数 = 转职次数上限，
      每种盟约道具的数量 = 该盟约能被追加的次数上限。
    - 转职会占满道具位，被转的干员不能再带别的装备。

    场上是格子（默认 8，有道具可到 9），可以弃置现役干员腾位。

求解目标是字典序（本模块的 brute_force 与 solver.py 的 CP-SAT 必须一致）：

    ① 目标缺口之和最小（全达成时为 0）
    ② 转职次数最少 —— 变形同构体和盟约道具是最稀缺的资源
    ③ 阵容变动最少 —— 加人数 + 弃置数
    ④ 溢出层数最少 —— 超出目标的层数是纯浪费

本模块是纯 Python 模型，不依赖 ortools；CP-SAT 适配层在 solver.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from typing import Iterable, Mapping, Sequence

# ---------------------------------------------------------------------------
# 输入
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """一个候选干员（现役或可加入）当前的盟约画像。"""

    name: str
    majors: tuple[str, ...] = ()
    minors: tuple[str, ...] = ()
    on_field: bool = False
    #: 能不能被转职（道具位已满、或是玩家不想动的人时置 False）
    convertible: bool = True
    #: 能追加几个盟约；默认 1（两个道具位刚好够一次转职）
    capacity: int = 1
    #: 识别到的禁用干员
    banned: bool = False
    #: 在场时无条件给这些盟约额外加层，与自身拥有的盟约无关。
    #: 魔王就是这种：在场时所有核心盟约数量 +1。
    bonus: Mapping[str, int] = field(default_factory=dict)

    def bonus_for(self, covenant: str) -> int:
        return int(self.bonus.get(covenant, 0) or 0)

    @property
    def covenants(self) -> tuple[str, ...]:
        """去重后的盟约——统计口径只认「拥有」，不认大/小盟约。"""
        seen: dict[str, None] = {}
        for name in (*self.majors, *self.minors):
            seen.setdefault(name, None)
        return tuple(seen)


@dataclass(frozen=True)
class Budget:
    """玩家手上的资源与场地限制。"""

    cap: int = 8
    #: 变形同构体数量 = 转职总次数上限
    morph: int = 0
    #: 每种盟约道具的数量 = 该盟约可被追加的次数上限
    covenant_items: Mapping[str, int] = field(default_factory=dict)
    #: 是否允许弃置现役干员腾位。实际玩法里用「不勾选」表达弃置，
    #: 所以默认 False：现役干员一律保留。
    allow_drop: bool = False

    def item_budget(self, covenant: str) -> int:
        return max(0, int(self.covenant_items.get(covenant, 0) or 0))

    @property
    def total_conversions(self) -> int:
        """转职次数上限：受变形同构体和全部盟约道具双重约束。"""
        return min(max(0, int(self.morph)), sum(self.item_budget(c) for c in self.covenant_items))


class LineupError(ValueError):
    """输入本身不合法（勾选人数超格子、一个盟约都没填等），界面直接提示。"""


@dataclass(frozen=True)
class Targets:
    """目标盟约层数。核心盟约常用 3/6，附加盟约常用 2，这里只按整数比。"""

    counts: Mapping[str, int] = field(default_factory=dict)
    weights: Mapping[str, int] = field(default_factory=dict)

    def get(self, covenant: str) -> int:
        return max(0, int(self.counts.get(covenant, 0) or 0))

    def weight(self, covenant: str) -> int:
        return max(1, int(self.weights.get(covenant, 1) or 1))

    @property
    def active(self) -> dict[str, int]:
        """只保留目标 > 0 的盟约，保持传入顺序（决定求解与输出的顺序）。"""
        return {name: self.get(name) for name in self.counts if self.get(name) > 0}


# ---------------------------------------------------------------------------
# 统计与可达性
# ---------------------------------------------------------------------------


def covenant_counts(operators: Iterable[Candidate]) -> dict[str, int]:
    """一个阵容的盟约统计——侧栏与求解器共用的唯一口径。

    一个干员同时拥有大/小两条同名盟约也只算 1；
    ``Candidate.bonus``（魔王的「所有核心盟约 +1」）在这里一并加进去。
    """
    counts: dict[str, int] = {}
    for op in operators:
        for name in op.covenants:
            counts[name] = counts.get(name, 0) + 1
        for name, extra in op.bonus.items():
            if extra:
                counts[name] = counts.get(name, 0) + int(extra)
    return counts


def addable_covenants(candidate: Candidate, targets: Targets, budget: Budget) -> tuple[str, ...]:
    """这个干员还能被追加哪些盟约——只考虑目标盟约，转别的纯属浪费道具。"""
    have = set(candidate.covenants)
    out: list[str] = []
    for name in targets.active:
        if name in have:
            continue
        if budget.item_budget(name) <= 0:
            continue
        out.append(name)
    return tuple(out)


def diagnose(candidates: Sequence[Candidate], targets: Targets, budget: Budget) -> list[str]:
    """不可行时给出人话解释：先做几个廉价的可达性上界检查。"""
    notes: list[str] = []
    usable = [c for c in candidates if not c.banned]
    on_field = [c for c in usable if c.on_field]
    if len(on_field) > budget.cap:
        notes.append(f"现役 {len(on_field)} 人已超过格子上限 {budget.cap}，必须弃置。")
    for name, want in targets.active.items():
        native = sum(1 for c in usable if name in c.covenants)
        extra = min(
            sum(
                1
                for c in usable
                if name not in c.covenants and c.convertible and c.capacity > 0
            ),
            budget.item_budget(name),
        )
        ceiling = min(native + extra, budget.cap)
        if ceiling < want:
            notes.append(
                f"【{name}】目标 {want} 层，但全池最多 {ceiling} 层"
                f"（已有 {native} 人 + 最多追加 {extra} 人）。"
            )
    if not budget.allow_drop and len(on_field) > budget.cap:
        notes.append(f"不许弃置时最多只能留 {budget.cap} 人，现在勾了 {len(on_field)} 人。")
    if budget.total_conversions <= 0 and any(
        budget.item_budget(name) > 0 for name in targets.active
    ):
        notes.append("变形同构体数量为 0，无法进行任何转职。")
    return notes


def candidates_from_game(
    game,
    on_field: Iterable[str],
    *,
    pool: Iterable[str] | None = None,
    converted: Mapping[str, Sequence[str]] | None = None,
    banned: Iterable[str] = (),
    unconvertible: Iterable[str] = (),
    bonus: Mapping[str, Mapping[str, int]] | None = None,
) -> list[Candidate]:
    """把 GameData 的干员表转成 Candidate 列表。

    ``converted`` 是预设里已有的盟约覆盖（干员名 → 追加后的盟约），
    这样「当前阵容」可以直接读侧栏的 overrides，统计口径和界面保持一致。
    ``bonus`` 是「在场时无条件加层」的特殊效果（见 Candidate.bonus）。
    """
    on_field = list(dict.fromkeys(on_field))
    taken = set(on_field)
    pool_names = list(dict.fromkeys(pool)) if pool is not None else [
        name for name in game.operators if name not in taken
    ]
    major_names = {
        name for name, cov in getattr(game, "covenants", {}).items() if getattr(cov, "cls", "") == "major"
    }
    banned_set = set(banned)
    unconvertible_set = set(unconvertible)
    bonus_map = bonus or {}

    out: list[Candidate] = []
    for name, is_field in [(n, True) for n in on_field] + [(n, False) for n in pool_names]:
        op = game.operators.get(name)
        if op is None:
            continue
        majors = list(op.majors)
        minors = list(op.minors)
        for cov in (converted or {}).get(name, ()):
            # 预设里的追加盟约：按类别落到 majors / minors，统计时只认「拥有」
            if cov in majors or cov in minors:
                continue
            (majors if cov in major_names else minors).append(cov)
        out.append(
            Candidate(
                name=name,
                majors=tuple(majors),
                minors=tuple(minors),
                on_field=is_field,
                convertible=name not in unconvertible_set,
                banned=name in banned_set,
                bonus=dict(bonus_map.get(name, {})),
            )
        )
    return out


def verify_plan(
    candidates: Sequence[Candidate],
    plan: Plan,
    targets: Targets,
    budget: Budget,
) -> list[str]:
    """独立复核一个方案：重算目标函数，并检查所有硬约束。"""
    problems: list[str] = []
    by_name = {c.name: c for c in candidates if not c.banned}
    on_field = {c.name for c in by_name.values() if c.on_field}

    chosen = list(plan.keep) + list(plan.add)
    if len(chosen) != len(set(chosen)):
        problems.append("方案里有人被重复选中")
    if len(chosen) > budget.cap:
        problems.append(f"最终 {len(chosen)} 人超过格子上限 {budget.cap}")
    unknown = [n for n in chosen if n not in by_name]
    if unknown:
        problems.append(f"方案里有候选池之外的干员：{unknown}")
    if not budget.allow_drop and set(plan.drop):
        problems.append("不允许弃置却给出了弃置名单")
    if set(plan.drop) & set(chosen):
        problems.append("同一个人既被弃置又被保留")
    if not set(plan.drop) <= on_field:
        problems.append("弃置名单里有非现役干员")
    if not set(plan.keep) <= on_field:
        problems.append("保留名单里有非现役干员")

    per_op: dict[str, int] = {}
    per_cov: dict[str, int] = {}
    for op_name, covenant in plan.conversions:
        per_op[op_name] = per_op.get(op_name, 0) + 1
        per_cov[covenant] = per_cov.get(covenant, 0) + 1
        op = by_name.get(op_name)
        if op is None:
            problems.append(f"转职对象不在候选池：{op_name}")
            continue
        if not op.convertible:
            problems.append(f"{op_name} 不允许转职")
        if covenant in op.covenants:
            problems.append(f"{op_name} 已经拥有【{covenant}】")
    for op_name, used in per_op.items():
        op = by_name.get(op_name)
        if op is not None and used > op.capacity:
            problems.append(f"{op_name} 转职 {used} 次，超过上限 {op.capacity}")
    if len(plan.conversions) > budget.total_conversions:
        problems.append(f"转职 {len(plan.conversions)} 次，超过总预算 {budget.total_conversions}")
    for covenant, used in per_cov.items():
        if used > budget.item_budget(covenant):
            problems.append(f"【{covenant}】道具只有 {budget.item_budget(covenant)} 个，用了 {used} 个")

    final = [by_name[n] for n in chosen if n in by_name]
    counts = covenant_counts(final)
    for _op_name, covenant in plan.conversions:
        counts[covenant] = counts.get(covenant, 0) + 1

    short = 0
    shortfall: dict[str, int] = {}
    for name, want in targets.active.items():
        miss = max(0, want - counts.get(name, 0))
        if miss:
            shortfall[name] = miss
        short += miss * targets.weight(name)
    waste = sum(max(0, counts.get(name, 0) - want) for name, want in targets.active.items())
    expected = (short, len(plan.conversions), len(plan.add) + len(plan.drop), waste)
    if tuple(plan.objective) != expected:
        problems.append(f"方案自报目标 {tuple(plan.objective)} 与实际 {expected} 不符")
    if dict(plan.counts) != dict(counts):
        problems.append("方案自报的盟约层数与重算结果不一致")
    if dict(plan.shortfall) != shortfall:
        problems.append("方案自报的缺口与实际不一致")
    return problems


# ---------------------------------------------------------------------------
# 结果
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """一个成型方案。"""

    keep: tuple[str, ...] = ()
    add: tuple[str, ...] = ()
    drop: tuple[str, ...] = ()
    #: (干员, 追加的盟约)
    conversions: tuple[tuple[str, str], ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    targets: Mapping[str, int] = field(default_factory=dict)
    shortfall: Mapping[str, int] = field(default_factory=dict)
    #: (缺口之和, 转职数, 变动数, 溢出数)
    objective: tuple[int, int, int, int] = (0, 0, 0, 0)
    notes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.objective[0] == 0

    @property
    def final(self) -> tuple[str, ...]:
        return self.keep + self.add

    def describe(self) -> str:
        """人话结果：是否达成 + 加谁 + 转谁。

        不列逐条盟约表格、也不算「顺带层数」——那些数字在窗口的表格里已经有了。
        """
        lines: list[str] = []
        if self.ok:
            lines.append(f"目标达成（加入 {len(self.add)} 人 · 转职 {len(self.conversions)} 次）")
        else:
            missed = "、".join(
                f"{name} {int(self.counts.get(name, 0))}/{int(want)}"
                for name, want in self.targets.items()
                if int(self.counts.get(name, 0)) < int(want)
            )
            head = f"目标未达成（差 {self.objective[0]} 层）"
            lines.append(f"{head}：{missed}" if missed else head)

        if self.add:
            lines.append(f"加入 {len(self.add)} 人：{'、'.join(self.add)}")
        if self.drop:
            lines.append(f"弃置 {len(self.drop)} 人：{'、'.join(self.drop)}")
        if self.conversions:
            body = "、".join(f"{op} 追加【{cov}】" for op, cov in self.conversions)
            lines.append(f"转职 {len(self.conversions)} 次：{body}")
        if not (self.add or self.drop or self.conversions):
            lines.append("阵容已经达标，不需要改动")

        for note in self.notes:
            lines.append(f"提示：{note}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 暴力参考实现（小规模，用于和 CP-SAT 对拍）
# ---------------------------------------------------------------------------


def _best_conversions(
    final: Sequence[Candidate],
    targets: Targets,
    budget: Budget,
) -> tuple[tuple[int, int, int], dict[str, int], dict[str, int], list[tuple[str, str]]]:
    """给定阵容，穷举转职方案。

    返回 ((缺口之和, 转职次数, 溢出数), 达成数, 缺口明细, 转职列表)。
    阵容固定时「变动数」是常数，所以这里按 (缺口, 转职次数, 溢出) 比较即可，
    正好对上外层 (缺口, 转职, 变动, 溢出) 的字典序。
    """
    actions: list[tuple[str, str]] = []
    for op in final:
        if not op.convertible or op.capacity <= 0:
            continue
        for name in addable_covenants(op, targets, budget):
            actions.append((op.name, name))

    max_conv = min(budget.total_conversions, len(actions))
    best: tuple[tuple[int, int, int], dict[str, int], dict[str, int], list[tuple[str, str]]] | None = None

    for r in range(0, max_conv + 1):
        for combo in combinations(actions, r):
            per_op: dict[str, int] = {}
            per_cov: dict[str, int] = {}
            for op_name, covenant in combo:
                per_op[op_name] = per_op.get(op_name, 0) + 1
                per_cov[covenant] = per_cov.get(covenant, 0) + 1
            if any(per_cov[c] > budget.item_budget(c) for c in per_cov):
                continue
            if any(
                per_op[op.name] > (op.capacity if op.convertible else 0)
                for op in final
                if op.name in per_op
            ):
                continue

            counts: dict[str, int] = {}
            for op in final:
                for name in op.covenants:
                    counts[name] = counts.get(name, 0) + 1
                for name, extra in op.bonus.items():
                    if extra:
                        counts[name] = counts.get(name, 0) + int(extra)
            for _op_name, covenant in combo:
                counts[covenant] = counts.get(covenant, 0) + 1

            short = 0
            shortfall: dict[str, int] = {}
            for name, want in targets.active.items():
                miss = max(0, want - counts.get(name, 0))
                if miss:
                    shortfall[name] = miss
                short += miss * targets.weight(name)
            waste = sum(max(0, counts.get(name, 0) - want) for name, want in targets.active.items())

            key = (short, len(combo), waste)
            if best is None or key < best[0]:
                best = (key, counts, shortfall, list(combo))

    if best is None:  # 理论上不会发生：r=0 的组合总是可行
        raise RuntimeError("_best_conversions 没有可行组合")
    return best


def brute_force(
    candidates: Sequence[Candidate],
    targets: Targets,
    budget: Budget,
    *,
    limit: int = 500_000,
) -> Plan:
    """穷举参考解，只在候选池很小时使用，专供对拍。"""
    usable = [c for c in candidates if not c.banned]
    on_field = [c for c in usable if c.on_field]
    pool = [c for c in usable if not c.on_field]

    drop_choices: list[tuple[Candidate, ...]] = [()]
    if budget.allow_drop:
        drop_choices += [combo for r in range(1, len(on_field) + 1) for combo in combinations(on_field, r)]

    best: tuple[tuple[int, int, int, int], Plan] | None = None
    visited = 0
    for dropped in drop_choices:
        dropped_names = {c.name for c in dropped}
        kept = [c for c in on_field if c.name not in dropped_names]
        room = budget.cap - len(kept)
        if room < 0:
            continue
        for r in range(0, min(len(pool), room) + 1):
            for added in combinations(pool, r):
                visited += 1
                if visited > limit:
                    raise RuntimeError("brute_force 规模过大，请缩小候选池")
                final = kept + list(added)
                (short, conv, waste), counts, shortfall, conversions = _best_conversions(
                    final, targets, budget
                )
                changes = len(added) + len(dropped)
                objective = (short, conv, changes, waste)
                if best is None or objective < best[0]:
                    best = (
                        objective,
                        Plan(
                            keep=tuple(c.name for c in kept),
                            add=tuple(c.name for c in added),
                            drop=tuple(c.name for c in dropped),
                            conversions=tuple(conversions),
                            counts=counts,
                            targets={n: w for n, w in targets.active.items()},
                            shortfall=shortfall,
                            objective=objective,
                        ),
                    )
    if best is None:
        raise RuntimeError("brute_force 没有可行解")
    return best[1]
