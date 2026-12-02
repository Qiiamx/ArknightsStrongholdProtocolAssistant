"""本地预览「成型」窗口——不依赖 cv2 / OCR，直接开那个对话框。

    python preview_lineup.py

用内置资料库 + 这里写死的示例场上名单（改成你想试的人即可）。
只为了快速看界面/试求解，和正式程序里的入口是同一个 LineupDialog。
"""

from __future__ import annotations

import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from spa_quicklook import library
from spa_quicklook.game import GameData, Recognition
from spa_quicklook.lineup_dialog import LineupDialog
from spa_quicklook.stackers import StackerPreset

#: 示例场上名单：换成你想试的组合
ON_FIELD = ["锏", "凛御银灰", "初雪", "焰尾", "玛恩纳"]


def main() -> int:
    payload, info = library.active()
    game = GameData(payload=payload)
    print("资料库:", info.label)

    missing = [n for n in ON_FIELD if n not in game.operators]
    if missing:
        print("示例名单里有资料库里没有的干员:", missing, file=sys.stderr)
        return 1

    preset = Path(tempfile.mkdtemp()) / "presets.json"
    StackerPreset(preset, list(ON_FIELD), {}).save(preset)

    root = tk.Tk()
    root.withdraw()  # 只留对话框
    # 不截图时没有禁用的盟约，这里给一个"全部可用"的识别结果
    dlg = LineupDialog(root, game, Recognition(), ON_FIELD, preset)
    # 预填一个示例目标并直接求解，省得每次手点
    for name, level in (("谢拉格", 6), ("卡西米尔", 3)):
        dlg.add_target(name)
        dlg.target_vars[name].set(level)
    dlg.item_vars["谢拉格"].set(1)
    dlg.morph_var.set(1)
    dlg._solve()
    # 自动化冒烟用：设了 ASPA_PREVIEW_AUTOCLOSE=毫秒 就自动关闭
    if os.environ.get("ASPA_PREVIEW_AUTOCLOSE"):
        root.after(int(os.environ["ASPA_PREVIEW_AUTOCLOSE"]), root.destroy)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
