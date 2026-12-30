# -*- coding: utf-8 -*-
"""片段替换（原片 + 替换片段 + 时间段 → 新视频）功能测试。

覆盖：
1. 方案校验：时间非法、文件不存在、输出撞名一律拒绝
2. 段组装：中间替换=3 段；从头替换 / 换到结尾=2 段；整段替换=1 段
3. 真实 FFmpeg：快速（无损切割）与精确（重编码）两种模式的实际成片
4. 画面核对：替换区间的画面确实换成了替换片段（用像素采样判断）
5. 任务链路：is_replace 落盘还原、自动删素材对替换任务一律跳过
6. 对话框能正常构造
"""
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG, FFPROBE  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_replace_{os.getpid()}.json")
os.environ["VIDEOMERGER_AUDIT"] = os.path.join(
    tempfile.gettempdir(), f"vm_audit_replace_{os.getpid()}.jsonl")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merge_core import probe  # noqa: E402



WARN = []
vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askopenfilename = lambda **k: ""
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: WARN.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: WARN.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: WARN.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True
_REAL_AUTO_DELETE = vm.VideoMergerApp._auto_delete_sources
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
_REAL_LAUNCH = vm.VideoMergerApp._launch_task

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
    print(f"{'OK ' if ok else '!! '}{label}: {float(got):.3f} (期望 {want:.3f} ±{tol:.2f})")


def run(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        print("ffmpeg 失败：", " ".join(cmd), result.stderr[-500:])
        raise SystemExit(1)


WORK = Path(tempfile.mkdtemp(prefix="vm_replace_"))
SRC = WORK / "src"
OUT = WORK / "out"
SRC.mkdir(parents=True)
OUT.mkdir(parents=True)


def make_video(name, seconds, source=None):
    """默认生成彩条测试画面（testsrc）；source 传 color=red 之类可换画面。"""
    path = SRC / name
    video_src = source or f"testsrc=size=320x240:rate=25:duration={seconds}"
    run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", video_src,
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
        "-c:a", "aac", "-shortest", str(path),
    ])
    return str(path)


