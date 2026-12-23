# -*- coding: utf-8 -*-
"""画面比例（剪映那套 16:9 / 9:16 / 2.35:1 …）的回归测试。

覆盖：比例→画布尺寸的换算、select_base_spec / select_h264_spec 的分支、
任务的落盘往返、设置页下拉框的取值，以及一次真实的「按 16:9 统一」合并。
"""
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_ratio_{os.getpid()}.json")
TASKS = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS.exists():
    TASKS.unlink()

import tkinter as tk  # noqa: E402
from tkinter import ttk  # noqa: E402
import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def info(width, height, sar="1:1", codec="h264", fps=30.0):
    return mc.MediaInfo(
        path=f"D:/x/{width}x{height}.mp4", duration=10.0, width=width, height=height,
        video_codec=codec, audio_codec="aac", fps=fps, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, format_duration=10.0, video_duration=10.0,
        audio_duration=10.0, video_time_base="1/90000", sar=sar,
    )


print("=== 1. 比例 → 画布尺寸 ===")
wide = [info(2524, 1080), info(1920, 1080)]
check("2524x1080 + 1920x1080 选 16:9 -> 1920x1080",
      mc.canvas_size_for_ratio(wide, "16:9"), (1920, 1080))
check("选 4:3 -> 1440x1080", mc.canvas_size_for_ratio(wide, "4:3"), (1440, 1080))
check("选 2:1 -> 2160x1080", mc.canvas_size_for_ratio(wide, "2:1"), (2160, 1080))
check("选 2.35:1 -> 2538x1080", mc.canvas_size_for_ratio(wide, "2.35:1"), (2538, 1080))
check("选 1.85:1 -> 1998x1080", mc.canvas_size_for_ratio(wide, "1.85:1"), (1998, 1080))
check("选 1:1 -> 1080x1080", mc.canvas_size_for_ratio(wide, "1:1"), (1080, 1080))
check("选 5.8寸 -> 1080x2340", mc.canvas_size_for_ratio(wide, "5.8寸"), (1080, 2340))
portrait = [info(1080, 1920), info(704, 1248)]
check("竖屏素材选 9:16 -> 1080x1920",
      mc.canvas_size_for_ratio(portrait, "9:16"), (1080, 1920))
mixed = [info(2524, 1080), info(1080, 1920)]
check("横竖混排选 9:16 也是 1080x1920",
      mc.canvas_size_for_ratio(mixed, "9:16"), (1080, 1920))
check("自定义尺寸 custom:1920x1080",
      mc.canvas_size_for_ratio(wide, "custom:1920x1080"), (1920, 1080))
check("自定义比例 custom:21:9 -> 2520x1080",
      mc.canvas_size_for_ratio(wide, "custom:21:9"), (2520, 1080))
check("自定义写全角乘号也能认",
      mc.canvas_size_for_ratio(wide, "custom:1920×1080"), (1920, 1080))
check("适应原始 = 取最大面积那段（2524x1080）",
      mc.canvas_size_for_ratio(wide, "auto"), (2524, 1080))
check("认不出来的自定义返回 None", mc.parse_canvas_ratio("custom:abc"), None)
check("空串按适应原始处理", mc.parse_canvas_ratio(""), ("auto", None))

print("\n=== 2. base_spec 的分支 ===")
base = mc.select_base_spec(wide, unify_canvas=True, canvas_ratio="16:9")
check("指定 16:9 时画布 1920x1080", (base["width"], base["height"]), (1920, 1080))
check("标记为 canvas（等比缩放 + 补黑边）", base.get("canvas"), True)
check("记下用了哪个比例", base.get("canvas_ratio"), "16:9")
flags = [mc.needs_reencode(i, base)[0] for i in wide]
check("2524x1080 需要重编码、1920x1080 不用", flags, [True, False])
base_auto = mc.select_base_spec(wide, unify_canvas=True, canvas_ratio="auto")
check("适应原始：仍是最宽的 2524x1080",
      (base_auto["width"], base_auto["height"]), (2524, 1080))
base_off = mc.select_base_spec(wide, unify_canvas=False, canvas_ratio="16:9")
check("指定比例时忽略「统一画面」开关（用户选了比例就是想要统一）",
      (base_off["width"], base_off["height"]), (1920, 1080))
same = [info(1920, 1080), info(1920, 1080)]
base_same = mc.select_base_spec(same, unify_canvas=True, canvas_ratio="auto")
check("全同尺寸 + 适应原始：不带画布（纯流复制）",
      ("width" in base_same, base_same.get("canvas")), (False, None))

h264 = mc.select_h264_spec(wide, canvas_ratio="9:16")
check("H264 模式也能按比例定画布", (h264["width"], h264["height"]), (1080, 1920))
check("H264 模式仍强制全部重编码", h264.get("force_all"), True)

