"""lineup / solver 的回归测试。

核心任务是**对拍**：在小实例上，CP-SAT 与穷举参考实现必须给出相同的字典序
目标值，并且 CP-SAT 返回的方案要通过 verify_plan 的全部硬约束检查。

跑法：
    python -m pytest tests -q
    python -m tests.test_lineup          # 不装 pytest 也能跑

注意：本机 anaconda 里 ortools 与 pyarrow 的 DLL 互斥（ImportError: DLL load
failed），而 pytest 会顺带拉起 pandas→pyarrow，所以在这台机器上请用
``python -m tests.test_lineup``；打包版排除了 pandas，不受影响。
"""

from __future__ import annotations

import random
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spa_quicklook import lineup, solver  # noqa: E402

# ---------------------------------------------------------------------------
# 手工用例
# ---------------------------------------------------------------------------


def _c(name, majors=(), minors=(), on_field=False, **kw):
    return lineup.Candidate(name=name, majors=tuple(majors), minors=tuple(minors), on_field=on_field, **kw)


def test_counts_dedupe_same_covenant():
    """同一个干员的大/小盟约同名时只算 1 层。"""
    ops = [
        _c("A", majors=("炎",), minors=("灵巧",)),
        _c("B", majors=("炎",), minors=("炎",)),
    ]
    assert lineup.covenant_counts(ops) == {"炎": 2, "灵巧": 1}


def test_append_only_never_removes_covenants():
    """转职只追加：原有盟约和特质依赖的盟约都还在。"""
    ops = [_c("卡达", minors=("奥术",)), _c("诗怀雅", majors=("炎",), on_field=True)]
    targets = lineup.Targets({"奥术": 2})
    budget = lineup.Budget(cap=4, morph=1, covenant_items={"奥术": 1})
    plan = solver.solve(ops, targets, budget)
    assert plan.ok
    assert ("卡达", "奥术") not in plan.conversions  # 已经拥有，不能重复追加
    assert plan.conversions and plan.conversions[0][1] == "奥术"
    assert lineup.verify_plan(ops, plan, targets, budget) == []


def test_refuses_when_no_item_for_that_covenant():
    ops = [_c("A", majors=("炎",), on_field=True)]
    targets = lineup.Targets({"炎": 3})
    budget = lineup.Budget(cap=3, morph=2, covenant_items={"炎": 0})
    plan = solver.solve(ops, targets, budget)
    assert not plan.ok
    assert plan.shortfall["炎"] == 2


def test_cap_and_drop():
    """格子满时必须弃置才能加人。"""
    ops = [_c("旧1", majors=("炎",), on_field=True), _c("旧2", minors=("灵巧",), on_field=True)]
    pool = [_c("新1", majors=("炎",)), _c("新2", majors=("炎",))]
    targets = lineup.Targets({"炎": 2})
    budget = lineup.Budget(cap=2, morph=0, allow_drop=True)
    plan = solver.solve(ops + pool, targets, budget)
    assert plan.ok
    assert plan.drop and plan.add  # 换掉无关的人
    assert lineup.verify_plan(ops + pool, plan, targets, budget) == []

    frozen = lineup.Budget(cap=2, morph=0, allow_drop=False)
    with_drop_forbidden = solver.solve(ops + pool, targets, frozen)
    assert not with_drop_forbidden.drop


def test_soft_target_reports_shortfall():
    ops = [
        _c("A", majors=("炎",), on_field=True),
        _c("B", majors=("炎",), on_field=True),
        _c("C", minors=("灵巧",), on_field=True),
    ]
    targets = lineup.Targets({"炎": 6})
    budget = lineup.Budget(cap=4, morph=1, covenant_items={"炎": 1})
    plan = solver.solve(ops, targets, budget)
    assert not plan.ok
    # A、B 天然算 2 层，C 是唯一还能追加【炎】的人 → 最多 3 层
    assert plan.conversions == (("C", "炎"),)
    assert plan.counts.get("炎", 0) == 3
    assert plan.shortfall["炎"] == 3
    assert plan.notes  # 有可达性提示


def test_conversion_needs_both_shape_shifter_and_item():
    """只有盟约道具、没有变形同构体时不能转职。"""
    ops = [_c("A", majors=("炎",), on_field=True), _c("B", minors=("灵巧",), on_field=True)]
    targets = lineup.Targets({"炎": 2})
    no_morph = lineup.Budget(cap=2, morph=0, covenant_items={"炎": 5})
    plan = solver.solve(ops, targets, no_morph)
    assert not plan.ok and plan.shortfall["炎"] == 1
    ok = lineup.Budget(cap=2, morph=1, covenant_items={"炎": 1})
    plan2 = solver.solve(ops, targets, ok)
    assert plan2.ok and plan2.conversions == (("B", "炎"),)


def test_blocked_conversion_is_respected():
    """标记为不可转职的干员，求解器不允许对他做转职。"""
    ops = [
        _c("A", majors=("炎",), on_field=True),
        _c("B", minors=("灵巧",), on_field=True, convertible=False),
    ]
    targets = lineup.Targets({"炎": 2})
    budget = lineup.Budget(cap=2, morph=1, covenant_items={"炎": 1})
    plan = solver.solve(ops, targets, budget)
    assert plan.conversions == ()
    assert not plan.ok and plan.shortfall["炎"] == 1
    assert lineup.verify_plan(ops, plan, targets, budget) == []