def sample_rgb(path, at, x=0, y=0):
    """取某一时刻的某一帧、某个像素（默认左上角），用来判断这段画面是谁。"""
    result = subprocess.run(
        [FFMPEG, "-y", "-loglevel", "error", "-nostdin", "-i", path,
         "-ss", f"{at:.3f}", "-frames:v", "1", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        capture_output=True,
    )
    data = result.stdout
    offset = (y * 320 + x) * 3
    if len(data) >= offset + 3:
        return (data[offset], data[offset + 1], data[offset + 2])
    return None


def is_red(rgb):
    return bool(rgb) and rgb[0] > 150 and rgb[1] < 110 and rgb[2] < 110


ORIG = make_video("原片.mp4", 4.0)
CLIP = make_video("替换片段.mp4", 1.0, source="color=c=red:size=320x240:rate=25:duration=1")
ORIG_INFO = probe(ORIG, FFPROBE)
CLIP_INFO = probe(CLIP, FFPROBE)

# ============ 1. GUI 与方案校验 ============
print("\n--- 1. 方案校验 ---")
root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None
app.open_folder_var.set(False)
app.archive_var.set(False)
app.mode_var.set("lossless")
app.output_dir_var.set(str(OUT))
app.unify_output_var.set(True)
app.auto_delete_var.set(True)
app.paths = [ORIG]
app.infos = {ORIG: ORIG_INFO}
app.probe_pending = set()
app.probe_running = False
app.refresh_list()


def plan_error(label, **kwargs):
    args = {
        "orig": ORIG, "clip": CLIP, "start": "1", "end": "2",
        "output": str(OUT / "结果.mp4"), "mode": "copy",
    }
    args.update(kwargs)
    try:
        app.build_replace_plan(
            args["orig"], args["clip"], args["start"], args["end"],
            args["output"], mode=args["mode"],
        )
    except ValueError as exc:
        check_true(label, True, str(exc))
        return str(exc)
    (FAILS).append(label)
    print(f"!! {label}: 本该被拒绝，却通过了")
    return ""


plan_error("开始晚于结束：拒绝", start="3", end="2")
plan_error("开始等于结束：拒绝", start="2", end="2")
plan_error("开始超出片长：拒绝", start="9", end="10")
plan_error("时间乱写：拒绝", start="abc", end="2")
plan_error("原片不存在：拒绝", orig=str(SRC / "没有这个.mp4"))
plan_error("替换片段不存在：拒绝", clip=str(SRC / "也没有.mp4"))
plan_error("输出撞原片：拒绝", output=ORIG)
plan_error("输出撞片段：拒绝", output=CLIP)

mid = app.build_replace_plan(ORIG, CLIP, "1", "2", str(OUT / "中间替换.mp4"))
check("中间替换：三段", len(mid["paths"]), 3)
check("中间替换：顺序 原片/片段/原片", mid["paths"], [ORIG, CLIP, ORIG])
check("中间替换：裁剪区间", mid["trims"], [(0.0, 1.0), (0.0, 0.0), (2.0, 0.0)])

# 剪映风格时间码：时:分:秒:帧（帧号按该片帧率换算）
check("时间码：25fps 第 3 帧", vm.format_timecode(113.12, 25), "00:01:53:03")
check("时间码：整秒帧号为 00", vm.format_timecode(5.0, 25), "00:00:05:00")
check("时间码：小数秒换算成帧", vm.format_timecode(1.5, 25), "00:00:01:12")
check("时间码：超过一小时", vm.format_timecode(3723.0, 25), "01:02:03:00")
check("时间码：30fps 半秒 = 第 15 帧", vm.format_timecode(0.5, 30), "00:00:00:15")
check("时间码解析：00:01:53:03", round(vm.parse_timecode("00:01:53:03", 25), 3), 113.12)
check("时间码解析：帧号越界被拒", vm.parse_timecode("00:00:01:30", 25), None)
check("时间码解析：全角冒号", round(vm.parse_timecode("00：00：05：12", 25), 3), 5.48)
check("时间码解析：仍支持 1:30.5", vm.parse_timecode("1:30.5", 25), 90.5)
check("时间码解析：四段齐全才按帧算", vm.parse_timecode("00:00:02", 25), 2.0)
check("时间解析：1:30.5", vm.parse_clock("1:30.5"), 90.5)
check("时间解析：90.4 秒", vm.parse_clock("90.4"), 90.4)

frac = app.build_replace_plan(ORIG, CLIP, "1.4", "2.6", str(OUT / "小数替换.mp4"))
check("小数时间：头段裁到 1.4", frac["trims"][0], (0.0, 1.4))
check("小数时间：尾段从 2.6 开始", frac["trims"][2], (2.6, 0.0))
near("小数时间：预期时长 3.8 秒", frac["expected_duration"], 3.8, 0.15)

# 剪映风格时间码输入：00:00:01:12 = 1 秒 12 帧（25fps → 1.48 秒）
tc = app.build_replace_plan(
    ORIG, CLIP, "00:00:01:12", "00:00:02:12", str(OUT / "时间码替换.mp4"))
check("时间码：头段 1.48 秒", tc["trims"][0], (0.0, 1.48))
check("时间码：尾段从 2.48 秒", tc["trims"][2], (2.48, 0.0))
check("时间码：原片帧率被带进方案", tc["orig_fps"], ORIG_INFO.fps)
check("中间替换：模式固定无损拼接", mid["mode"], "lossless")
check("中间替换：基准规格取原片宽", mid["base_spec"]["width"], ORIG_INFO.width)
near("中间替换：预期时长 4 秒", mid["expected_duration"], 4.0, 0.15)
check("中间替换：源体积只算一次原片", mid["source_size"],
      Path(ORIG).stat().st_size + Path(CLIP).stat().st_size)

head = app.build_replace_plan(ORIG, CLIP, "0", "2", str(OUT / "从头替换.mp4"))
check("起点为 0：两段", head["paths"], [CLIP, ORIG])
check("起点为 0：不再有头段裁剪", head["trims"], [(0.0, 0.0), (2.0, 0.0)])

tail = app.build_replace_plan(ORIG, CLIP, "3", "", str(OUT / "换到结尾.mp4"))
check("结束留空：换到片尾，两段", tail["paths"], [ORIG, CLIP])
check("结束留空：尾段不参与", tail["trims"], [(0.0, 3.0), (0.0, 0.0)])

whole = app.build_replace_plan(ORIG, CLIP, "0", "4", str(OUT / "整段替换.mp4"))
check("整段替换：只剩片段", whole["paths"], [CLIP])
near("整段替换：预期时长 = 片段时长", whole["expected_duration"], 1.0, 0.1)

# 替换片段规格与原片不同时必须重编码，原片两段不许被动
check("原片不需要重编码", [flag[0] for flag in mid["flags"][::2]], [False, False])

# ============ 2. 建任务 / 持久化 / 自动删素材 ============
print("\n--- 2. 任务链路 ---")
app.auto_delete_var.set(True)
launched = []
app._launch_task = lambda task, single=True, background=True: launched.append(task)
task = app.start_replace(mid)
app._launch_task = _REAL_LAUNCH.__get__(app)
check("建任务：入队", task in app.tasks, True)
check("建任务：进了执行队列", launched, [task])
check("建任务：标记为替换任务", task.is_replace, True)
check("建任务：画幅按等比缩放加边", task.scale_mode, "canvas")
check("建任务：状态执行中", task.status, "执行中")
check_true("建任务：说明里写清替换范围", "片段替换" in getattr(task, "replace_note", ""),
           getattr(task, "replace_note", ""))

record = app._task_to_dict(task)
check("落盘：is_replace", record["is_replace"], True)
check("落盘：scale_mode", record["scale_mode"], "canvas")
restored = app._task_from_dict(record)
check("还原：仍是替换任务", restored.is_replace, True)
check("还原：还原裁剪区间", restored.trims, [(0.0, 1.0), (0.0, 0.0), (2.0, 0.0)])

before = {p: Path(p).stat().st_size for p in (ORIG, CLIP)}
_REAL_AUTO_DELETE(app, task, True)
check_true("替换任务不删素材（原片还在）", Path(ORIG).is_file())
check_true("替换任务不删素材（片段还在）", Path(CLIP).is_file())
check("素材大小没变", {p: Path(p).stat().st_size for p in (ORIG, CLIP)}, before)

# ============ 3. 真实成片：快速模式 ============
print("\n--- 3. 快速模式成片（无损切割） ---")


def run_replace(plan):
    """建任务后在工作线程外（主线程）跑完，便于无人值守检查。"""
    app._launch_task = lambda t, single=True, background=True: None
    new_task = app.start_replace(plan)
    app._launch_task = _REAL_LAUNCH.__get__(app)
    app._launch_task(new_task, single=True, background=False)
    deadline = time.time() + 240
    while time.time() < deadline:
        root.update()
        if new_task.status in ("完成", "完成·自检异常", "失败", "已取消"):
            break
        time.sleep(0.05)
    for _ in range(5):
        root.update()
        time.sleep(0.02)
    return new_task


fast_plan = app.build_replace_plan(ORIG, CLIP, "1", "2", str(OUT / "快速替换.mp4"), mode="copy")
fast_task = run_replace(fast_plan)

check("快速替换：完成", fast_task.status, "完成")
check("快速替换：自检通过", fast_task.verified, True)
out_info = probe(fast_task.output, FFPROBE)
near("快速替换：成片时长 ≈ 4 秒", out_info.video_duration, 4.0, 0.35)
near("快速替换：任务记录的有效时长", fast_task.effective_duration, 4.0, 0.35)
check_true("快速替换：成片存在", Path(fast_task.output).is_file())
check_true("替换区间内画面已变成红色片段", is_red(sample_rgb(fast_task.output, 1.5)),
           sample_rgb(fast_task.output, 1.5))
check_true("替换区间前的画面还是原片", not is_red(sample_rgb(fast_task.output, 0.4)),
           sample_rgb(fast_task.output, 0.4))
check_true("替换区间后的画面还是原片", not is_red(sample_rgb(fast_task.output, 3.0)),
           sample_rgb(fast_task.output, 3.0))
check_true("成片比原片加片段的总长 5 秒短", out_info.video_duration < 4.6,
           out_info.video_duration)
check("素材原文件仍在", (Path(ORIG).is_file(), Path(CLIP).is_file()), (True, True))
check_true("对比栏说明这次是片段替换", "片段替换" in app.compare_var.get(),
           app.compare_var.get()[:150])
check("快速替换：整秒切口正好在关键帧上，不报偏差", fast_task.trim_drift, "")

# ============ 4. 真实成片：精确模式 ============
print("\n--- 4. 精确模式成片（保留段重编码） ---")
exact_plan = app.build_replace_plan(ORIG, CLIP, "1.4", "2.6", str(OUT / "精确替换.mp4"), mode="exact")
check("精确模式：trim_mode=exact", exact_plan["trim_mode"], "exact")
exact_task = run_replace(exact_plan)

check("精确替换：完成", exact_task.status, "完成")
check("精确替换：自检通过", exact_task.verified, True)
exact_info = probe(exact_task.output, FFPROBE)
near("精确替换：成片时长 ≈ 3.8 秒（小数时间也精确）", exact_info.video_duration, 3.8, 0.15)
check_true("精确替换：切口前仍是原片", not is_red(sample_rgb(exact_task.output, 1.2)),
           sample_rgb(exact_task.output, 1.2))
check_true("精确替换：切口之后是片段", is_red(sample_rgb(exact_task.output, 1.6)),
           sample_rgb(exact_task.output, 1.6))
check_true("精确替换：尾部仍是原片", not is_red(sample_rgb(exact_task.output, 3.0)),
           sample_rgb(exact_task.output, 3.0))
check_true("精确替换：接缝处没有重复帧（第 1.4 秒还没换、1.5 秒已换）",
           (not is_red(sample_rgb(exact_task.output, 1.35)))
           and is_red(sample_rgb(exact_task.output, 1.45)),
           (sample_rgb(exact_task.output, 1.35), sample_rgb(exact_task.output, 1.45)))
check_true("精确替换：没有切口偏差提示", not exact_task.trim_drift, exact_task.trim_drift)

# 快速（无损切割）模式下切口只能对齐关键帧：必须明确提示偏差，而不是悄悄留重复帧
print("\n--- 4b. 快速模式切口偏差提醒 ---")
rough_plan = app.build_replace_plan(ORIG, CLIP, "1.2", "2.7", str(OUT / "快速偏差.mp4"), mode="copy")
rough_task = run_replace(rough_plan)
check("快速模式：完成", rough_task.status in ("完成", "完成·自检异常"), True)
check_true("快速模式：给出了切口偏差提示", bool(rough_task.trim_drift), rough_task.trim_drift)
check_true("快速模式：提示里点名关键帧并建议精确模式",
           "关键帧" in rough_task.trim_drift and "精确" in rough_task.trim_drift,
           rough_task.trim_drift)

# ============ 5. 规格不同的替换片段（自动对齐到原片） ============
print("\n--- 5. 替换片段分辨率/画幅不同 ---")
BIG = make_video(
    "大片段.mp4", 1.0,
    source="color=c=blue:size=640x360:rate=25:duration=1",
)
BIG_INFO = probe(BIG, FFPROBE)
big_plan = app.build_replace_plan(ORIG, BIG, "1", "2", str(OUT / "异规格替换.mp4"), mode="copy")
check("异规格：片段被判定需要重编码", 1 in big_plan["reencoded"], True)
check("异规格：基准宽高仍是原片", (big_plan["base_spec"]["width"], big_plan["base_spec"]["height"]),
      (ORIG_INFO.width, ORIG_INFO.height))
big_task = run_replace(big_plan)
check("异规格替换：完成", big_task.status, "完成")
check("异规格替换：自检通过", big_task.verified, True)
big_out = probe(big_task.output, FFPROBE)
check("异规格替换：成片分辨率跟原片一致", (big_out.width, big_out.height),
      (ORIG_INFO.width, ORIG_INFO.height))
near("异规格替换：成片时长 ≈ 4 秒", big_out.video_duration, 4.0, 0.35)
center = sample_rgb(big_task.output, 1.5, x=ORIG_INFO.width // 2, y=ORIG_INFO.height // 2)
check_true("异规格替换：画面中心是蓝色片段（等比填充没拉伸变形）",
           bool(center) and center[2] > 150 and center[0] < 120,
           center)

# ============ 6. 对话框 ============
print("\n--- 6. 片段替换对话框 ---")
app.root.wait_window = lambda _win=None: None
app.open_replace_dialog()
app.root.update()
dialogs = [w for w in app.root.winfo_children()
           if isinstance(w, tk.Toplevel) and w.title() == "片段替换"]
check("替换对话框能构造出来", len(dialogs), 1)
if dialogs:
    texts = []

    def collect(widget):
        for child in widget.winfo_children():
            if "text" in child.keys():
                try:
                    texts.append(child.cget("text"))
                except tk.TclError:
                    pass
            collect(child)

    collect(dialogs[0])
    check_true("对话框标题文字在", any("片段替换" == t for t in texts), texts[:4])
    check_true("对话框默认选中「精确」（避免接缝重复帧）",
               any("帧级准确" in t for t in texts), texts)
    check_true("对话框提示时间码格式（时:分:秒:帧）",
               any("时:分:秒:帧" in t for t in texts), texts)
    dialogs[0].destroy()

print("\n" + "=" * 50)
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for name in FAILS:
        print("  失败：" + name)
sys.exit(1 if FAILS else 0)
