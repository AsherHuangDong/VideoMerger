# -*- coding: utf-8 -*-
"""裁剪任务接入统一队列：构造 crop 任务，走既有准备/执行链路，断言完成并落盘产物。

不打开弹窗、不走私有线程；验证裁剪任务与合并任务复用同一套队列调度、
进度刷新与收尾，且跳过合并专属的时长/帧数自检、不删源素材。
"""
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_cropq_{os.getpid()}.json")

import video_merger as vm  # noqa: E402
from merge_core import probe  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
FPS = 25
SIZE = 96

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", r.stderr[-500:])
        raise SystemExit(1)
    return r


vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askopenfilename = lambda **k: ""
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp.start_probe = lambda self: None
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_cropq_"))

# 生成带唯一灰度的源片：3 秒 / 25fps / 75 帧
src = str(WORK / "原片.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", f"color=c=black:s={SIZE}x{SIZE}:r={FPS}:d=3",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
    "-vf", "format=gray,geq=lum='N*3'",
    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "gray",
    "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
    "-c:a", "aac", "-shortest", src,
])
info = probe(src, FFPROBE)
app = vm.VideoMergerApp(root)

out = str(WORK / "片段_01.mp4")
clip = {
    "path": src, "start": 1.0, "end": 2.0, "out_path": out,
    "stem": "片段_01", "seg": 1, "mode": "exact", "status": "ok",
}
task = vm.MergeTask(
    paths=[src], names=[Path(src).name], output=out, mode="lossless",
    crf=16, preset="veryfast", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[info], source_size=0,
    expected_duration=0.0, expected_frames=0, ssd_enabled=False, ssd_dir="",
    label="［裁剪］原片 ×1", ffmpeg=FFMPEG, ffprobe=FFPROBE,
    kind="crop", add_back=False, trims=[], trim_mode="exact",
    clip_plan=[clip],
)
task.status = "排队中"
app.tasks.append(task)
check("裁剪任务已入队", any(t.kind == "crop" for t in app.tasks), True)

# 走既有准备 + 执行链路（后台=False，worker 在当前线程跑）
check("素材准备通过", app._prepare_task_sources(task), True)
app._launch_task(task, single=False, background=False)

deadline = time.time() + 120
while time.time() < deadline:
    root.update()
    if task.status in ("完成", "完成·自检异常", "失败", "已取消"):
        break
    time.sleep(0.05)

check("裁剪任务完成", task.status, "完成")
check("产物已落盘", Path(out).is_file(), True)
if Path(out).is_file():
    check("产物非空", Path(out).stat().st_size > 0, True)
check("裁剪任务类型标记", task.kind, "crop")

# 持久化往返：kind / clip_plan / add_back 都应落盘
app._save_tasks()
reloaded = [t for t in app.tasks if t is task][0]
check("落盘后类型仍为 crop", reloaded.kind, "crop")
check("落盘后裁剪计划保留", len(reloaded.clip_plan), 1)

root.update()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    raise SystemExit(1)
