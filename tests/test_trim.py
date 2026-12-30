# -*- coding: utf-8 -*-
"""时间裁剪（截取片段）功能测试。

覆盖：
1. 时间解析：90 / 1:30 / 01:02:03.5 / 全角冒号，非法输入一律 None
2. 区间收敛：trim_range 对"整段/越界/太短"的处理
3. 命令拼装：无损切割走 -c copy；精确切割把 -ss 放在 -i 前面
4. 真实 FFmpeg：无损切割与精确裁剪的实际时长
5. GUI 端到端：带裁剪的任务能合并成功、自检通过、按裁剪后的长度计算预期
6. 队列持久化：trims 落盘后能恢复；素材变短后区间自动校正
"""
import os
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG, FFPROBE  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_trim_{os.getpid()}.json")
os.environ["VIDEOMERGER_AUDIT"] = os.path.join(
    tempfile.gettempdir(), f"vm_audit_trim_{os.getpid()}.jsonl")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merge_core import MediaInfo, probe  # noqa: E402



WARN = []
vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: WARN.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: WARN.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: WARN.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True
# 测试素材绝不能被自动删除逻辑带走
_real_auto_delete = vm.VideoMergerApp._auto_delete_sources
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def near(label, got, want, tol):
    ok = abs(float(got) - float(want)) <= tol
    (OKS if ok else FAILS).append(label)
    print(f"{'OK ' if ok else '!! '}{label}: {got:.3f} (期望 {want:.3f} ±{tol:.2f})")


# ============ 1. 时间解析 ============
print("\n--- 1. 时间输入解析 ---")
check("90 秒", vm.parse_clock("90"), 90.0)
check("1:30", vm.parse_clock("1:30"), 90.0)
check("01:02:03.5", vm.parse_clock("01:02:03.5"), 3723.5)
check("全角冒号 1：30", vm.parse_clock("1：30"), 90.0)
check("带秒字 2分? 12秒", vm.parse_clock("12秒"), 12.0)
check("空输入", vm.parse_clock("   "), None)
check("乱写", vm.parse_clock("abc"), None)
check("四段", vm.parse_clock("1:2:3:4"), None)
check("负数", vm.parse_clock("-5"), None)
check("时间点显示 0 秒", vm.format_clock(0), "00:00")
check("时间点显示 1 小时", vm.format_clock(3723), "1:02:03")

# ============ 2. 区间收敛 ============
print("\n--- 2. 裁剪区间收敛 ---")


def fake_info(path="x.mp4", duration=10.0):
    return MediaInfo(
        path=path, duration=duration, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=duration, video_duration=duration, audio_duration=duration,
        frame_count=int(duration * 25), real_frame_count=int(duration * 25),
        declared_frame_count=int(duration * 25))


info10 = fake_info()
check("(0,0) 不裁", mc.trim_range(info10, (0, 0)), None)
check("(0,全片) 不裁", mc.trim_range(info10, (0, 10)), None)
check("(2,8) 正常裁", mc.trim_range(info10, (2, 8)), (2.0, 8.0))
check("结束为 0 = 到结尾", mc.trim_range(info10, (5, 0)), (5.0, 10.0))
check("结束超出片长 → 收到片尾", mc.trim_range(info10, (5, 99)), (5.0, 10.0))
check("起点超出片长 → 放弃", mc.trim_range(info10, (10.5, 12)), None)
check("区间太短 → 放弃", mc.trim_range(info10, (5, 5.02)), None)

# ============ 3. 命令拼装 ============
print("\n--- 3. FFmpeg 命令拼装 ---")
copy_cmd = mc.build_copy_trim_cmd("in.mp4", "out.mp4", 0.5, 1.5, FFMPEG)
check("无损切割：-ss 用起点", copy_cmd[copy_cmd.index("-ss") + 1], "0.500")
check("无损切割：-t 用区间长度", copy_cmd[copy_cmd.index("-t") + 1], "1.000")
check_true("无损切割：视频只搬码流不重编码",
           copy_cmd[copy_cmd.index("-c:v") + 1] == "copy")
check_true("无损切割：音频按同一时长 atrim（否则接缝会多 20 多毫秒，看起来像帧重复）",
           "-af" in copy_cmd and "atrim=start=0:duration=1.000000" in copy_cmd[copy_cmd.index("-af") + 1])
