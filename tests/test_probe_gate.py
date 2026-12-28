# -*- coding: utf-8 -*-
"""验证：素材没体检完成时，禁止合并 / 加入队列 / 自动分组合并。

覆盖：
1. 探测进行中点合并 → 弹提示并拦截，不建任务
2. 从未体检（探测失败/未跑）→ 同样拦截
3. 体检完成后 → 正常放行
4. 提示文案和状态标签正确
"""
import sys
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG  # noqa: E402
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import video_merger as vm

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
from merge_core import MediaInfo

WARN = []
ASK = []
vm.filedialog.askopenfilenames = lambda *k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: WARN.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: WARN.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: WARN.append(("error",) + a)
# 探测中走「等待完成自动继续」的确认框，默认选否（不续跑）
vm.messagebox.askyesno = lambda *a, **k: (ASK.append(a), False)[1]
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def fake_info(p):
    return MediaInfo(
        path=p, duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25)


root = tk.Tk()
root.withdraw()

SRC = Path(r"D:\vm_e2e\gate")
SRC.mkdir(parents=True, exist_ok=True)
files = []
for i in (1, 2, 3):
    p = SRC / f"剧名第{i:02d}集.mp4"
    if not p.exists():
        import subprocess
        subprocess.run([
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(p),
        ], check=True)
    files.append(str(p))

OUT = Path(r"D:\vm_e2e\out_gate")
OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob("*"):
    f.unlink()


def make_app():
    app = vm.VideoMergerApp(root)
    # 队列现在是持久化的，同一进程里建多个 app 会读到上一个 app 存的任务，
    # 这里清空，保证每段用例都从空队列开始。
    app.tasks.clear()
    app._refresh_task_rows()
    app.output_dir_var.set(str(OUT))
    app.unify_output_var.set(True)
    app.mode_var.set("lossless")
    app.archive_var.set(False)
    return app


# ============ 1. 探测进行中 → 三个入口都被拦截 ============
print("\n--- 探测进行中 ---")
app = make_app()
app.paths = list(files)
# 模拟「体检正在跑」：这 3 个文件都还没出结论
app.probe_running = True
app.probe_pending = set(files)
app.update_probe_state()

WARN.clear()
ASK.clear()
app.start_merge()
check("探测中：合并被拦截（弹确认框）", len(ASK), 1)
check("探测中：合并不建任务", len(app.tasks), 0)
check("探测中：状态标签提示体检中",
      "体检中" in app.probe_hint_var.get(), True)
check("探测中：选否则不登记续跑", app._deferred_action, "")

WARN.clear()
ASK.clear()
app.enqueue_task()
check("探测中：加入队列被拦截", len(ASK), 1)
check("探测中：加入队列不建任务", len(app.tasks), 0)

WARN.clear()
ASK.clear()
app.auto_group_merge()
check("探测中：自动分组合并被拦截", len(ASK), 1)
check("探测中：自动分组不建任务", len(app.tasks), 0)
check("探测中：没有产出文件", list(OUT.glob("*")), [])

# ============ 2. 从未体检（探测失败）→ 同样拦截 ============
print("\n--- 从未体检 ---")
app2 = make_app()
app2.paths = list(files)
app2.probe_running = False
app2.probe_pending = set()
app2.update_probe_state()

WARN.clear()
app2.start_merge()
check("未体检：合并被拦截", any(w[0] == "warn" for w in WARN), True)
check("未体检：合并不建任务", len(app2.tasks), 0)

WARN.clear()
app2.auto_group_merge()
check("未体检：自动分组被拦截", any(w[0] == "warn" for w in WARN), True)
check("未体检：自动分组不建任务", len(app2.tasks), 0)

# ============ 3. 体检完成 → 放行 ============
print("\n--- 体检完成后放行 ---")
app3 = make_app()
app3.paths = list(files)
app3.infos = {p: fake_info(p) for p in files}
app3.probe_running = False
app3.probe_pending = set()
app3.update_probe_state()

WARN.clear()
check("体检完成：状态标签清空", app3.probe_hint_var.get(), "")
check("体检完成：unprobed 为空", app3.unprobed_paths(), [])
check("体检完成：ensure_probe_ready 放行", app3.ensure_probe_ready("合并"), True)

started = {}
orig_start_queue = vm.VideoMergerApp.start_queue


def fake_start_queue(self=None):
    started["called"] = True


app3.start_queue = lambda: started.update(called=True)
app3.auto_group_merge()
check("体检完成：自动分组正常建任务", len(app3.tasks), 1)
check("体检完成：自动分组启动队列", started.get("called"), True)

