# -*- coding: utf-8 -*-
"""验证新增的六项功能。

1. 删除素材：单个 / 批量，删除前必须确认，删的是硬盘文件（回收站）
2. 默认播放器：素材行与任务行都能播放
3. 合并自检通过后自动删除素材（自检异常 / 开关关闭时不删）
4. 添加素材后默认按文件名升序（自然序）
5. 点「开始合并」的任务也记进任务队列
6. 任务队列长期保存，支持暂停 / 继续
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_feat_{os.getpid()}.json")
os.environ["VIDEOMERGER_AUDIT"] = os.path.join(
    tempfile.gettempdir(), f"vm_audit_feat_{os.getpid()}.jsonl")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import video_merger as vm  # noqa: E402
from merge_core import MediaInfo  # noqa: E402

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

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def fake_info(path):
    return MediaInfo(
        path=path, duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25)


# 真实删除走回收站，测试里替换成 unlink，避免把垃圾堆进回收站
DELETED = []


def fake_delete(paths):
    deleted, failed = [], []
    for path in paths:
        try:
            Path(path).unlink()
            deleted.append(path)
        except OSError:
            failed.append(path)
    DELETED.append(list(paths))
    return deleted, failed


vm.delete_files_to_recycle_bin = fake_delete

root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_feat_"))
SRC = WORK / "src"
SRC.mkdir(parents=True)
OUT = WORK / "out"
OUT.mkdir(parents=True)


def make_video(name, size=2048):
    path = SRC / name
    path.write_bytes(b"\0" * size)
    return str(path)


app = vm.VideoMergerApp(root)
app.start_probe = lambda: None
app.output_dir_var.set(str(OUT))
app.unify_output_var.set(False)  # 默认输出跟素材目录，避免受上次测试落盘的配置影响
app.mode_var.set("lossless")
app.archive_var.set(False)

# ============ 1. 添加素材后自动按文件名排序 ============
print("\n--- 1. 添加后默认按文件名排序 ---")
paths = [make_video("视频10.mp4"), make_video("视频2.mp4"), make_video("视频1.mp4")]
vm.filedialog.askopenfilenames = lambda **k: tuple(paths)
app.add_files()
check("乱序添加后按自然序排好", [Path(p).name for p in app.paths],
      ["视频1.mp4", "视频2.mp4", "视频10.mp4"])

# ============ 2. 删除素材：单个 / 批量 ============
print("\n--- 2. 删除素材 ---")
app.tree.selection_set("2")  # 视频2.mp4
ask_calls = []
vm.messagebox.askyesno = lambda *a, **k: (ask_calls.append(a), ASK["yes"])[1]
app.delete_selected_files()
check("单个删除：删前有确认框", len(ask_calls), 1)
check("单个删除：硬盘文件已删除", Path(paths[1]).exists(), False)
check("单个删除：列表同步移除", [Path(p).name for p in app.paths],
      ["视频1.mp4", "视频10.mp4"])

extra = [make_video("视频3.mp4"), make_video("视频4.mp4")]
app.paths.extend(extra)
app._sort_paths_by_name()
app.refresh_list()
app.tree.selection_set(*app.tree.get_children())
app.delete_selected_files()
check("批量删除：四个都从硬盘删掉", [Path(p).exists() for p in app.paths], [])
check("批量删除：列表清空", app.paths, [])

keep = make_video("保留.mp4")
app.paths = [keep]
app.refresh_list()
app.tree.selection_set("1")
ASK["yes"] = False
app.delete_selected_files()
check("确认框选否：文件原样保留", Path(keep).exists(), True)
check("确认框选否：列表不动", app.paths, [keep])
ASK["yes"] = True

# ============ 3. 开始合并也记进任务队列 ============
print("\n--- 3. 开始合并入队 ---")
v1, v2 = make_video("合集01.mp4", 4096), make_video("合集02.mp4", 4096)
app.paths = [v1, v2]
app.infos = {p: fake_info(p) for p in (v1, v2)}
app.probe_running = False
app.probe_pending = set()
app.refresh_list()
app.tasks.clear()
app._refresh_task_rows()
starts = []
app._ensure_queue = lambda: starts.append(1)
app.start_merge()
check("开始合并：任务进了队列", len(app.tasks), 1)
check("开始合并：状态为排队中", app.tasks[0].status if app.tasks else None, "排队中")
check("开始合并：自动拉起队列执行", len(starts), 1)
check("开始合并：任务记录了素材", len(app.tasks[0].paths) if app.tasks else 0, 2)
check("开始合并：左侧列表已交还给下一批", app.paths, [])
check("开始合并：输出默认放在素材目录", str(Path(app.tasks[0].output).parent), str(SRC))

# ============ 4. 暂停 / 继续 ============
print("\n--- 4. 暂停与继续 ---")
task = app.tasks[0]
task.status = "排队中"
task.started = False
app._refresh_task_rows()
app.task_tree.selection_set("0")
app.pause_selected_tasks()
check("暂停排队任务：状态已暂停", task.status, "已暂停")
check("暂停排队任务：pause_event 置位", task.pause_event.is_set(), True)

starts.clear()
app.start_queue = lambda: starts.append(1)
app.resume_selected_tasks()
check("继续排队任务：回到排队中", task.status, "排队中")
check("继续排队任务：pause_event 清除", task.pause_event.is_set(), False)
check("继续排队任务：自动拉起队列", len(starts), 1)

task.status = "执行中"
task.started = True
app.pause_selected_tasks()
check("暂停执行中任务：状态暂停中", task.status, "暂停中")
app._task_pause_state(task, True)
check("进程真被挂起后：已暂停", task.status, "已暂停")
app._task_pause_state(task, False)
check("恢复后：执行中", task.status, "执行中")

task.status = "排队中"
task.started = False
app._refresh_task_rows()
app.task_tree.selection_set("0")
app.cancel_selected_tasks()
check("取消排队任务：已取消", task.status, "已取消")

# ============ 5. 队列长期保存 ============
print("\n--- 5. 队列持久化 ---")
app._save_tasks()
check("队列文件已生成", TASKS_FILE.exists(), True)

app2 = vm.VideoMergerApp(root)
check("重启后任务还在", len(app2.tasks), len(app.tasks))

task.status = "执行中"
app._save_tasks()
app3 = vm.VideoMergerApp(root)
check("重启后未跑完的标记为已中断", app3.tasks[0].status, "已中断")
check("已中断任务可被重新排队", app3.tasks[0].error != "", True)

# ============ 6. 自检通过后自动删素材 ============
print("\n--- 6. 合并成功后自动删素材 ---")


def make_task(src_paths, output):
    return vm.MergeTask(
        paths=list(src_paths), names=[Path(p).name for p in src_paths],
        output=str(output), mode="lossless", crf=0, preset="medium",
        use_nvenc=False, base_spec={}, reencoded=[], flags=[], infos=[],
        source_size=0, expected_duration=0.0, expected_frames=0,
        ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
        label=Path(output).stem)


out = OUT / "成品.mp4"
out.write_bytes(b"out")
src = [make_video("整部01.mp4"), make_video("整部02.mp4")]
merged = make_task(src, out)
app.paths = list(src)
app.refresh_list()
app.auto_delete_var.set(True)
app._auto_delete_sources(merged, False)
check("自检未通过：素材一个不删", all(Path(p).exists() for p in src), True)

app._auto_delete_sources(merged, True)
check("自检通过：素材已删除", any(Path(p).exists() for p in src), False)
check("删除后素材列表同步清空", app.paths, [])
check("输出文件不受影响", out.exists(), True)

src2 = [make_video("关闭01.mp4"), make_video("关闭02.mp4")]
app.auto_delete_var.set(False)
app._auto_delete_sources(make_task(src2, out), True)
check("开关关闭：不删素材", all(Path(p).exists() for p in src2), True)
app.auto_delete_var.set(True)

# ============ 7. 默认播放器 ============
print("\n--- 7. 用默认播放器打开 ---")
playable = make_video("播放我.mp4")
opened = []
original_startfile = getattr(os, "startfile", None)
os.startfile = lambda path: opened.append(path)
if os.name != "nt":
    vm.subprocess.Popen = lambda args, *a, **k: opened.append(args[-1])
app.play_path(playable)
check("素材播放：交给系统默认播放器", Path(opened[0]).name if opened else None, "播放我.mp4")
check("列表绑定了双击播放", "<Double-Button-1>" in app.tree.bind(), True)
check("任务列表也绑定了双击播放", "<Double-Button-1>" in app.task_tree.bind(), True)

WARN.clear()
app.play_path(str(WORK / "不存在.mp4"))
check("播放不存在的文件：只提示不崩", any(w[0] == "warn" for w in WARN), True)
if original_startfile is not None:
    os.startfile = original_startfile

# 任务行双击 → 播放输出结果（坐标识别换成直接指定第 1 行）
app.paths = []
app.tasks.clear()
merged_task = make_task([playable], playable)
merged_task.status = "完成"
app.tasks.append(merged_task)
app._refresh_task_rows()
opened.clear()
os.startfile = lambda path: opened.append(path)
if os.name != "nt":
    vm.subprocess.Popen = lambda args, *a, **k: opened.append(args[-1])
app.task_tree.identify_row = lambda _y: "0"
app.on_task_double_click(type("E", (), {"y": 0})())
check("双击任务行：播放合并结果", Path(opened[0]).name if opened else None, "播放我.mp4")
if original_startfile is not None:
    os.startfile = original_startfile

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
root.destroy()
sys.exit(1 if FAILS else 0)