no_audio_cmd = mc.build_copy_trim_cmd("in.mp4", "out.mp4", 0.5, 1.5, FFMPEG, has_audio=False)
check_true("无损切割：素材没音轨时不加音频滤镜", "-af" not in no_audio_cmd)
check_true("无损切割：按 -ss 定位、限定 -t 时长", copy_cmd.index("-ss") < copy_cmd.index("-i") < copy_cmd.index("-t"))

base = {"codec": "h264", "fps": 25.0, "pix_fmt": "yuv420p", "time_base": "1/25"}
cut_cmd = mc.build_single_reencode_cmd(
    "in.mp4", "out.mp4", FFMPEG, base, trim_start=2.0, trim_duration=1.5)
check_true("精确裁剪：-ss 在 -i 之前（快速定位）", cut_cmd.index("-ss") < cut_cmd.index("-i"))
check("精确裁剪：-ss 值", cut_cmd[cut_cmd.index("-ss") + 1], "2.000")
check("精确裁剪：-t 值", cut_cmd[cut_cmd.index("-t") + 1], "1.500")
plain_cmd = mc.build_single_reencode_cmd("in.mp4", "out.mp4", FFMPEG, base)
check_true("不裁剪时不带 -ss", "-ss" not in plain_cmd)
check_true("不裁剪时不带 -t", "-t" not in plain_cmd)

# ============ 4. 真实 FFmpeg ============
print("\n--- 4. 真实切割（FFmpeg） ---")
WORK = Path(tempfile.mkdtemp(prefix="vm_trim_"))
SRC = WORK / "src"
OUT = WORK / "out"
SRC.mkdir(parents=True)
OUT.mkdir(parents=True)


def make_clip(name, seconds=2.0):
    path = SRC / name
    cmd = [
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
        "-c:a", "aac", "-shortest", str(path),
    ]
    subprocess_run(cmd)
    return str(path)


def subprocess_run(cmd):
    import subprocess
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        print("ffmpeg 失败：", " ".join(cmd), result.stderr[-500:])
        raise SystemExit(1)


clip = make_clip("片段.mp4", 2.0)
clip_info = probe(clip, FFPROBE, count_packets=True)
size_before = Path(clip).stat().st_size

trimmed, trimmed_infos, trim_dir, count, note = mc.trim_segments(
    [clip], [clip_info], [(0.4, 1.6)], FFMPEG, FFPROBE)
check("无损切割：切了 1 段", count, 1)
check_true("无损切割：写到临时目录", trim_dir is not None and Path(trimmed[0]).exists())
near("无损切割：时长接近 1.2 秒（关键帧对齐）", trimmed_infos[0].video_duration, 1.2, 0.6)
check_true("无损切割：有结果说明", bool(note) and "无损切割" in note)
check("素材原文件大小不变", Path(clip).stat().st_size, size_before)

# 没设置区间时原样返回，不产生临时目录
same_paths, same_infos, no_dir, no_count, no_note = mc.trim_segments(
    [clip], [clip_info], [(0, 0)], FFMPEG, FFPROBE)
check("无裁剪：路径原样返回", same_paths[0], clip)
check("无裁剪：不建临时目录", no_dir, None)
check("无裁剪：计数为 0", no_count, 0)

# 精确裁剪（重编码）：时长应严格等于区间长度
exact_base = mc.select_base_spec([clip_info])
paths2, infos2, dir2, indices2, note2 = mc.prepare_selective(
    [clip], [clip_info], FFMPEG, FFPROBE, exact_base, crf=16, preset="veryfast",
    trims=[(0.5, 1.5)])
near("精确裁剪：时长 1.0 秒", infos2[0].video_duration, 1.0, 0.12)
check("精确裁剪：这一段被重编码", indices2, [0])
check_true("精确裁剪：说明里提到裁剪", "裁剪" in note2)

# ============ 5. GUI 端到端 ============
print("\n--- 5. GUI 端到端（带裁剪的合并） ---")
root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None
app.open_folder_var.set(False)
app.archive_var.set(False)
app.mode_var.set("lossless")
app.output_dir_var.set(str(OUT))
app.unify_output_var.set(True)

