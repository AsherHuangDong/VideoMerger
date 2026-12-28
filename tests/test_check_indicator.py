# -*- coding: utf-8 -*-
"""评审回执：勾选框选中态可读性。

clam 主题默认选中态画叉号，易被误读为关闭；这里改用自绘图片 element。
断言：
1. TCheckbutton layout 挂载了自绘 indicator element（check.ind.*）。
2. 未选 / 选中两张图片均已生成并挂到实例（防 GC）。
3. 切换深色主题后重建 indicator，element 序号递增且不报错。
"""
import os
import sys
import tempfile
import tkinter as tk
import tkinter.ttk as ttk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_chk_{os.getpid()}.json")

import video_merger as vm  # noqa: E402

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
vm.VideoMergerApp._ensure_queue = lambda self: None

root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None

style = ttk.Style()
layout = style.layout("TCheckbutton")
el_name = str(layout[0][0])

check("挂载自绘 indicator element", el_name.startswith("check.ind."), True)
check("未选/选中图片均已生成",
      isinstance(app._check_imgs[0], tk.PhotoImage)
      and isinstance(app._check_imgs[1], tk.PhotoImage), True)

# 切换深色主题：重建 indicator 不应报 Duplicate element
app.theme_var.set("dark")
app._apply_theme()
root.update_idletasks()
layout2 = style.layout("TCheckbutton")
el2 = str(layout2[0][0])
check("深色主题重建 indicator 元素", el2.startswith("check.ind."), True)
check("element 序号全局递增", vm._CHECK_EL_COUNTER >= 2, True)

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
sys.exit(1 if FAILS else 0)
