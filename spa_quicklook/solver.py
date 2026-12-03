"""CP-SAT 适配层：把 lineup.py 的模型交给 OR-Tools 求解。

只做一件事——给定候选干员、目标盟约和资源预算，找出字典序最优的成型方案：

    ① 目标缺口之和最小   ② 转职次数最少   ③ 阵容变动最少   ④ 溢出层数最少

字典序相同的解往往有很多个（换一个人一样能达标），而"哪个人选更好用"只有玩家
知道，所以 ``solve_many`` 会在一组最优解里枚举若干候选：

    第一段：强制「加入的人」与之前不同——这才是玩家挑方案的主要理由；
    第二段：如果第一段凑不满，再补「同样的人、不同转职对象」的变体。

``solve`` 等价于只要第一个。ortools 体积不小（native + protobuf），因此这里
**延迟导入**：主程序照常启动，只有真正打开「成型」功能时才付这份代价。
"""

from __future__ import annotations

from typing import Sequence

from .lineup import (
    Budget,
    Candidate,
    LineupError,
    Plan,
    Targets,
    addable_covenants,
    covenant_counts,
    diagnose,
)

#: 单个实例的求解上限，正常情况下毫秒级就收敛
TIME_LIMIT_SECONDS = 10.0


class SolverUnavailable(RuntimeError):
    """没装 ortools（或导入失败）时抛出，界面据此把按钮置灰。"""


def is_available() -> bool:
    """探测 CP-SAT 是否可用（不抛异常，供界面判断）。"""
    try:
        _import_cp_model()
    except SolverUnavailable:
        return False
    return True


def import_error() -> str:
    """求解器为什么用不了（给界面显示用）；可用时返回空串。"""
    try:
        _import_cp_model()
    except SolverUnavailable as exc:
        return str(exc)
    return ""


def _import_cp_model():
    try:
        from ortools.sat.python import cp_model  # noqa: PLC0415  (延迟导入是有意为之)
    except Exception as exc:  # pragma: no cover - 取决于运行环境
        raise SolverUnavailable(f"未安装 ortools：{exc}") from exc
    return cp_model


def solve(
    candidates: Sequence[Candidate],
    targets: Targets,
    budget: Budget,
    *,
    time_limit: float = TIME_LIMIT_SECONDS,
) -> Plan:
    """求解单个成型方案（字典序最优）。"""
    return solve_many(candidates, targets, budget, limit=1, time_limit=time_limit)[0]


def solve_many(
    candidates: Sequence[Candidate],
    targets: Targets,
    budget: Budget,
    *,
    limit: int = 4,
    time_limit: float = TIME_LIMIT_SECONDS,
) -> list[Plan]:
    """求解若干个同样最优、但**人选不同**的方案。"""
    limit = max(1, int(limit))
    plans: list[Plan] = []
    seen: set[tuple[frozenset[str], frozenset[tuple[str, str]]]] = set()

    # 先出最优解；最优解不够（人选被卡死）时，逐步放宽 1~2 次转职/加人，
    # 给「略贵但换得起人」的备选——玩家挑方案看的是手上有谁，不是省那一次转职。
    for relax in (0, 1, 2):
        ctx = _prepare(candidates, targets, budget, time_limit, relax=relax)
        added = 0
        for plan in _enumerate(ctx, limit + len(seen), distinct_people=True):
            if len(plans) >= limit:
                break
            key = _key(plan)
            if key in seen:
                continue
            seen.add(key)
            plans.append(plan)
            added += 1
        if len(plans) >= limit or added == 0 and relax > 0:
            break
    return plans


def _key(plan: Plan) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    return (frozenset(plan.final), frozenset(plan.conversions))


# ---------------------------------------------------------------------------
# 建模
# ---------------------------------------------------------------------------


class _Context:
    """一次求解所需的全部句柄（模型、变量、分组、求解器）。"""

    def __init__(self, cp_model, model, solver, x, z, usable, on_field, pool, targets, budget, active):
        self.cp_model = cp_model
        self.model = model
        self.solver = solver
        self.x = x
        self.z = z
        self.usable = usable
        self.on_field = on_field
        self.pool = pool
        self.targets = targets
        self.budget = budget
        self.active = active