clips = [make_clip("合集01.mp4", 2.0), make_clip("合集02.mp4", 2.0)]
app.paths = list(clips)
app.infos = {p: probe(p, FFPROBE) for p in clips}
app.probe_pending = set()
app.probe_running = False
app.refresh_list()

# 裁剪标记 + 摘要
app.trims[clips[0]] = (1.0, 2.0)
app.refresh_list()
check("裁剪区间不再单独占列", "trim" in app.tree["columns"], False)
check("设了裁剪的素材文件名前有 ✂", app.tree.set("1", "name"),
      "✂ " + Path(clips[0]).name)
check("没设置的素材没有标记", app.tree.set("2", "name"), Path(clips[1]).name)
check("悬停提示能给出区间（时:分:秒:帧）",
      app._trim_text(clips[0], app.infos[clips[0]]), "00:00:01:00-00:00:02:00")
check("没设裁剪时提示为空", app._trim_text(clips[1], app.infos[clips[1]]), "")

pair_note = app._trim_note([app.infos[p] for p in clips],
                           [app._trim_pair(p) for p in clips])
check_true("摘要提到裁剪段数", "1 个素材" in pair_note, pair_note)

# 输入框校验逻辑（对话框的「确定」按钮走的就是这个方法）
ok = app.apply_trim_inputs(clips[0], "0:01:30", "0:01:40")
check("开始时间超出片长：拒绝", ok, False)
check("开始时间超出片长：原区间不变", app.trims.get(clips[0]), (1.0, 2.0))
ok = app.apply_trim_inputs(clips[0], "0:02", "0:01")
check("结束早于开始：拒绝", ok, False)
ok = app.apply_trim_inputs(clips[0], "1:23", "abc")
check("时间格式错误：拒绝", ok, False)
ok = app.apply_trim_inputs(clips[0], "0:00", "9:00")
check("结束超出片长：自动收到片尾（等于整段）", app.trims.get(clips[0]), None)
app.trims[clips[0]] = (1.0, 2.0)
ok = app.apply_trim_inputs(clips[0], "0.5", "1.5")
check("正常输入被接受", ok, True)
check("正常输入的区间", app.trims.get(clips[0]), (0.5, 1.5))
app.trims[clips[0]] = (1.0, 2.0)
app.refresh_list()

# 区间超出片长时任务层会自动放弃
task_probe = vm.MergeTask(
    paths=list(clips), names=[Path(p).name for p in clips], output=str(OUT / "x.mp4"),
    mode="lossless", crf=0, preset="medium", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
    expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG, ffprobe=FFPROBE,
    trims=[(5.0, 9.0), (0.0, 0.0)])
check("任务素材可重新体检", app._prepare_task_sources(task_probe), True)
check("越界区间被自动放弃", task_probe.trims, [(0.0, 0.0), (0.0, 0.0)])

# 正式跑一次带裁剪的合并：两段各取 1 秒 → 输出约 2 秒
infos = [probe(p, FFPROBE) for p in clips]
base_spec = mc.select_base_spec(infos)
flags = [mc.needs_reencode(info, base_spec) for info in infos]
task = vm.MergeTask(
    paths=list(clips), names=[Path(p).name for p in clips],
    output=str(OUT / "裁剪成品.mp4"), mode="lossless", crf=16, preset="veryfast",
    use_nvenc=False, base_spec=base_spec,
    reencoded=[i for i, (need, _) in enumerate(flags) if need], flags=flags,
    infos=list(infos), source_size=sum(Path(p).stat().st_size for p in clips),
    expected_duration=mc.expected_output_duration(infos),
    expected_frames=sum(i.real_frames for i in infos),
    ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG, ffprobe=FFPROBE,
    label="裁剪成品",
    trims=[(1.0, 2.0), (1.0, 2.0)], trim_mode="copy",
)
task.via_single = True
task.status = "执行中"
app.tasks.append(task)
app._refresh_task_rows()
# 测试环境没有 mainloop，所以 worker 直接在主线程序跑，
# 收尾的 after 回调靠 update() 冲刷（从子线程调 after 会报 not in main loop）。
app._launch_task(task, single=True, background=False)

deadline = time.time() + 120
while time.time() < deadline:
    root.update()
    if task.status in ("完成", "完成·自检异常", "失败", "已取消"):
        break
    time.sleep(0.05)
