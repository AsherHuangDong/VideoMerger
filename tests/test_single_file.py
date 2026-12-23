# -*- coding: utf-8 -*-
"""验证：单文件（文件夹里只有 1 个视频）一律不处理。

- 「开始合并」/「加入队列」/ 播放列表：静默跳过，不弹窗、不建任务
- 「自动分组合并」：只有 1 个视频的组直接跳过，不产出文件
"""
import sys
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")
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
vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: WARN.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: WARN.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: WARN.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp.start_probe = lambda self: None
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


root = tk.Tk()
root.withdraw()

SRC = Path(r"D:\vm_e2e\single")
OUT = Path(r"D:\vm_e2e\out_single")
SRC.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob("*"):
    f.unlink()

one = SRC / "剧名第01集.mp4"
if not one.exists():
    import subprocess
    subprocess.run([
        r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(one),
    ], check=True)


def make_app(mode="lossless"):
    app = vm.VideoMergerApp(root)
    app.output_dir_var.set(str(OUT))
    # 工具默认「输出跟素材放在一起」，测试要产物落在 OUT 就显式开统一输出
    app.unify_output_var.set(True)
    app.mode_var.set(mode)
    app.archive_var.set(False)
    return app


# ---------- 1. 「开始合并」单文件：静默跳过 ----------
app = make_app()
app.paths = [str(one)]
WARN.clear()
app.start_merge()
check("「开始合并」单文件不弹窗", WARN, [])
check("「开始合并」单文件不建任务", len(app.tasks), 0)

# ---------- 2. 「加入队列」单文件：静默跳过 ----------
WARN.clear()
app.enqueue_task()
check("「加入队列」单文件不弹窗", WARN, [])
check("「加入队列」单文件不建任务", len(app.tasks), 0)

# ---------- 3. 播放列表模式单文件：静默跳过 ----------
app2 = make_app("playlist")
app2.paths = [str(one)]
WARN.clear()
app2.start_merge()
check("播放列表模式单文件不弹窗", WARN, [])
check("播放列表模式单文件不产文件", list(OUT.glob("*")), [])

# ---------- 4. 自动分组：单文件组跳过 ----------
app3 = make_app()
app3.paths = [str(one)]
app3.infos = {str(one): MediaInfo(
    path=str(one), duration=1.0, width=320, height=240, video_codec="h264",
    audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
    format_duration=1.0, video_duration=1.0, audio_duration=1.0,
    frame_count=25, real_frame_count=25, declared_frame_count=25)}
WARN.clear()
app3.auto_group_merge()
check("自动分组单文件组不弹窗", WARN, [])
check("自动分组单文件组不建任务", len(app3.tasks), 0)
check("自动分组单文件组不产文件", list(OUT.glob("*")), [])

# ---------- 5. 混合：多文件组正常做，单文件组跳过 ----------
import subprocess
extra = SRC / "剧名第02集.mp4"
if not extra.exists():
    subprocess.run([
        r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(extra),
    ], check=True)
lonely = SRC / "另一部剧.mp4"
if not lonely.exists():
    subprocess.run([
        r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(lonely),
    ], check=True)

app4 = make_app()
app4.paths = [str(one), str(extra), str(lonely)]
app4.infos = {
    str(p): MediaInfo(
        path=str(p), duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25)
    for p in app4.paths
}
app4.auto_group_merge()
deadline = time.time() + 120


def poll():
    if getattr(app4, "busy", False) and time.time() < deadline:
        root.after(300, poll)
        return
    root.quit()


root.after(300, poll)
root.mainloop()
root.update()

produced = sorted(f.name for f in OUT.glob("*"))
print("     实际产物:", produced)
check("混合场景只产出多文件组", produced, ["剧名1-2.mp4"])

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  FAILED:", f)
root.destroy()
sys.exit(1 if FAILS else 0)
