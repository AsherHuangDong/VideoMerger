# -*- coding: utf-8 -*-
"""片头片尾统一追加：模板探测排序、受保护路径落盘往返、自动删除跳过模板。"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_intro_{os.getpid()}.json")
os.environ["VIDEOMERGER_AUDIT"] = os.path.join(
    tempfile.gettempdir(), f"vm_audit_intro_{os.getpid()}.jsonl")

import video_merger as vm  # noqa: E402

vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askopenfilename = lambda **k: ""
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
WORK = Path(tempfile.mkdtemp(prefix="vm_intro_"))
intro = str(WORK / "片头.mp4")
outro = str(WORK / "片尾.mp4")
main = str(WORK / "正片.mp4")
Path(intro).write_bytes(b"i")
Path(outro).write_bytes(b"o")
Path(main).write_bytes(b"m")

# probe 打桩：不读真实视频，只返回占位 info
vm.probe = lambda path, ffprobe, **k: SimpleNamespace(path=path)

app = vm.VideoMergerApp(root)
app.intro_var.set(intro)
app.outro_var.set(outro)

oc = app._collect_opening_closing("ffprobe")
check("片头纳入", oc["intro_paths"], [intro])
check("片尾纳入", oc["outro_paths"], [outro])
check("受保护路径", oc["protected"], [intro, outro])
check("片头 info 数量", len(oc["intro_infos"]), 1)
check("片尾 info 数量", len(oc["outro_infos"]), 1)

# 缺失模板：跳过且不报错
app.outro_var.set(str(WORK / "不存在.mp4"))
oc2 = app._collect_opening_closing("ffprobe")
check("缺失片尾被跳过", oc2["outro_paths"], [])
check("缺失后受保护仅片头", oc2["protected"], [intro])

# 受保护路径落盘往返
task = vm.MergeTask(
    paths=[intro, main, outro], names=["片头.mp4", "正片.mp4", "片尾.mp4"],
    output=str(WORK / "成片.mp4"), mode="lossless", crf=16, preset="medium",
    use_nvenc=False, base_spec={}, reencoded=[], flags=[], infos=[], source_size=0,
    expected_duration=0.0, expected_frames=0, ssd_enabled=False, ssd_dir="",
    label="成片", ffmpeg="x", ffprobe="x", kind="merge",
    protected_paths=[intro, outro],
)
record = app._task_to_dict(task)
restored = app._task_from_dict(record)
check("落盘往返保留受保护路径", restored.protected_paths, [intro, outro])

# 自动删除：只删正片，片头片尾模板保留
deleted_candidates: list[list[str]] = []


def fake_delete(paths):
    deleted_candidates.append(list(paths))
    return list(paths), []


vm.delete_files_to_recycle_bin = fake_delete
app.auto_delete_var.set(True)
app.tasks.clear()
app._auto_delete_sources(task, verified=True)
check("自动删除只删正片", deleted_candidates[0], [main])

print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    raise SystemExit(1)