def test_wildcard_bonus_counts_all_majors():
    """魔王：在场时所有核心盟约 +1，不碰附加盟约，也不影响自身调和。"""
    ops = [
        _c("魔王", minors=("调和",), on_field=True, bonus={"炎": 1, "谢拉格": 1}),
        _c("A", majors=("炎",), on_field=True),
        _c("B", minors=("灵巧",), on_field=True),
    ]
    counts = lineup.covenant_counts(ops)
    assert counts["炎"] == 2  # A 天然 1 + 魔王 1
    assert counts["谢拉格"] == 1  # 没人天然有，只有魔王的加成
    assert counts["灵巧"] == 1  # 附加盟约不吃加成
    assert counts["调和"] == 1


def test_wildcard_bonus_lets_solver_skip_an_operator():
    """有魔王时两个目标不用再加人。"""
    ops = [
        _c("魔王", minors=("调和",), on_field=True, bonus={"炎": 1, "谢拉格": 1}),
        _c("A", majors=("炎",), on_field=True),
    ]
    plan = solver.solve(ops, lineup.Targets({"炎": 2, "谢拉格": 1}), lineup.Budget(cap=2))
    assert plan.ok
    assert plan.add == ()
    assert plan.counts["炎"] == 2 and plan.counts["谢拉格"] == 1


class _StubCov:
    def __init__(self, name, cls="major"):
        self.name = name
        self.cls = cls


class _StubOp:
    def __init__(self, name, majors=(), minors=()):
        self.name = name
        self.majors = tuple(majors)
        self.minors = tuple(minors)

    @property
    def covenants(self):
        return self.majors + self.minors


class _StubGame:
    def __init__(self):
        self.majors = [_StubCov("炎"), _StubCov("谢拉格")]
        self.minors = [_StubCov("调和", "minor"), _StubCov("灵巧", "minor")]
        self.operators = {
            "魔王": _StubOp("魔王", minors=("调和",)),
            "盟约·辅助干员": _StubOp("盟约·辅助干员", minors=("调和",)),
            "锏": _StubOp("锏", majors=("谢拉格",)),
        }


def test_wildcard_bonus_follows_harmony_covenant():
    """加成属于「调和」这个盟约：所有带调和的干员都算，不只是魔王。"""
    from spa_quicklook.lineup_dialog import wildcard_bonus

    bonus = wildcard_bonus(_StubGame())
    assert set(bonus) == {"魔王", "盟约·辅助干员"}
    assert bonus["魔王"] == {"炎": 1, "谢拉格": 1}
    assert bonus["盟约·辅助干员"] == {"炎": 1, "谢拉格": 1}


# ---------------------------------------------------------------------------
# 对拍：随机小实例上 CP-SAT vs 穷举
# ---------------------------------------------------------------------------


def _random_instance(rng: random.Random) -> tuple[list[lineup.Candidate], lineup.Targets, lineup.Budget]:
    majors = ["炎", "阿戈尔", "谢拉格", "卡西米尔"]
    minors = ["灵巧", "精准", "迅捷", "奥术"]
    n_field = rng.randint(0, 3)
    n_pool = rng.randint(0, 4)

    def make(i, on_field):
        got_major = tuple(rng.sample(majors, rng.choice([0, 0, 1, 1, 2])))
        got_minor = tuple(rng.sample(minors, rng.choice([0, 1, 1, 2])))
        return lineup.Candidate(
            name=("F%d" % i) if on_field else ("P%d" % i),
            majors=got_major,
            minors=got_minor,
            on_field=on_field,
            convertible=rng.random() > 0.15,
            capacity=1 if rng.random() > 0.1 else 2,
        )

    candidates = [make(i, True) for i in range(n_field)] + [make(i, False) for i in range(n_pool)]
    # 一半实例给某个干员加「在场光环」（魔王那种），让两边都要处理这条加成
    if candidates and rng.random() < 0.5:
        victim = rng.randrange(len(candidates))
        candidates[victim] = replace(candidates[victim], bonus={rng.choice(majors): 1})

    target_names = rng.sample(majors + minors, rng.randint(1, 3))
    targets = lineup.Targets({name: rng.choice([2, 3, 4, 6]) for name in target_names})
    items = {name: rng.randint(0, 2) for name in target_names}
    cap = rng.randint(2, 5)
    allow_drop = rng.random() > 0.3
    if not allow_drop:
        cap = max(cap, n_field)  # 不允许弃置时，现役人数不能超过格子
    budget = lineup.Budget(cap=cap, morph=rng.randint(0, 2), covenant_items=items, allow_drop=allow_drop)
    return candidates, targets, budget


def test_cross_check_bruteforce_vs_cpsat():
    rng = random.Random(20261202)
    checked = 0
    for _ in range(120):
        candidates, targets, budget = _random_instance(rng)
        if not candidates:
            continue
        ref = lineup.brute_force(candidates, targets, budget)
        got = solver.solve(candidates, targets, budget)

        assert got.objective == ref.objective, (
            f"目标不一致: cp-sat={got.objective} brute={ref.objective}\n"
            f"targets={dict(targets.active)} budget={budget}\n"
            f"candidates={[(c.name, c.majors, c.minors, c.on_field) for c in candidates]}\n"
            f"cp-sat plan={got}\nbrute plan={ref}"
        )
        problems = lineup.verify_plan(candidates, got, targets, budget)
        assert not problems, f"CP-SAT 方案违反约束: {problems}\n{got}"
        checked += 1
    assert checked > 100


def test_cross_check_keeps_all_target_layers_when_solvable():
    """只要缺口为 0，就必须真的每条目标都够。"""
    rng = random.Random(7)
    for _ in range(60):
        candidates, targets, budget = _random_instance(rng)
        if not candidates:
            continue
        plan = solver.solve(candidates, targets, budget)
        if not plan.ok:
            continue
        for name, want in targets.active.items():
            assert plan.counts.get(name, 0) >= want, (name, want, plan.counts)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
    print("\n全部通过" if not failures else f"\n{failures} 个失败")
    raise SystemExit(1 if failures else 0)
