# -*- coding: utf-8 -*-
"""P0-2：历史/失败任务的原因可直接回看。

覆盖：
1. 历史窗口「原因」列：失败任务显示 error，自检异常显示 verify_detail，成功任务为空
2. 「查看原因」按钮弹出完整原因；无原因时给出空提示
3. 纯函数 task_reason / short_text 的取值与截断口径
"""
import os
import sys
import tempfile
import tkinter as tk
import tkinter.ttk as ttk

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_reason_{os.getpid()}.json")

import video_merger as vm  # noqa: E402

OKS, FAILS = [], []
WARN = []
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


def make_task(label, status, error="", verify_detail=""):
    t = vm.MergeTask(
        paths=[], names=[], output="", mode="lossless", crf=0,
        preset="medium", use_nvenc=False, base_spec={}, reencoded=[], flags=[],
        infos=[], source_size=0, expected_duration=0.0, expected_frames=0,
        ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="", label=label)
    t.status = status
    t.error = error
    t.verify_detail = verify_detail
    return t


# ============ 纯函数口径 ============
print("\n--- 纯函数 ---")
t_fail = make_task("失败.mp4", "失败", error="解码失败")
t_bad = make_task("异常.mp4", "完成·自检异常", verify_detail="时长偏差 1.2 秒")
t_ok = make_task("完成.mp4", "完成")
check("task_reason 取 error", vm.task_reason(t_fail), "解码失败")
check("task_reason 缺 error 取 verify_detail", vm.task_reason(t_bad), "时长偏差 1.2 秒")
check("task_reason 无原因为空", vm.task_reason(t_ok), "")
check("短文本不截断", vm.short_text("解码失败"), "解码失败")
long = "解码失败：" + "x" * 80
check("短文本超长截断", vm.short_text(long, 20).endswith("…"), True)
check("短文本截断长度", len(vm.short_text(long, 20)), 20)

# ============ 历史窗口原因列 ============
root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None

app.tasks = [
    t_ok,
    t_fail,
    t_bad,
]
app.open_history_dialog()
root.update_idletasks()
check("历史窗口列出 3 条", len(app.history_tree.get_children()), 3)

rows = {app.history_tree.set(iid, "name"): iid for iid in app.history_tree.get_children()}
check("成功任务原因为空", app.history_tree.set(rows["完成.mp4"], "reason"), "")
check("失败任务原因显示 error",
      app.history_tree.set(rows["失败.mp4"], "reason"), "解码失败")
check("自检异常原因显示 verify_detail",
      app.history_tree.set(rows["异常.mp4"], "reason"), "时长偏差 1.2 秒")

# ============ 查看原因按钮 ============
print("\n--- 查看原因 ---")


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


btn = button_by_text("查看原因")
check("查看原因按钮存在", btn is not None, True)

app.history_tree.selection_set(rows["失败.mp4"])
WARN.clear()
btn.invoke()
root.update_idletasks()
shown = [w for w in WARN if w[0] == "info"]
check("弹出了失败原因", len(shown), 1)
check("弹窗正文是完整 error", shown[0][2], "解码失败")

# 无原因的任务：提示为空原因
app.history_tree.selection_set(rows["完成.mp4"])
WARN.clear()
btn.invoke()
root.update_idletasks()
shown = [w for w in WARN if w[0] == "info"]
check("无原因任务给出空提示", len(shown), 1)
check("空提示文案", "没有记录错误原因" in shown[0][2], True)

app.history_win.destroy()
app.history_win = None

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
root.destroy()
sys.exit(1 if FAILS else 0)
