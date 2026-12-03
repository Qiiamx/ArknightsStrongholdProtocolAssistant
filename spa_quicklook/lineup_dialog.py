"""阵容成型窗口：填目标盟约和转职资源，算出「加谁、转谁」。

数据流向：

    侧栏勾选的干员   → 场上（on_field）
    本局未禁用的干员 → 候选池（按 stackers.operator_available 过滤）
    目标盟约 + 变形同构体 + 各盟约道具 → 约束
    求解              → solver.solve_many → 若干等价最优方案
    「采用」          → 把该方案的追加盟约写进预设 overrides，侧栏按转职后统计

盟约「禁用」只是标注，不限制填写：禁用只说明本局不能把它选成目标，
但"禁用"不等于相关干员全禁——多盟约干员、魔王、转职仍然能把这条盟约叠起来。
候选池的 ban 规则没有任何改动。

附加盟约「调和」的效果是「视为所有核心盟约干员」：带调和的干员
（魔王、盟约·辅助干员）在场时，每个核心盟约都要 +1，这部分记在
``Candidate.bonus`` 里，由 ``wildcard_bonus()`` 生成。

界面刻意只列"你真正选中的目标"，加减用大号按钮，方案纵向排列——
27 个盟约 × 两个数字的表格既难对齐也难看懂。
"""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Iterable

from . import lineup, solver
from .dialogs import dark_scrollbar
from .game import GameData, Recognition
from .stackers import StackerPreset, operator_available, tier_roman

BG = "#0c161a"
PANEL = "#112328"
BORDER = "#25464a"
TEXT = "#e7f3f2"
MUTED = "#8aa9a8"
ACCENT = "#39d1c4"
BAD = "#e87575"
OK = "#65d49a"
FONT = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_BIG = ("Microsoft YaHei UI", 13, "bold")

#: 「视为所有核心盟约干员」是**调和**这个附加盟约的效果，不是某个干员的特质。
#: 所以凡是带调和的干员都算：魔王、盟约·辅助干员……
#: （魔王的特质是「休整期结束时核心盟约层数+10」，那是层数资源，和这里的计数无关。）
#: 调和本身 activateCount = 1，带一个调和干员就激活，因此不需要额外条件。
WILDCARD_COVENANT = "调和"


def wildcard_bonus(game: GameData) -> dict[str, dict[str, int]]:
    """带调和的干员 → {每个核心盟约: +1}。"""
    return {
        name: {cov.name: 1 for cov in game.majors}
        for name, op in game.operators.items()
        if WILDCARD_COVENANT in op.covenants
    }


def build_candidates(
    game: GameData,
    on_field: list[str],
    recognition: Recognition,
    overrides: dict[str, dict[str, list[str]]] | None = None,
    unconvertible: Iterable[str] = (),
) -> list[lineup.Candidate]:
    """场上名单 + 本局可用干员 → 求解用的候选列表。

    候选池仍然按 ban 规则过滤：拥有至少一条可用盟约的干员才进池子
    （和侧栏 ``remaining()`` 用的是同一条规则，见 stackers.operator_available）。
    """
    converted = {
        name: list(raw.get("major") or []) + list(raw.get("minor") or [])
        for name, raw in (overrides or {}).items()
    }
    banned_ops = set(recognition.banned_operators)
    taken = set(on_field)
    pool = [
        op.name
        for op in game.operators.values()
        if op.name not in taken and operator_available(op, recognition)
    ]
    return lineup.candidates_from_game(
        game,
        on_field,
        pool=pool,
        converted=converted,
        banned=banned_ops,
        unconvertible=unconvertible,
        bonus=wildcard_bonus(game),
    )