print("\n=== 3. 任务落盘往返 ===")
task_obj = vm.MergeTask(
    paths=["D:/x/a.mp4"], names=["a.mp4"], output="D:/out/a.mp4",
    mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[], source_size=0, expected_duration=1.0,
    expected_frames=30, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
    label="a.mp4", canvas_ratio="2.35:1",
)
record = vm.VideoMergerApp._task_to_dict(object.__new__(vm.VideoMergerApp), task_obj)
check("落盘带上画面比例", record.get("canvas_ratio"), "2.35:1")
record.pop("canvas_ratio")
back = vm.VideoMergerApp._task_from_dict(object.__new__(vm.VideoMergerApp), record)
check("老队列文件缺这个键时按适应原始", back.canvas_ratio, "auto")

print("\n=== 4. 设置页下拉框 ===")
root = tk.Tk()
root.withdraw()
combo = ttk.Combobox(
    root, values=[label for label, _ in vm.CANVAS_RATIO_CHOICES], state="readonly",
)
combo.pack()
check("下拉项数量和剪映一致", len(vm.CANVAS_RATIO_CHOICES), 11)
check("第一项是适应（原始）", vm.CANVAS_RATIO_CHOICES[0][0], "适应（原始）")
check("包含 16:9 / 9:16 / 2.35:1 / 5.8寸",
      [v for _, v in vm.CANVAS_RATIO_CHOICES][2:],
      ["16:9", "4:3", "2.35:1", "2:1", "1.85:1", "9:16", "3:4", "5.8寸", "1:1"])
check("配置值能还原成显示文字", vm.ratio_label("9:16"), "9:16（抖音）")
check("自定义能显示成文字", vm.ratio_label("custom:1920x1080"), "自定义（1920x1080）")
check("文字能还原成配置值", vm.ratio_spec_from_label("16:9（西瓜视频）"), "16:9")

saved = {}
vm.save_config = lambda data: saved.update(data)
shell = types.SimpleNamespace(
    canvas_ratio="auto", canvas_ratio_var=tk.StringVar(value="适应（原始）"),
    config={"canvas_ratio": "auto"}, settings_win=None, root=root,
)
shell.on_canvas_ratio_changed = types.MethodType(vm.VideoMergerApp.on_canvas_ratio_changed, shell)
shell.canvas_ratio_var.set("2.35:1")
shell.on_canvas_ratio_changed()
check("选 2.35:1 后配置值更新", shell.canvas_ratio, "2.35:1")
check("顺手落盘", saved.get("canvas_ratio"), "2.35:1")

asked = []
vm.simpledialog.askstring = lambda *a, **k: "1920x1080"
shell.canvas_ratio_var.set("自定义…")
shell.on_canvas_ratio_changed()
check("自定义 1920x1080 生效", shell.canvas_ratio, "custom:1920x1080")
check("自定义显示成文字", shell.canvas_ratio_var.get(), "自定义（1920x1080）")

warned = []
vm.messagebox.showwarning = lambda *a, **k: warned.append(a)
vm.simpledialog.askstring = lambda *a, **k: "乱填的"
shell.canvas_ratio_var.set("自定义…")
shell.on_canvas_ratio_changed()
check("乱填的不会覆盖旧设置", shell.canvas_ratio, "custom:1920x1080")
check("乱填会提示一句", bool(warned), True)
root.destroy()

print("\n=== 5. 端到端：两段不同尺寸按 16:9 合并 ===")
work = Path(tempfile.mkdtemp(prefix="vm_ratio_e2e_"))


def make_clip(path, w, h, color):
    subprocess.run(
        [FFMPEG, "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:r=30:d=2",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )


clip_a = work / "宽屏.mp4"
clip_b = work / "小屏.mp4"
make_clip(clip_a, 640, 270, "red")     # 2.37:1，近似宽银幕
make_clip(clip_b, 320, 180, "green")   # 16:9

infos = [mc.probe(str(clip_a), FFPROBE), mc.probe(str(clip_b), FFPROBE)]
base_e2e = mc.select_base_spec(infos, unify_canvas=True, canvas_ratio="16:9")
check("端到端画布按 16:9 定（短边取 270）", (base_e2e["width"], base_e2e["height"]), (480, 270))
prepared, prepared_infos, workdir, indices, note = mc.prepare_selective(
    [str(clip_a), str(clip_b)], infos, FFMPEG, FFPROBE, base_e2e,
    crf=30, preset="ultrafast", scale_mode="canvas",
)
out = work / "合并.mp4"
lst = work / "list.txt"
mc.write_concat_list(prepared, str(lst),
                     [i.video_duration for i in prepared_infos], prepared_infos)
res = subprocess.run(mc.build_lossless_cmd(prepared, str(out), FFMPEG, str(lst), prepared_infos),
                     capture_output=True, text=True, errors="replace")
check("合并成功", res.returncode, 0)
final = mc.probe(str(out), FFPROBE)
check("成片尺寸 = 16:9 画布", (final.width, final.height), (480, 270))
check("成片时长 ≈ 4 秒", abs(final.video_duration - 4.0) < 0.25, True)
print(f"   成片 {final.width}x{final.height} {final.video_duration:.2f}s -> {out}")

print(f"\n===== {len(OKS)} 通过 / {len(FAILS)} 失败 =====")
for name in FAILS:
    print("失败:", name)
sys.exit(1 if FAILS else 0)
