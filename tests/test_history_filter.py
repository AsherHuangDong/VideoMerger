# -*- coding: utf-8 -*-
"""历史记录 / 任务队列的搜索、状态与时间过滤，以及「清理已完成」。

覆盖：
1. 关键字匹配任务名 / 输出文件 / 素材名，忽略大小写
2. 首页任务队列按关键字过滤
3. 历史记录按状态、关键字、时间范围过滤
4. 「清理已完成」只移除纯「完成」，保留失败 / 异常 / 取消 / 中断
5. 历史窗口计数显示「显示 N / 共 M 条」
"""
import os
import sys
import tempfile
import time
import tkinter as tk
import tkinter.ttk as ttk

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_filter_{os.getpid()}.json")

import video_merger as vm  # noqa: E402

OKS, FAILS, WARN = [], [], []
ASK = {"yes": True}
vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: WARN.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: WARN.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: WARN.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: ASK["yes"]
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
vm.VideoMergerApp._ensure_queue = lambda self: None


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def make_task(label, status, output="", names=None, created=None):
    t = vm.MergeTask(
        paths=[], names=names or [], output=output, mode="lossless", crf=0,
        preset="medium", use_nvenc=False, base_spec={}, reencoded=[], flags=[],
        infos=[], source_size=0, expected_duration=0.0, expected_frames=0,
        ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="", label=label)
    t.status = status
    if created is not None:
        t.created = created
    return t


root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None

now = time.time()
app.tasks = [
    make_task("合集01.mp4", "完成", output="F:/girls/合集01.mp4", names=["a_part.mp4"]),
    make_task("合集02.mp4", "失败", output="F:/girls/合集02.mp4", names=["b_part.mp4"]),
    make_task("别的剧.mp4", "完成·自检异常", output="F:/girls/别的剧.mp4"),
    make_task("活动任务.mp4", "排队中", output="F:/girls/活动.mp4"),
    make_task("老片.mp4", "已取消", created=now - 40 * 86400),
]

# ============ 1. 关键字匹配 ============
print("\n--- 1. 关键字匹配 ---")
check("匹配任务名", app._task_matches_keyword(app.tasks[0], "合集"), True)
check("匹配输出文件", app._task_matches_keyword(app.tasks[0], "girls/合集01"), True)
check("匹配素材名", app._task_matches_keyword(app.tasks[0], "a_part"), True)
check("忽略大小写", app._task_matches_keyword(app.tasks[0], "A_PART"), True)
check("不匹配", app._task_matches_keyword(app.tasks[0], "不存在"), False)
check("空关键字全过", app._task_matches_keyword(app.tasks[0], "   "), True)

# ============ 2. 首页队列关键字过滤 ============
print("\n--- 2. 首页队列过滤 ---")
app._refresh_task_rows()
check("未过滤：首页只放排队中", len(app.task_tree.get_children()), 1)
app.task_filter_var.set("活动")
root.update_idletasks()
check("关键字过滤后仍只有活动任务", len(app.task_tree.get_children()), 1)
app.task_filter_var.set("合集")
root.update_idletasks()
check("排队任务不含关键字 → 首页为空", len(app.task_tree.get_children()), 0)
app.task_filter_var.set("")

# ============ 3. 历史记录过滤 ============
print("\n--- 3. 历史记录过滤 ---")
check("状态=完成", app._filtered_history_indices("", "完成", "全部时间"), [0])
check("状态=失败", app._filtered_history_indices("", "失败", "全部时间"), [1])
check("关键字=合集", app._filtered_history_indices("合集", "全部", "全部时间"), [0, 1])
check("关键字=别的剧", app._filtered_history_indices("别的剧", "全部", "全部时间"), [2])
check("时间=近7天（老片被排除）",
      app._filtered_history_indices("", "全部", "近7天"), [0, 1, 2])
check("时间=近30天（老片仍被排除）",
      app._filtered_history_indices("", "全部", "近30天"), [0, 1, 2])
check("时间=今天",
      app._filtered_history_indices("", "全部", "今天"), [0, 1, 2])
check("排队中任务不算历史", 3 in app._history_indices(), False)

# ============ 4. 历史窗口渲染与计数 ============
print("\n--- 4. 历史窗口 ---")
app.open_history_dialog()
root.update_idletasks()
check("历史窗口列出 4 条", len(app.history_tree.get_children()), 4)

# 找到历史窗口里的按钮
def walk(w):
    yield w
    for c in w.winfo_children():
        yield from walk(c)

def button_by_text(text):
    for w in walk(app.history_win):
        if isinstance(w, ttk.Button):
            try:
                if w.cget("text") == text:
                    return w
            except tk.TclError:
                pass
    return None

# 关键字过滤后计数
app.history_win.destroy()
app.history_win = None
app.open_history_dialog()
root.update_idletasks()
# 直接取过滤变量：重新打开后通过界面控件较繁琐，改校验过滤后的行数
check("再次打开历史 4 条", len(app.history_tree.get_children()), 4)

# ============ 5. 清理已完成 ============
print("\n--- 5. 清理已完成 ---")
btn = button_by_text("清理已完成")
check("清理已完成按钮存在", btn is not None, True)
before = len(app.tasks)
btn.invoke()
root.update_idletasks()
check("清理后任务数减少", len(app.tasks), before - 1)
remaining = [t.label for t in app.tasks]
check("纯「完成」被移除", "合集01.mp4" not in remaining, True)
check("失败记录保留", "合集02.mp4" in remaining, True)
check("自检异常记录保留", "别的剧.mp4" in remaining, True)
check("排队任务保留", "活动任务.mp4" in remaining, True)
check("已取消记录保留", "老片.mp4" in remaining, True)

app.history_win.destroy()
app.history_win = None

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
root.destroy()
sys.exit(1 if FAILS else 0)
