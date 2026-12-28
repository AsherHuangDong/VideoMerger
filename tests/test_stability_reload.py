# -*- coding: utf-8 -*-
"""P0-3 稳定性加固回归：中断任务重启后的半成品清理与状态恢复。

覆盖：
1. 上次跑到一半（执行中/暂停中/已暂停/取消中）的任务，重启后标「已中断」，
   半成品输出被清掉；已完成的成品不被误删；排队中的任务保留可继续。
2. 取消/中断分支的临时文件清理与半成品删除复用既有静态逻辑。
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_stab_{os.getpid()}.json")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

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


def make_task(status: str, output: str) -> vm.MergeTask:
    return vm.MergeTask(
        paths=[str(SRC / "a.mp4")], names=["a.mp4"], output=output,
        mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
        reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
        expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
        source_gaps=[], status=status, label=Path(output).name,
    )


root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_stab_"))
SRC = WORK / "src"
SRC.mkdir()
(SRC / "a.mp4").write_bytes(b"\0" * 1024)
OUT = WORK / "out"
OUT.mkdir()

app = vm.VideoMergerApp(root)

running_out = OUT / "running.mp4"
paused_out = OUT / "paused.mp4"
done_out = OUT / "done.mp4"
queued_out = OUT / "queued.mp4"
for p in (running_out, paused_out, done_out, queued_out):
    p.write_bytes(b"partial-bytes")

app.tasks = [
    make_task("执行中", str(running_out)),
    make_task("暂停中", str(paused_out)),
    make_task("完成", str(done_out)),
    make_task("排队中", str(queued_out)),
]
app._save_tasks()

# 模拟重启：清空内存队列后从磁盘重新载入
app.tasks = []
app._load_tasks()

by_output = {Path(t.output).name: t for t in app.tasks}
check("载入任务数", len(app.tasks), 4)

running = by_output[running_out.name]
paused = by_output[paused_out.name]
done = by_output[done_out.name]
queued = by_output[queued_out.name]

check("执行中→已中断", running.status, "已中断")
check("暂停中→已中断", paused.status, "已中断")
check("执行中半成品已删", running_out.exists(), False)
check("暂停中半成品已删", paused_out.exists(), False)
check("已完成成品保留", done_out.exists(), True)
check("排队中任务保留", queued_out.exists(), True)
check("排队中状态不变", queued.status, "排队中")
check("中断任务清空进度", running.progress, 0.0)
check("中断任务记录原因", bool(running.error), True)

# 复用既有静态清理逻辑：临时目录/文件与半成品输出都能被清掉
tmp_dir = WORK / "temps" / "sel_manual"
tmp_dir.mkdir(parents=True)
(tmp_dir / "chunk.mp4").write_bytes(b"x" * 512)
log_tmp = WORK / "merge.log"
log_tmp.write_bytes(b"log")
app._cleanup_temps([str(tmp_dir), str(log_tmp)])
check("临时目录被清", tmp_dir.exists(), False)
check("临时文件被清", log_tmp.exists(), False)

# 半成品删除：存在则删，不存在不报错
ghost = OUT / "ghost.mp4"
ghost.write_bytes(b"x")
app._delete_partial_output(str(ghost))
check("半成品输出被删", ghost.exists(), False)
app._delete_partial_output(str(ghost))  # 再调一次不抛异常

root.destroy()
print("\n" + "=" * 66)
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    print("失败项：", FAILS)
print("=" * 66)
sys.exit(1 if FAILS else 0)
