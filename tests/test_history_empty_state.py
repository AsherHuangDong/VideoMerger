# -*- coding: utf-8 -*-
"""评审 F7/F9：历史空态与批量按钮置灰、合并模式回显。

1. 历史 0 条：「清理已完成 / 清空历史」置灰，空态给出引导文案。
2. 有记录后：批量按钮恢复可用。
3. 切换合并模式时，「开始合并」旁回显当前模式与一句取舍说明。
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
    tempfile.gettempdir(), f"vm_tasks_empty_{os.getpid()}.json")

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


def make(label, status):
    t = vm.MergeTask(
        paths=[], names=[], output="", mode="lossless", crf=0,
        preset="medium", use_nvenc=False, base_spec={}, reencoded=[], flags=[],
        infos=[], source_size=0, expected_duration=0.0, expected_frames=0,
        ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="", label=label)
    t.status = status
    return t


root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None


def walk(w):
    yield w
    for c in w.winfo_children():
        yield from walk(c)


def btn(text):
    for w in walk(app.history_win):
        if isinstance(w, ttk.Button) and w.cget("text") == text:
            return w
    return None


# ============ 1. 空历史：批量按钮置灰 + 空态文案 ============
app.tasks = []
app.open_history_dialog()
root.update_idletasks()
check("空历史时清空历史置灰", str(btn("清空历史").cget("state")), "disabled")
check("空历史时清理已完成置灰", str(btn("清理已完成").cget("state")), "disabled")
check("空态引导文案", app._history_empty_lbl.cget("text"),
      "还没有历史记录，合并完成的任务会出现在这里")

# ============ 2. 有记录：批量按钮恢复 ============
app.tasks = [make("完成.mp4", "完成"), make("失败.mp4", "失败")]
app._refresh_history_rows()
root.update_idletasks()
check("有记录时清空历史可用", str(btn("清空历史").cget("state")), "normal")
check("有记录时清理已完成可用", str(btn("清理已完成").cget("state")), "normal")

# ============ 3. 合并模式回显 ============
app.mode_var.set("lossless")
app.update_mode_state()
check("零损失回显", app.mode_echo_var.get(), "当前：零损失 · 不重编码，最快")
app.mode_var.set("h264")
app.update_mode_state()
check("H264 回显", app.mode_echo_var.get(), "当前：H264 · 兼容性好")
app.mode_var.set("h265")
app.update_mode_state()
check("H265 回显", app.mode_echo_var.get(), "当前：H265 · 体积更小")
app.mode_var.set("av1")
app.update_mode_state()
check("AV1 回显", app.mode_echo_var.get(), "当前：AV1 · 更小但更慢")
app.mode_var.set("playlist")
app.update_mode_state()
check("播放列表回显", app.mode_echo_var.get(), "当前：播放列表 · 仅生成引用清单")

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
sys.exit(1 if FAILS else 0)