def _prepare(
    candidates: Sequence[Candidate],
    targets: Targets,
    budget: Budget,
    time_limit: float,
    *,
    relax: int = 0,
) -> _Context:
    cp_model = _import_cp_model()

    active = targets.active
    usable = [c for c in candidates if not c.banned]
    on_field = [c for c in usable if c.on_field]
    pool = [c for c in usable if not c.on_field]

    if not on_field and not pool:
        raise LineupError("没有可用的干员：候选池被 ban 光了，或者一个人都没勾选。")
    if not active:
        raise LineupError("还没有填目标层数。")
    if not budget.allow_drop and len(on_field) > budget.cap:
        raise LineupError(
            f"勾选了 {len(on_field)} 人，超过格子上限 {budget.cap}；"
            "请取消勾选，或把格子上限改成 9。"
        )

    model = cp_model.CpModel()
    x = {c.name: model.NewBoolVar(f"x_{i}") for i, c in enumerate(usable)}
    #: z[(干员, 盟约)] = 给该干员追加该盟约
    z: dict[tuple[str, str], object] = {}
    for cand in usable:
        if not cand.convertible or cand.capacity <= 0:
            continue
        for covenant in addable_covenants(cand, targets, budget):
            z[(cand.name, covenant)] = model.NewBoolVar(f"z_{cand.name}_{covenant}")

    # --- 硬约束 -------------------------------------------------------------
    if x:
        model.Add(sum(x.values()) <= budget.cap)
    if not budget.allow_drop:
        for cand in on_field:
            model.Add(x[cand.name] == 1)

    for cand in usable:
        mine = [z[k] for k in z if k[0] == cand.name]
        if mine:
            model.Add(sum(mine) <= cand.capacity * x[cand.name])

    if z:
        model.Add(sum(z.values()) <= budget.total_conversions)
    for covenant in active:
        keys = [k for k in z if k[1] == covenant]
        if keys:
            model.Add(sum(z[k] for k in keys) <= budget.item_budget(covenant))

    # --- 达成层数与缺口 -----------------------------------------------------
    short: dict[str, object] = {}
    over: dict[str, object] = {}
    bonus_span = sum(sum(c.bonus.values()) for c in usable if c.bonus)
    for covenant in active:
        native = [x[c.name] for c in usable if covenant in c.covenants]
        added = [z[k] for k in z if k[1] == covenant]
        bonus_terms = [c.bonus_for(covenant) * x[c.name] for c in usable if c.bonus_for(covenant)]
        span = len(usable) + len(added) + bonus_span
        total = model.NewIntVar(0, span, f"count_{covenant}")
        model.Add(total == sum(native) + sum(added) + sum(bonus_terms))

        want = targets.get(covenant)
        slack = model.NewIntVar(0, want, f"short_{covenant}")
        model.Add(slack >= want - total)
        short[covenant] = slack

        spill = model.NewIntVar(0, span, f"over_{covenant}")
        model.Add(spill >= total - want)
        over[covenant] = spill

    # --- 变动数 -------------------------------------------------------------
    add_expr = sum(x[c.name] for c in pool) if pool else 0
    drop_expr = sum(1 - x[c.name] for c in on_field) if on_field else 0
    changes = add_expr + drop_expr

    # --- 字典序：分阶段求解，每阶段把上一阶段的最优值钉住 -------------------
    stages = [
        s for s in (
            sum(targets.weight(name) * short[name] for name in active) if active else 0,
            sum(z.values()) if z else 0,
            changes,
            sum(over.values()) if over else 0,
        )
        if not isinstance(s, int)
    ]

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1  # 结果可复现
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.random_seed = 0

    for index, expr in enumerate(stages):
        model.Minimize(expr)
        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise SolverUnavailable("CP-SAT 没有找到可行解（实例异常）")
        best = int(round(solver.ObjectiveValue()))
        # 缺口（第一档）必须保持最优；后面的档位允许放宽 relax 步
        model.Add(expr == best if index == 0 else expr <= best + relax)

    return _Context(cp_model, model, solver, x, z, usable, on_field, pool, targets, budget, active)


def _enumerate(ctx: _Context, limit: int, *, distinct_people: bool) -> list[Plan]:
    """在已钉住最优目标值的模型上反复求解，每次排除上一批人选。"""
    plans: list[Plan] = []
    seen: set[tuple[frozenset[str], frozenset[tuple[str, str]]]] = set()
    variables = list(ctx.x.values()) + list(ctx.z.values())
    for _ in range(max(1, limit)):
        status = ctx.solver.Solve(ctx.model)
        if status not in (ctx.cp_model.OPTIMAL, ctx.cp_model.FEASIBLE):
            break
        plan = _extract(ctx)
        key = _key(plan)
        if key not in seen:
            seen.add(key)
            plans.append(plan)

        if distinct_people and plan.add:
            # 只排除「这批加入的人」：允许和之前的方案重叠，但不能完全一样
            chosen = [ctx.x[name] for name in plan.add]
            take = set(plan.add)
            others = [ctx.x[c.name] for c in ctx.pool if c.name not in take]
            ctx.model.Add(sum(chosen) - sum(others) <= len(chosen) - 1)
        else:
            # 排除整个指派（换转职对象也会被认作不同方案）
            trues = [v for v in variables if ctx.solver.Value(v) == 1]
            falses = [v for v in variables if ctx.solver.Value(v) == 0]
            ctx.model.Add(sum(trues) - sum(falses) <= len(trues) - 1)
    return plans


def _extract(ctx: _Context) -> Plan:
    """把当前解取成 Plan，并用纯 Python 重算一遍（与 brute_force 同口径）。"""
    solver, x, z = ctx.solver, ctx.x, ctx.z
    keep = tuple(c.name for c in ctx.on_field if solver.Value(x[c.name]) == 1)
    add = tuple(c.name for c in ctx.pool if solver.Value(x[c.name]) == 1)
    drop = tuple(c.name for c in ctx.on_field if solver.Value(x[c.name]) == 0)
    conversions = tuple(sorted((op, cov) for (op, cov), var in z.items() if solver.Value(var) == 1))

    by_name = {c.name: c for c in ctx.usable}
    final = [by_name[n] for n in keep + add]
    counts = covenant_counts(final)
    for _op, covenant in conversions:
        counts[covenant] = counts.get(covenant, 0) + 1

    shortfall: dict[str, int] = {}
    short_sum = 0
    for covenant, want in ctx.active.items():
        miss = max(0, want - counts.get(covenant, 0))
        if miss:
            shortfall[covenant] = miss
        short_sum += miss * ctx.targets.weight(covenant)
    waste = sum(max(0, counts.get(covenant, 0) - want) for covenant, want in ctx.active.items())

    objective = (short_sum, len(conversions), len(add) + len(drop), waste)
    notes = [] if objective[0] == 0 else diagnose(list(ctx.usable), ctx.targets, ctx.budget)

    return Plan(
        keep=keep,
        add=add,
        drop=drop,
        conversions=conversions,
        counts=counts,
        targets=dict(ctx.active),
        shortfall=shortfall,
        objective=objective,
        notes=tuple(notes),
    )
