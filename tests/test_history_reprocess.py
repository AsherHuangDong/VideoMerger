# -*- coding: utf-8 -*-
"""历史任务再处理：素材清单/裁剪区间带回主列表；裁剪任务断点续做状态归一。

- 载入素材：存在的源文件带回，缺失的跳过，裁剪区间随路径对齐带回；
- 续做：_requeue_task 把 failed/产物缺失的段回退待执行，仍存在的 done 段保留。
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_reprocess_{os.getpid()}.json")

import video_merger as vm  # noqa: E402

vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_reprocess_"))
a = WORK / "甲.mp4"
b = WORK / "乙.mp4"
a.write_bytes(b"x")
b.write_bytes(b"y")
missing = str(WORK / "不存在.mp4")

app = vm.VideoMergerApp(root)
app.start_probe = lambda: None

task = vm.MergeTask(
    paths=[str(a), missing, str(b)],
    names=["甲.mp4", "不存在.mp4", "乙.mp4"],
    output=str(WORK / "out.mp4"), mode="lossless", crf=16, preset="veryfast",
    use_nvenc=False, base_spec={}, reencoded=[], flags=[], infos=[], source_size=0,
    expected_duration=0.0, expected_frames=0, ssd_enabled=False, ssd_dir="",
    label="历史批次", ffmpeg="", ffprobe="",
    trims=[(1.0, 2.0), (0.0, 0.0), (3.0, 4.0)],
    kind="merge",
)

count = app._load_history_to_list(task)
check("载入存在的素材数", count, 2)
check("缺失源文件被跳过", [Path(p).name for p in app.paths], ["甲.mp4", "乙.mp4"])
check("裁剪区间随素材对齐带回", app.trims[str(a)], (1.0, 2.0))
check("缺失素材不带回裁剪区间", missing not in app.trims, True)
check("第三段裁剪区间带回", app.trims[str(b)], (3.0, 4.0))

# 全缺失：返回 0，不动当前列表
ghost = vm.MergeTask(
    paths=[missing], names=["不存在.mp4"], output="", mode="lossless", crf=16,
    preset="veryfast", use_nvenc=False, base_spec={}, reencoded=[], flags=[],
    infos=[], source_size=0, expected_duration=0.0, expected_frames=0,
    ssd_enabled=False, ssd_dir="", label="空", ffmpeg="", ffprobe="",
)
before = list(app.paths)
check("全缺失返回 0", app._load_history_to_list(ghost), 0)
check("全缺失不改动列表", app.paths, before)

# ---- 断点续做：裁剪计划状态归一 ----
clip_alive = str(WORK / "段1.mp4")
Path(clip_alive).write_bytes(b"z")
clip_missing = str(WORK / "段2.mp4")
crop_task = vm.MergeTask(
    paths=[str(a)], names=["甲.mp4"], output=clip_alive, mode="lossless", crf=16,
    preset="veryfast", use_nvenc=False, base_spec={}, reencoded=[], flags=[],
    infos=[], source_size=0, expected_duration=0.0, expected_frames=0,
    ssd_enabled=False, ssd_dir="", label="［裁剪］甲", ffmpeg="", ffprobe="",
    kind="crop",
    clip_plan=[
        {"out_path": clip_alive, "status": "done"},    # 产物在：保留
        {"out_path": clip_missing, "status": "done"},  # 产物缺：回退
        {"out_path": str(WORK / "段3.mp4"), "status": "failed"},
    ],
)
crop_task.status = "失败"
app._requeue_task(crop_task)
check("续做后任务回到排队中", crop_task.status, "排队中")
check("保留段仍为 done", crop_task.clip_plan[0]["status"], "done")
check("缺失 done 回退 ok", crop_task.clip_plan[1]["status"], "ok")
check("failed 回退 ok", crop_task.clip_plan[2]["status"], "ok")

print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    raise SystemExit(1)
