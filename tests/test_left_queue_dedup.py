# -*- coding: utf-8 -*-
"""队列素材与左侧清单不重复的回归测试。

1. 跑动中的任务（排队中 / 执行中 / 暂停 / 取消中）素材，再次添加时不进左侧清单
2. 已完成 / 失败 / 已取消属于历史记录，其素材允许重新加入下一批
3. 自动分组合并后，已入队的素材从左侧清单移除，孤立文件保留
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_dedup_{os.getpid()}.json")

import video_merger as vm  # noqa: E402
from merge_core import MediaInfo  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

DIALOGS = []
vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: DIALOGS.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: DIALOGS.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: DIALOGS.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def fake_info(path):
    return MediaInfo(
        path=path, duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25)


WORK = Path(tempfile.mkdtemp(prefix="vm_dedup_"))
SRC = WORK / "src"
SRC.mkdir(parents=True)
files = []
for name in ["剧名01.mp4", "剧名02.mp4", "剧名03.mp4", "独苗.mp4"]:
    p = SRC / name
    p.write_bytes(b"fake")
    files.append(str(p))

root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.ffmpeg_var.set(FFMPEG)
app.mode_var.set("lossless")
app.output_dir_var.set(str(WORK / "out"))
app.unify_canvas_var.set(True)

print("\n=== 1. 跑动中任务的素材不再进左侧清单 ===")
app.paths = list(files)
app.infos = {p: fake_info(p) for p in files}

task = vm.MergeTask(
    paths=list(files), names=[Path(p).name for p in files],
    output=str(WORK / "out.mp4"), mode="lossless", crf=16, preset="medium",
    use_nvenc=False, base_spec={}, reencoded=[],
    flags=[(False, "")] * len(files), infos=[fake_info(p) for p in files],
    source_size=0, expected_duration=3.0, expected_frames=75,
    ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG, ffprobe=FFPROBE,
    label="测试任务", status="执行中")
app.tasks.append(task)

# 左侧清单先清空，再通过「添加视频」把队列里的文件加回来
app.paths = []
vm.filedialog.askopenfilenames = lambda **k: tuple(files)
app.add_files()
check("执行中任务的素材被跳过", app.paths, [])

print("\n=== 2. 历史任务的素材允许重新加入 ===")
task.status = "完成"
app.add_files()
check("完成任务的素材可重新加入", sorted(app.paths), sorted(files))

task.status = "失败"
app.paths = []
app.add_files()
check("失败任务的素材可重新加入", sorted(app.paths), sorted(files))

print("\n=== 3. 自动分组后：已入队素材离开左侧，独苗保留 ===")
app2 = vm.VideoMergerApp(root)
app2.ffmpeg_var.set(FFMPEG)
app2.mode_var.set("lossless")
app2.output_dir_var.set(str(WORK / "out2"))
app2.unify_canvas_var.set(True)
app2.paths = list(files)
app2.infos = {p: fake_info(p) for p in files}
app2.probe_errors.clear()
app2.health.clear()
app2.start_queue = lambda: None
app2.check_free_space = staticmethod(lambda folder, needed: (True, ""))
app2.auto_group_merge()

grouped = [p for p in files if Path(p).name != "独苗.mp4"]
leftover = [p for p in app2.paths if Path(p).name == "独苗.mp4"]
check("分组后左侧只剩独苗", leftover, [str(SRC / "独苗.mp4")])
check("入队任务数为 1", len(app2.tasks), 1)
check("入队任务成员正是分组三文件", sorted(app2.tasks[0].paths), sorted(grouped))
check_true("任务已带标签名", bool(app2.tasks[0].label), app2.tasks[0].label)

print("\n=== 4. 任务队列拖拽上下拉框多选 ===")


def dummy_task(i):
    return vm.MergeTask(
        paths=[f"/f{i}.mp4"], names=[f"f{i}.mp4"], output=f"/out{i}.mp4",
        mode="lossless", crf=16, preset="medium", use_nvenc=False,
        base_spec={}, reencoded=[], flags=[(False, "")], infos=[],
        source_size=0, expected_duration=1.0, expected_frames=25,
        ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG, ffprobe=FFPROBE,
        label=f"任务{i}", status="排队中")


app3 = vm.VideoMergerApp(root)
app3.tasks = [dummy_task(i) for i in range(5)]
app3._refresh_task_rows()
check("任务队列行已填充", len(app3.task_tree.get_children()), 5)
# 无头环境下 bbox 取不到像素值，桩一套行矩形来验证相交判定
boxes = {str(i): (0, i * 30, 100, 30) for i in range(5)}
app3.task_tree.bbox = lambda iid: boxes.get(iid)
# 框住第 1、2 行（y 30~90）
hits = app3._band_hit_rows(app3.task_tree, 0, 32, 100, 88)
check("拉框圈中第 1、2 行", sorted(hits), ["1", "2"])
# 模拟拖拽手势：按下 → 拖动 → 松手
class Ev:
    def __init__(self, x, y):
        self.x, self.y = x, y

app3.on_task_press(Ev(0, 32))
app3.on_task_motion(Ev(100, 88))
app3.on_task_release(Ev(0, 0))
check("拖拽圈选落到任务队列", sorted(app3.task_tree.selection()), ["1", "2"])

print("\n=== 汇总 ===")
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  FAILED:", f)
root.destroy()
sys.exit(1 if FAILS else 0)