# ============ 4. 部分体检完成 → 仍拦截 ============
print("\n--- 部分体检完成 ---")
app4 = make_app()
app4.paths = list(files)
app4.infos = {files[0]: fake_info(files[0])}
app4.probe_running = False
app4.probe_pending = set()
app4.update_probe_state()

check("部分完成：unprobed 只剩未体检的",
      sorted(Path(p).name for p in app4.unprobed_paths()),
      sorted(Path(p).name for p in files[1:]))
WARN.clear()
app4.start_merge()
check("部分完成：合并被拦截", any(w[0] == "warn" for w in WARN), True)
check("部分完成：合并不建任务", len(app4.tasks), 0)

# ============ 5. 单文件跳过不受守卫影响 ============
print("\n--- 单文件仍静默跳过 ---")
app5 = make_app()
app5.paths = [files[0]]
app5.probe_running = True
app5.probe_pending = {files[0]}
WARN.clear()
app5.start_merge()
check("单文件：跳过时不弹窗（不误伤）", WARN, [])
check("单文件：不建任务", len(app5.tasks), 0)

# ============ 6. 选「等待完成」→ 登记续跑 → 体检完成后自动执行 ============
print("\n--- 等待完成自动续跑 ---")
app6 = make_app()
app6.paths = list(files)
app6.probe_running = True
app6.probe_pending = set(files)
app6.update_probe_state()

vm.messagebox.askyesno = lambda *a, **k: (ASK.append(a), True)[1]
ASK.clear()
app6.auto_group_merge()
check("选是：登记了续跑动作", app6._deferred_action, "自动分组合并")
check("选是：当下不建任务", len(app6.tasks), 0)

# 体检完成（模拟 on_probed 逐个出结论）
app6.probe_pending.clear()
app6.infos = {p: fake_info(p) for p in files}
app6.probe_running = False
app6.update_probe_state()
started2 = {}
app6.start_queue = lambda: started2.update(called=True)
app6._run_deferred_action()
check("续跑：动作被清空", app6._deferred_action, "")
check("续跑：自动分组合并已建任务", len(app6.tasks), 1)
check("续跑：自动启动了队列", started2.get("called"), True)

# 「合并」类型的续跑同样要能触发
app6b = make_app()
app6b.paths = list(files)
app6b.probe_running = True
app6b.probe_pending = set(files)
ASK.clear()
app6b.start_merge()
check("合并：登记了续跑动作", app6b._deferred_action, "合并")
app6b.probe_pending.clear()
app6b.infos = {p: fake_info(p) for p in files}
app6b.probe_running = False
called6b = []
app6b.collect_infos = lambda ff: (called6b.append(ff), list(app6b.infos.values()))[1]
app6b._run_deferred_action()
check("合并：续跑重新走了合并流程", len(called6b), 1)
check("合并：续跑后登记清空", app6b._deferred_action, "")

# 列表变了就取消续跑
app7 = make_app()
app7.paths = list(files)
app7.probe_running = True
app7.probe_pending = set(files)
ASK.clear()
app7.start_merge()
check("续跑：已登记", app7._deferred_action, "合并")
app7.remove_selected()   # 列表变了
check("续跑：改列表后登记被清空", app7._deferred_action, "")

# ============ 5. 探测中：列表操作不受影响 ============
print("\n--- 探测中：列表操作不受影响 ---")
app8 = make_app()
app8.paths = list(files)
app8.probe_running = True
app8.probe_pending = set(files)
app8.update_probe_state()
app8.refresh_list()
app8.tree.selection_set("1", "2")
check("探测中：可以选中素材", sorted(app8.tree.selection()), ["1", "2"])
# 体检每出一个结果就会重绘一次列表，重绘不能冲掉选中状态
app8.infos[str(files[0])] = fake_info(str(files[0]))
app8.refresh_list()
check("探测中：重绘后仍保持选中", sorted(app8.tree.selection()), ["1", "2"])
app8.refresh_list()
check("探测中：连续重绘仍保持选中", sorted(app8.tree.selection()), ["1", "2"])
# 体检中照样可以移除素材
app8.remove_selected()
check("探测中：可以移除素材", len(app8.paths), 1)
check("探测中：移除的是选中的两个",
      [Path(p).name for p in app8.paths], ["剧名第03集.mp4"])

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  FAILED:", f)
root.destroy()
sys.exit(1 if FAILS else 0)
