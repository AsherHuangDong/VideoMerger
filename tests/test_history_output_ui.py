# -*- coding: utf-8 -*-
"""第六轮交互改造的回归测试。

1. 「开始合并」= 入队并立即执行，之后界面不锁，左侧列表清空交给下一批
2. 每个任务单独的输出去哪，默认跟素材放在同一个文件夹
3. 已完成 / 失败 / 取消的任务不再占首页，收进「历史记录」
4. 「加入队列」「开始队列」两个按钮已移除
5. 队列跑完不再弹模态框挡操作
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_hist_{os.getpid()}.json")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import video_merger as vm  # noqa: E402
from merge_core import MediaInfo  # noqa: E402

OKS, FAILS = [], []
WARN = []
ASK = {"yes": True}
SAVE_AS = {"path": ""}

vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: SAVE_AS["path"]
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


def fake_info(path):
    return MediaInfo(
        path=path, duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25)


root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_hist_"))
SRC = WORK / "src"
SRC.mkdir(parents=True)
OTHER = WORK / "other"
OTHER.mkdir(parents=True)


def make_video(name, folder=SRC, size=2048):
    path = folder / name
    path.write_bytes(b"\0" * size)
    return str(path)


app = vm.VideoMergerApp(root)
app.start_probe = lambda: None
app.unify_output_var.set(False)
app.mode_var.set("lossless")
app.archive_var.set(False)
app.concurrency_var.set("2")

# ============ 1. 默认输出跟着素材走 ============
print("\n--- 1. 默认输出目录 ---")
v1, v2 = make_video("合集01.mp4"), make_video("合集02.mp4")
app.paths = [v1, v2]
app.infos = {p: fake_info(p) for p in (v1, v2)}
app.probe_running = False
app.probe_pending = set()
app.output_dir_var.set(str(OTHER))
app.refresh_list()
check("未勾统一输出：默认目录 = 素材目录", app.default_output_dir(), str(SRC))
app.unify_output_var.set(True)
check("勾了统一输出：用设置里的目录", app.default_output_dir(), str(OTHER))
app.unify_output_var.set(False)
check("默认输出文件名落在素材目录", str(Path(app.default_output_path()).parent), str(SRC))

# ============ 2. 开始合并 = 入队并执行 ============
print("\n--- 2. 开始合并入队 ---")
app.tasks.clear()
app._refresh_task_rows()
app.trims = {v2: (0.0, 0.5)}
queued = []
app._ensure_queue = lambda: queued.append(1)
app.start_merge()
check("开始合并：任务已入队", len(app.tasks), 1)
check("开始合并：状态为排队中", app.tasks[0].status, "排队中")
check("开始合并：自动拉起队列", len(queued), 1)
check("开始合并：左侧列表清空", app.paths, [])
check("开始合并：裁剪记录一并清空", app.trims, {})
check("开始合并：输出框也清空", app.output_var.get().strip(), "")
check("开始合并：输出默认在素材目录", str(Path(app.tasks[0].output).parent), str(SRC))

# ============ 3. 队列运行时界面不锁 ============
print("\n--- 3. 队列运行中仍可操作 ---")
app.queue_running = True
app.set_busy(True)
check("队列运行时「添加视频」可用", str(app.add_btn["state"]), "normal")
check("队列运行时「开始合并」可用", str(app.merge_btn["state"]), "normal")
check("队列运行时「取消」可用", str(app.cancel_btn["state"]), "normal")
app.queue_running = False
app.set_busy(False)
check("停止后按钮恢复", str(app.add_btn["state"]), "normal")

# ============ 4. 输出重名自动避让 ============
print("\n--- 4. 输出路径不打架 ---")
first = app.tasks[0].output
check("同名输出被判占用", app._output_taken(first), True)
alternative = app._unique_output_path(first)
check("自动加 _2 后缀", Path(alternative).name, Path(first).stem + "_2.mp4")
check("避开后的路径未被占用", app._output_taken(alternative), False)

# ============ 5. 单任务改输出 ============
print("\n--- 5. 单独设置任务输出 ---")
app._refresh_task_rows()
app.task_tree.selection_set("0")
target = str(OTHER / "自定义结果.mp4")
SAVE_AS["path"] = target
app.set_task_output()
check("输出路径已改", app.tasks[0].output, target)
check("任务标签跟着改", app.tasks[0].label, "自定义结果.mp4")
check("任务队列不再有输出文件列（省空间）", "output" in app.task_tree["columns"], False)
check("任务行只剩 任务/状态/进度", tuple(app.task_tree["columns"]),
      ("id", "name", "status", "progress"))

app.tasks[0].status = "执行中"
app.task_tree.selection_set("0")
SAVE_AS["path"] = str(OTHER / "不该生效.mp4")
WARN.clear()
app.set_task_output()
check("执行中的任务拒绝改输出", app.tasks[0].output, target)
check("给了明确提示", any(w[0] == "info" for w in WARN), True)
app.tasks[0].status = "排队中"

# ============ 6. 历史记录不占首页 ============
print("\n--- 6. 首页只显示未收工的任务 ---")
app.tasks[0].status = "完成"
app.tasks[0].progress = 1.0
running = vm.MergeTask(
    paths=[v1], names=["合集01.mp4"], output=str(OTHER / "在跑.mp4"),
    mode="lossless", crf=0, preset="medium", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
    expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
    label="在跑.mp4")
running.status = "排队中"
app.tasks.append(running)
failed = vm.MergeTask(
    paths=[v2], names=["合集02.mp4"], output=str(OTHER / "失败.mp4"),
    mode="lossless", crf=0, preset="medium", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
    expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
    label="失败.mp4")
failed.status = "失败"
app.tasks.append(failed)
app._refresh_task_rows()
rows = app.task_tree.get_children()
check("首页只剩排队中的任务", len(rows), 1)
check("首页行 iid 指向真实下标", rows[0], "1")
check("历史下标 = 完成 + 失败", app._history_indices(), [0, 2])

# ============ 7. 历史记录窗口 ============
print("\n--- 7. 历史记录窗口 ---")
app.open_history_dialog()
root.update_idletasks()
check("历史窗口已创建", app.history_win is not None, True)
check("历史窗口列出 2 条", len(app.history_tree.get_children()), 2)
# 底部操作栏文案必须完整（曾因窗口偏矮把按钮栏压到最小高度，文字被裁掉）
hist_btns = []
def _collect(w):
    for c in w.winfo_children():
        if c.winfo_class() == "TButton":
            hist_btns.append(str(c["text"]))
        _collect(c)
_collect(app.history_win)
check("历史窗口按钮文案完整", hist_btns,
      ["播放结果", "打开所在文件夹", "查看原因", "重新执行", "载入素材",
       "移除记录", "清理已完成", "清空历史", "关闭"])
app.tasks[0].status = "已取消"
app._refresh_task_rows()
app._refresh_history_rows()
check("状态变化后历史同步", app.history_tree.set("0", "status"), "已取消")
app.history_win.destroy()
app.history_win = None

# ============ 8. 队列跑完不弹模态框 ============
print("\n--- 8. 队列结束不弹窗 ---")
for task in app.tasks:
    task.status = "完成"
app.queue_running = True
WARN.clear()
app._maybe_finish_queue()
check("队列标记为结束", app.queue_running, False)
check("没有弹「队列完成」模态框", [w for w in WARN if w[1] == "队列完成"], [])
check("结果写进状态栏", "完成" in app.status_var.get(), True)

# ============ 9. 按钮已移除 ============
print("\n--- 9. 旧按钮已移除 ---")
check("没有「加入队列」按钮", hasattr(app, "enqueue_btn"), False)
check("没有「开始队列」按钮", hasattr(app, "run_queue_btn"), False)
check("工具栏有「历史记录」入口", str(app.history_btn["text"]), "历史记录")

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
root.destroy()
sys.exit(1 if FAILS else 0)