for _ in range(5):
    root.update()
    time.sleep(0.02)

check("带裁剪的合并：状态完成", task.status, "完成")
check("带裁剪的合并：自检通过", task.verified, True)
near("裁剪后预期时长 = 2 秒", task.effective_duration, 2.0, 0.6)
out_info = probe(task.output, FFPROBE)
near("输出文件实际时长 ≈ 2 秒", out_info.video_duration, 2.0, 0.6)
check_true("输出明显短于原素材总长 4 秒", out_info.video_duration < 3.2, out_info.video_duration)
check_true("对比栏说明已按裁剪区间截取", "裁剪" in app.compare_var.get(), app.compare_var.get()[:120])
check("素材原文件仍在", all(Path(p).exists() for p in clips), True)

# 对话框本身能正常构建（把模态等待换成空操作，便于无人值守检查）
app.root.wait_window = lambda _win=None: None
app.open_trim_dialog(0)
app.root.update()
dialogs = [w for w in app.root.winfo_children()
           if isinstance(w, tk.Toplevel) and w.title() == "裁剪区间"]
check("裁剪对话框能构造出来", len(dialogs), 1)
for win in dialogs:
    try:
        win.grab_release()
    except tk.TclError:
        pass
    win.destroy()
app.root.update()

# ============ 7. 裁剪任务不自动删素材 ============
print("\n--- 7. 裁剪过的任务保留素材 ---")
check_true("任务记下了裁剪后的时长", task.effective_duration > 0, task.effective_duration)
app.auto_delete_var.set(True)  # 在自动删除开启的前提下验证裁剪素材被保留
_real_auto_delete(app, task, True)
check("自检通过也不会删裁剪素材", all(Path(p).exists() for p in clips), True)
check_true("日志说明保留素材", "已保留素材" in app.log_text.get("1.0", "end"))

# ============ 6. 队列持久化 ============
print("\n--- 6. 裁剪信息随队列保存 ---")
record = app._task_to_dict(task)
check("落盘包含 trims", record["trims"], [[1.0, 2.0], [1.0, 2.0]])
check("落盘包含切割方式", record["trim_mode"], "copy")
restored = app._task_from_dict(record)
check("恢复后 trims 一致", restored.trims, [(1.0, 2.0), (1.0, 2.0)])
check("恢复后切割方式一致", restored.trim_mode, "copy")
check("恢复后保留裁剪后预期", (restored.effective_duration, restored.effective_frames),
      (task.effective_duration, task.effective_frames))

# ============ 8. 精确到帧的端到端 ============
print("\n--- 8. 精确到帧（重编码）端到端 ---")
exact_task = vm.MergeTask(
    paths=list(clips), names=[Path(p).name for p in clips],
    output=str(OUT / "精确成品.mp4"), mode="lossless", crf=16, preset="veryfast",
    use_nvenc=False, base_spec=mc.select_base_spec(infos),
    reencoded=[], flags=[], infos=list(infos),
    source_size=sum(Path(p).stat().st_size for p in clips),
    expected_duration=mc.expected_output_duration(infos),
    expected_frames=sum(i.real_frames for i in infos),
    ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG, ffprobe=FFPROBE,
    label="精确成品",
    trims=[(0.5, 1.5), (0.5, 1.5)], trim_mode="exact",
)
exact_task.via_single = True
exact_task.status = "执行中"
app.tasks.append(exact_task)
app._refresh_task_rows()
app._launch_task(exact_task, single=True, background=False)
deadline = time.time() + 180
while time.time() < deadline:
    root.update()
    if exact_task.status in ("完成", "完成·自检异常", "失败", "已取消"):
        break
    time.sleep(0.05)
for _ in range(5):
    root.update()
    time.sleep(0.02)

check("精确裁剪：状态完成", exact_task.status, "完成")
check("精确裁剪：自检通过", exact_task.verified, True)
near("精确裁剪：预期时长 2 秒", exact_task.effective_duration, 2.0, 0.25)
exact_out = probe(exact_task.output, FFPROBE)
near("精确裁剪：输出时长 2 秒", exact_out.video_duration, 2.0, 0.25)
check_true("精确裁剪：这一段确实重编码过", exact_task.reencoded != [], exact_task.reencoded)

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
root.destroy()
sys.exit(1 if FAILS else 0)