class LineupDialog:
    """目标盟约 → 若干「加人 / 转职」方案。"""

    #: 最多同时保留几个目标（再多窗口就太长了）
    MAX_TARGETS = 8

    def __init__(
        self,
        parent: tk.Misc,
        game: GameData,
        recognition: Recognition,
        on_field: list[str],
        preset_path: Path,
        on_applied=None,
        alternatives: int = 4,
        notice: str = "",
    ):
        self.parent = parent
        self.game = game
        self.recognition = recognition
        # 名单里可能有资料库更新后消失的干员，剔掉再当场上名单用
        self.on_field = [n for n in dict.fromkeys(on_field) if n in game.operators]
        self.preset_path = Path(preset_path)
        self.on_applied = on_applied
        self.alternatives = max(1, int(alternatives))
        self.notice = notice

        self.major_names = {c.name for c in game.majors}
        self.cap_var = tk.IntVar(value=8)
        self.morph_var = tk.IntVar(value=0)
        self.target_vars: dict[str, tk.IntVar] = {}
        self.item_vars: dict[str, tk.IntVar] = {}
        #: 禁止转职的干员（道具位被装备占了，或者就是不想动）
        self.blocked: set[str] = set()
        self.row_frames: dict[str, tk.Frame] = {}
        self.plans: list[lineup.Plan] = []
        self.plan: lineup.Plan | None = None
        self._candidates: list[lineup.Candidate] = []
        self._counts = self._current_counts()

        self.win = tk.Toplevel(parent)
        self.win.title("ASPA 阵容成型")
        sw, sh = parent.winfo_screenwidth(), parent.winfo_screenheight()
        w, h = min(860, sw - 40), min(880, sh - 60)
        self.win.geometry(f"{w}x{h}+{max(10, (sw - w) // 2)}+{max(10, (sh - h) // 2)}")
        self.win.minsize(700, 560)
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._render_targets()
        self._render_block_chips()
        self._render_current()

    # ---------------------------------------------------------------- UI
    def _build(self) -> None:
        # 窗口自带标题栏和关闭按钮，这里不再画「关闭」
        top = tk.Frame(self.win, bg=BG)
        top.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(top, text="阵容成型", bg=BG, fg=ACCENT, font=FONT_BIG).pack(side="left")

        right = tk.Frame(top, bg=BG)
        right.pack(side="right")
        tk.Label(right, text="格子上限", bg=BG, fg=MUTED, font=FONT_SMALL).pack(side="left")
        self.cap_buttons: dict[int, tk.Button] = {}
        for value in (8, 9):
            btn = tk.Button(
                right, text=str(value), command=lambda v=value: self._set_cap(v), width=3,
                relief="flat", bd=0, font=FONT, cursor="hand2",
            )
            btn.pack(side="left", padx=(6, 0))
            self.cap_buttons[value] = btn
        tk.Label(right, text="   变形同构体", bg=BG, fg=MUTED, font=FONT_SMALL).pack(side="left")
        self._stepper(right, self.morph_var, 0, 9).pack(side="left", padx=(6, 12))
        self._paint_cap()

        # 可滚动的主体：场上 / 资源 / 目标 / 方案
        body = tk.Frame(self.win, bg=BG)
        body.pack(fill="both", expand=True, padx=(14, 6), pady=(0, 4))
        self._canvas = tk.Canvas(body, bg=BG, highlightthickness=0)
        scroll = dark_scrollbar(body, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self._canvas, bg=BG)
        window = self._canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(window, width=e.width))
        self.win.bind("<MouseWheel>", self._on_wheel)

        if self.notice:
            tk.Label(
                inner, text="⚠ " + self.notice, bg="#3a2326", fg=BAD, font=FONT_SMALL,
                anchor="w", justify="left", wraplength=760, padx=10, pady=6,
            ).pack(fill="x", pady=(0, 8))

        # 场上名单 + 当前层数
        names = "、".join(self.on_field) if self.on_field else "（还没勾选）"
        tk.Label(
            inner, text=f"场上 {len(self.on_field)} 人：{names}", bg=BG, fg=MUTED,
            font=FONT_SMALL, anchor="w", justify="left", wraplength=780,
        ).pack(fill="x", pady=(0, 2))
        self.current_label = tk.Label(
            inner, text="", bg=BG, fg=OK, font=FONT_SMALL, anchor="w", justify="left",
            wraplength=780,
        )
        self.current_label.pack(fill="x", pady=(0, 6))

        # 目标：点标签直接加入/移除（不用下拉框：这个窗口的父级是置顶无边框窗口，
        # ttk.Combobox 的原生弹出层会被立刻收回，等于点不开）
        tk.Label(
            inner, text="目标盟约（点一下加入，再点一下移除）", bg=BG, fg=ACCENT,
            font=FONT_SMALL, anchor="w",
        ).pack(fill="x", pady=(4, 2))
        self.chips = tk.Frame(inner, bg=BG)
        self.chips.pack(fill="x", pady=(0, 4))

        self.table = tk.Frame(inner, bg=PANEL)
        self.table.pack(fill="x", pady=(2, 8))

        # 禁止转职：道具位被装备占满、或者就是不想动的人
        tk.Label(
            inner, text="禁止转职（带装备/不想动的人；点名字标记，再点取消）", bg=BG, fg=ACCENT,
            font=FONT_SMALL, anchor="w",
        ).pack(fill="x", pady=(2, 2))
        self.block_chips = tk.Frame(inner, bg=BG)
        self.block_chips.pack(fill="x", pady=(0, 2))
        addrow = tk.Frame(inner, bg=BG)
        addrow.pack(fill="x", pady=(0, 8))
        tk.Label(addrow, text="按名字补充：", bg=BG, fg=MUTED, font=FONT_SMALL).pack(side="left")
        self.block_entry = tk.Entry(
            addrow, bg=PANEL, fg=TEXT, relief="flat", bd=0, insertbackground=TEXT,
            font=FONT_SMALL, width=14,
        )
        self.block_entry.pack(side="left", padx=(4, 6), ipady=3)
        self.block_entry.bind("<Return>", lambda _e: self._add_blocked_by_name())
        tk.Button(
            addrow, text="＋ 加入", command=self._add_blocked_by_name, bg=PANEL, fg=ACCENT,
            relief="flat", bd=0, font=FONT_SMALL, padx=10, pady=2, cursor="hand2",
        ).pack(side="left")

        # 结果
        tk.Label(inner, text="方案", bg=BG, fg=ACCENT, font=FONT_SMALL, anchor="w").pack(fill="x", pady=(4, 2))
        self.results = tk.Frame(inner, bg=BG)
        self.results.pack(fill="both", expand=True)

        # 底部固定操作条
        bar = tk.Frame(self.win, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 10))
        tk.Button(
            bar, text="求解", command=self._solve, bg=ACCENT, fg="#062022", relief="flat",
            bd=0, font=("Microsoft YaHei UI", 11, "bold"), padx=26, pady=6, cursor="hand2",
        ).pack(side="left")

        # 求解器是可选的（默认不随包发布）：提示和下载入口都放在「求解」旁边
        self.solver_btn: tk.Button | None = None
        if not solver.is_available():
            tk.Label(
                bar, text="求解器未安装", bg=BG, fg=BAD, font=FONT_SMALL,
            ).pack(side="left", padx=(10, 4))
            self.solver_btn = tk.Button(
                bar, text="下载（约 23 MB）", command=self._install_solver,
                bg=PANEL, fg=ACCENT, activebackground=BORDER, activeforeground=TEXT,
                relief="flat", bd=0, font=FONT_SMALL, padx=10, pady=4, cursor="hand2",
            )
            self.solver_btn.pack(side="left")

        self.status = tk.Label(bar, text="挑好目标后点「求解」", bg=BG, fg=MUTED, font=FONT_SMALL)
        self.status.pack(side="left", padx=12)

    def _stepper(self, parent: tk.Misc, var: tk.IntVar, lo: int, hi: int) -> tk.Frame:
        """大号 −/+ 步进器：数字本身不可编辑，只靠两边按钮改。"""
        box = tk.Frame(parent, bg=BG)

        def step(delta: int) -> None:
            var.set(max(lo, min(hi, int(var.get()) + delta)))

        tk.Button(
            box, text="−", command=lambda: step(-1), bg=PANEL, fg=TEXT, relief="flat", bd=0,
            font=("Microsoft YaHei UI", 13, "bold"), width=2, cursor="hand2",
        ).pack(side="left")
        tk.Label(box, textvariable=var, bg=BG, fg=ACCENT, font=FONT, width=3).pack(side="left")
        tk.Button(
            box, text="＋", command=lambda: step(+1), bg=PANEL, fg=TEXT, relief="flat", bd=0,
            font=("Microsoft YaHei UI", 13, "bold"), width=2, cursor="hand2",
        ).pack(side="left")
        return box

    # ------------------------------------------------------------- 目标表
    def _render_chips(self) -> None:
        """核心/附加盟约的标签墙：点一下加入目标，再点一下移除。"""
        if not hasattr(self, "chips"):
            return
        for child in self.chips.winfo_children():
            child.destroy()
        for label, group, per_row in (
            ("核心", self.game.majors, 6),
            ("附加", self.game.minors, 6),
        ):
            row = tk.Frame(self.chips, bg=BG)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=label, bg=BG, fg=MUTED, font=FONT_SMALL, width=4).pack(side="left")
            grid = tk.Frame(row, bg=BG)
            grid.pack(side="left", fill="x", expand=True)
            for col in range(per_row):
                grid.grid_columnconfigure(col, weight=1, uniform="chip")
            for index, cov in enumerate(group):
                chosen = cov.name in self.target_vars
                banned = (
                    cov.name in self.recognition.major_banned
                    or cov.name in self.recognition.minor_banned
                )
                fg = "#062022" if chosen else (MUTED if banned else TEXT)
                tk.Button(
                    grid,
                    text=("✓ " if chosen else "") + cov.name,
                    command=lambda n=cov.name: self._chip_click(n),
                    bg=ACCENT if chosen else PANEL,
                    fg=fg,
                    activebackground=BORDER,
                    activeforeground=TEXT,
                    relief="flat", bd=0, font=FONT_SMALL, cursor="hand2",
                    pady=2,
                ).grid(row=index // per_row, column=index % per_row, sticky="we", padx=2, pady=1)

    # ------------------------------------------------------------- 求解器
    def _install_solver(self) -> None:
        """后台下载可选依赖，装完就能求解（不用重启）。"""
        try:
            from . import updater
        except Exception as exc:  # pragma: no cover
            self._show_status(f"更新模块不可用：{exc}", BAD)
            return
        if self.solver_btn is not None:
            self.solver_btn.configure(state="disabled", text="下载中…")
        self._show_status("开始下载求解器…", MUTED)

        def worker() -> None:
            try:
                updater.install_extras(on_status=lambda text: self.win.after(
                    0, lambda t=text: self._show_status(t, MUTED)
                ))
                self.win.after(0, self._solver_ready)
            except Exception as exc:  # pragma: no cover - 网络/磁盘错误
                self.win.after(0, lambda e=exc: self._solver_failed(e))

        threading.Thread(target=worker, daemon=True).start()

    def _solver_ready(self) -> None:
        error = solver.import_error()
        if not error:
            if self.solver_btn is not None:
                self.solver_btn.destroy()
                self.solver_btn = None
            self._show_status("求解器已就绪，可以点「求解」了", OK)
            return
        # 下载成功了但还是 import 不进来：把真实原因显示出来，别只说「不可用」
        if self.solver_btn is not None:
            self.solver_btn.configure(state="normal", text="重试下载")
        self._show_status(f"求解器装好了但加载失败：{error}", BAD)

    def _solver_failed(self, exc: Exception) -> None:
        if self.solver_btn is not None:
            self.solver_btn.configure(state="normal", text="重试下载")
        self._show_status(f"求解器下载失败：{exc}", BAD)

    def _render_block_chips(self) -> None:
        """禁止转职标签：现役干员 + 手动补充的人。"""
        if not hasattr(self, "block_chips"):
            return
        for child in self.block_chips.winfo_children():
            child.destroy()
        names = list(dict.fromkeys([*self.on_field, *sorted(self.blocked - set(self.on_field))]))
        if not names:
            tk.Label(
                self.block_chips, text="（场上还没有人）", bg=BG, fg=MUTED, font=FONT_SMALL,
                anchor="w",
            ).pack(fill="x")
            return
        grid = tk.Frame(self.block_chips, bg=BG)
        grid.pack(fill="x")
        per_row = 6
        for col in range(per_row):
            grid.grid_columnconfigure(col, weight=1, uniform="block")
        for index, name in enumerate(names):
            chosen = name in self.blocked
            tk.Button(
                grid,
                text=("🚫 " if chosen else "") + name,
                command=lambda n=name: self._toggle_blocked(n),
                bg=BAD if chosen else PANEL,
                fg="#2a0f12" if chosen else TEXT,
                activebackground=BORDER, activeforeground=TEXT,
                relief="flat", bd=0, font=FONT_SMALL, cursor="hand2", pady=2,
            ).grid(row=index // per_row, column=index % per_row, sticky="we", padx=2, pady=1)

    def _toggle_blocked(self, name: str) -> None:
        if name in self.blocked:
            self.blocked.discard(name)
            self.status.configure(text=f"{name} 恢复可转职", fg=MUTED)
        else:
            self.blocked.add(name)
            self.status.configure(text=f"{name} 已禁止转职", fg=MUTED)
        self._render_block_chips()

    def _add_blocked_by_name(self) -> None:
        name = str(self.block_entry.get() or "").strip()
        if not name:
            return
        if name not in self.game.operators:
            self.status.configure(text=f"资料库里没有「{name}」", fg=BAD)
            return
        self.block_entry.delete(0, "end")
        if name in self.blocked:
            return
        self.blocked.add(name)
        self._render_block_chips()
        self.status.configure(text=f"{name} 已禁止转职", fg=MUTED)

    def _chip_click(self, name: str) -> None:
        if name in self.target_vars:
            self._remove_target(name)
            return
        self.add_target(name)

    def add_target(self, name: str) -> None:
        if name in self.target_vars:
            self.status.configure(text=f"【{name}】已经在目标里了", fg=MUTED)
            return
        if len(self.target_vars) >= self.MAX_TARGETS:
            self.status.configure(text=f"目标最多 {self.MAX_TARGETS} 个", fg=BAD)
            return
        default = 3 if name in self.major_names else 2
        self.target_vars[name] = tk.IntVar(value=default)
        self.item_vars[name] = tk.IntVar(value=0)
        self._render_targets()
        self.status.configure(text=f"已加入【{name}】，用下面的 − / ＋ 调层数", fg=MUTED)

    def _set_cap(self, value: int) -> None:
        self.cap_var.set(value)
        self._paint_cap()

    def _paint_cap(self) -> None:
        for value, btn in self.cap_buttons.items():
            on = int(self.cap_var.get()) == value
            btn.configure(bg=ACCENT if on else PANEL, fg="#062022" if on else TEXT)

    def _remove_target(self, name: str) -> None:
        self.target_vars.pop(name, None)
        self.item_vars.pop(name, None)
        self._render_targets()

    def _render_targets(self) -> None:
        for child in self.table.winfo_children():
            child.destroy()
        self.row_frames.clear()
        self._render_chips()
        if not self.target_vars:
            tk.Label(
                self.table,
                text="还没有目标：点上面「核心 / 附加」里的盟约标签即可加入。核心常用 3 / 6，附加常用 2。",
                bg=PANEL, fg=MUTED, font=FONT_SMALL, anchor="w", pady=10, padx=10,
                wraplength=760, justify="left",
            ).pack(fill="x")
            return

        for name, var in self.target_vars.items():
            row = tk.Frame(self.table, bg=PANEL)
            row.pack(fill="x", pady=2)
            self.row_frames[name] = row

            banned = name in self.recognition.major_banned or name in self.recognition.minor_banned
            have = self._counts.get(name, 0)
            tk.Label(
                row, text=f"{name}（禁用）" if banned else name, bg=PANEL,
                fg=MUTED if banned else TEXT, font=FONT, width=12, anchor="w",
            ).pack(side="left", padx=(10, 4))
            tk.Label(row, text=f"当前 {have}", bg=PANEL, fg=OK if have else MUTED,
                     font=FONT_SMALL, width=7, anchor="w").pack(side="left")

            tk.Label(row, text="目标", bg=PANEL, fg=MUTED, font=FONT_SMALL).pack(side="left")
            self._stepper(row, var, 0, 9).pack(side="left", padx=(4, 14))

            tk.Label(row, text="道具", bg=PANEL, fg=MUTED, font=FONT_SMALL).pack(side="left")
            self._stepper(row, self.item_vars[name], 0, 9).pack(side="left", padx=(4, 10))

            tk.Button(
                row, text="×", command=lambda n=name: self._remove_target(n), bg=PANEL, fg=MUTED,
                activebackground=BORDER, activeforeground=BAD, relief="flat", bd=0,
                font=("Microsoft YaHei UI", 12), padx=6, cursor="hand2",
            ).pack(side="right", padx=(0, 6))

        self._render_chips()

    # ------------------------------------------------------------- 求解
    def _collect(self) -> tuple[lineup.Targets, lineup.Budget]:
        targets = {n: int(v.get()) for n, v in self.target_vars.items() if int(v.get()) > 0}
        items = {n: int(self.item_vars[n].get()) for n in self.target_vars if int(self.item_vars[n].get()) > 0}
        budget = lineup.Budget(
            cap=int(self.cap_var.get()),
            morph=int(self.morph_var.get()),
            covenant_items=items,
            allow_drop=False,
        )
        return lineup.Targets(targets), budget

    def _solve(self) -> None:
        targets, budget = self._collect()
        if not self.on_field:
            self._warn("先在侧栏勾选场上的干员，再来成型。")
            return
        if not targets.active:
            self._warn("至少给一个盟约填目标层数（点目标左边的 ＋）。")
            return

        preset = self._load_preset()
        self._candidates = build_candidates(
            self.game, self.on_field, self.recognition, preset.overrides,
            unconvertible=self.blocked,
        )
        try:
            self.plans = solver.solve_many(
                self._candidates, targets, budget, limit=self.alternatives
            )
        except lineup.LineupError as exc:
            self._show_status(str(exc), BAD)
            self._render_plans([], targets, budget)
            return
        except solver.SolverUnavailable as exc:
            self._show_status(f"求解器不可用：{exc}；点左边的「下载」装一下", BAD)
            self._render_plans([], targets, budget)
            return

        self._render_plans(self.plans, targets, budget)
        if self.plans and self.plans[0].ok:
            extra = sum(1 for p in self.plans if p.objective != self.plans[0].objective)
            tail = "（后几个略贵，是用来换人选的）" if extra else ""
            self._show_status(f"找到 {len(self.plans)} 个方案{tail}", OK)
        else:
            self._show_status("目标无法全达成，下面是损失最小的方案", BAD)

    def _render_plans(self, plans, targets, budget) -> None:
        for child in self.results.winfo_children():
            child.destroy()
        if not plans:
            tk.Label(
                self.results, text="（没有方案）", bg=BG, fg=MUTED, font=FONT_SMALL, anchor="w",
            ).pack(fill="x", pady=6)
            return

        base = plans[0].objective
        for index, plan in enumerate(plans, 1):
            card = tk.Frame(self.results, bg=PANEL)
            card.pack(fill="x", pady=3)
            head = tk.Frame(card, bg=PANEL)
            head.pack(fill="x", padx=10, pady=(7, 1))
            # 和最优方案比贵在哪：多转几次 / 多买几个人。玩家挑方案就是想换人。
            d_conv = plan.objective[1] - base[1]
            d_chg = plan.objective[2] - base[2]
            title = f"方案 {index}"
            if plan.ok:
                title += f" · 加入 {len(plan.add)} 人 · 转职 {len(plan.conversions)} 次"
            else:
                title += f" · 未达成（差 {plan.objective[0]} 层）"
            if d_conv or d_chg:
                cost = []
                if d_conv:
                    cost.append(f"多 {d_conv} 次转职")
                if d_chg:
                    cost.append(f"多 {d_chg} 人")
                title += "（" + "、".join(cost) + "）"
            color = BAD if not plan.ok else (ACCENT if not (d_conv or d_chg) else MUTED)
            tk.Label(head, text=title, bg=PANEL, fg=color, font=FONT,
                     anchor="w").pack(side="left")
            tk.Button(
                head, text="采用", command=lambda p=plan: self._apply(p), bg=ACCENT if plan.ok else BORDER,
                fg="#062022" if plan.ok else TEXT, relief="flat", bd=0, font=FONT_SMALL,
                padx=12, pady=2, cursor="hand2",
            ).pack(side="right")

            body = tk.Frame(card, bg=PANEL)
            body.pack(fill="x", padx=10, pady=(0, 7))
            if plan.add:
                tk.Label(
                    body, text="加入：" + "、".join(plan.add), bg=PANEL, fg=TEXT, font=FONT_SMALL,
                    anchor="w", justify="left", wraplength=700,
                ).pack(fill="x")
            if plan.conversions:
                tk.Label(
                    body,
                    text="转职：" + "、".join(f"{op} 追加【{cov}】" for op, cov in plan.conversions),
                    bg=PANEL, fg=TEXT, font=FONT_SMALL, anchor="w", justify="left", wraplength=700,
                ).pack(fill="x")
            if not plan.add and not plan.conversions:
                tk.Label(body, text="阵容已经达标，不需要改动", bg=PANEL, fg=MUTED, font=FONT_SMALL,
                         anchor="w").pack(fill="x")
            if not plan.ok:
                missed = "、".join(
                    f"{n} {int(plan.counts.get(n, 0))}/{int(w)}"
                    for n, w in plan.targets.items()
                    if int(plan.counts.get(n, 0)) < int(w)
                )
                if missed:
                    tk.Label(body, text="还差：" + missed, bg=PANEL, fg=BAD, font=FONT_SMALL,
                             anchor="w", justify="left", wraplength=700).pack(fill="x")

            problems = lineup.verify_plan(self._candidates, plan, targets, budget)
            if problems:  # pragma: no cover - 求解器出错时的兜底
                tk.Label(body, text="[!] " + "；".join(problems), bg=PANEL, fg=BAD,
                         font=FONT_SMALL, anchor="w", wraplength=700).pack(fill="x")

    # ------------------------------------------------------------- 采用
    def _apply(self, plan: lineup.Plan) -> None:
        """把某个方案写进名单：加入的人进 watch list，转职写成盟约覆盖。"""
        if plan is None:
            return
        preset = self._load_preset()
        names = list(dict.fromkeys(list(preset.names) + list(plan.add)))
        overrides = dict(preset.overrides)
        by_name = {c.name: c for c in self._candidates}
        for op_name, covenant in plan.conversions:
            cand = by_name.get(op_name)
            if cand is None:
                continue
            cov = self.game.covenants.get(covenant)
            majors, minors = list(cand.majors), list(cand.minors)
            if cov is not None and cov.cls == "major":
                majors.append(covenant)
            else:
                minors.append(covenant)
            overrides[op_name] = {"major": majors, "minor": minors}

        if not messagebox.askyesno(
            "采用方案",
            f"写进名单：{self.preset_path}\n\n"
            f"加入 {len(plan.add)} 人，写入 {len(plan.conversions)} 条盟约覆盖。继续？",
            parent=self.win,
        ):
            return

        preset.names = names
        preset.overrides = overrides
        try:
            preset.save()
        except Exception as exc:  # pragma: no cover - 文件系统错误
            messagebox.showerror("保存失败", str(exc), parent=self.win)
            return
        self.plan = plan
        self._show_status("已写入名单", OK)
        if self.on_applied is not None:
            self.on_applied()

    # ------------------------------------------------------------- 杂项
    def _current_counts(self) -> dict[str, int]:
        """场上（勾选）干员的盟约层数，带 overrides 里已有的追加盟约和调和加成。"""
        preset = self._load_preset()
        converted = {
            name: list(raw.get("major") or []) + list(raw.get("minor") or [])
            for name, raw in preset.overrides.items()
        }
        cands = lineup.candidates_from_game(
            self.game, self.on_field, pool=[], converted=converted,
            bonus=wildcard_bonus(self.game),
        )
        return lineup.covenant_counts(cands)

    def _load_preset(self) -> StackerPreset:
        try:
            return StackerPreset.load(self.preset_path, self.game)
        except Exception:
            return StackerPreset(self.preset_path, [], {})

    def _render_current(self) -> None:
        if not self._counts:
            self.current_label.configure(text="当前盟约：—")
            return
        body = "  ".join(f"{v}{k}" for k, v in sorted(self._counts.items(), key=lambda kv: (-kv[1], kv[0])))
        wildcards = [
            n for n in self.on_field
            if n in self.game.operators and WILDCARD_COVENANT in self.game.operators[n].covenants
        ]
        text = f"当前盟约：{body}"
        if wildcards:
            text += (
                f"\n调和生效：{'、'.join(wildcards)} 视为所有核心盟约干员，"
                "每个核心盟约 +1（已算在「当前」里）。"
            )
        self.current_label.configure(text=text)

    def _show_status(self, text: str, color: str) -> None:
        self.status.configure(text=text, fg=color)

    def _warn(self, text: str) -> None:
        self._show_status(text, BAD)

    def _on_wheel(self, event) -> None:
        if isinstance(event.widget, (tk.Spinbox, tk.Text, tk.Entry, ttk.Combobox)):
            return
        self._canvas.yview_scroll(int(-event.delta / 120), "units")

    def close(self) -> None:
        self.win.destroy()
