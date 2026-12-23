# -*- coding: utf-8 -*-
"""统一画面尺寸（补黑边）的单元 + 端到端测试。

覆盖：
  · 画布尺寸按面积投票定横竖，不出现 1920x1920 方框
  · 全同尺寸批次不触发任何重编码（零损失不变）
  · unify=False 保持旧的"横竖混排直接拼"行为
  · 非方形像素（SAR）在统一模式下也会被拉平
  · canvas 命令确实是 force_original_aspect_ratio=decrease + pad 黑边
  · 端到端：横屏+竖屏+另一横屏合并后输出尺寸统一、时长正确、竖屏段有黑边
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_unify_{os.getpid()}.json")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import merge_core as mc  # noqa: E402
from merge_core import MediaInfo, probe  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_unify_"))
OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)
    return r


def make_clip(path, w, h, seconds=2.0, sar=None):
    vf = ["testsrc=size=%dx%d:rate=25:duration=%s" % (w, h, seconds)]
    if sar:
        vf.append(f"setsar={sar}")
    run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", vf[0],
        "-vf", ",".join(vf[1:]) or "null",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-g", "25", str(path),
    ])
    return str(path)


def fake_info(w, h, codec="h264", fps=25.0, pix="yuv420p", sar="1:1", path="x.mp4"):
    return MediaInfo(
        path=path, duration=2.0, width=w, height=h, video_codec=codec,
        audio_codec=None, fps=fps, pix_fmt=pix, sample_rate=None, channels=None,
        sar=sar,
    )


print("--- A. 画布尺寸：面积投票 ---")
check("竖屏多数：取最大竖屏的尺寸",
      mc.pick_canvas_size([fake_info(1080, 1920), fake_info(720, 1280), fake_info(1920, 1080)]),
      (1080, 1920))
check("横屏多数：取最大横屏的尺寸",
      mc.pick_canvas_size([fake_info(1920, 1080), fake_info(1280, 720), fake_info(1080, 1920)]),
      (1920, 1080))
check("4:3 与 16:9 同批：取面积大的 16:9，不取 1440x1080",
      mc.pick_canvas_size([fake_info(1920, 1080), fake_info(1440, 1080)]), (1920, 1080))
check("奇数分辨率收到偶数",
      mc.pick_canvas_size([fake_info(736, 414)]), (736, 414))
check("空列表兜底 1920x1080", mc.pick_canvas_size([]), (1920, 1080))

print("\n--- B. select_base_spec 开关语义 ---")
mixed = [fake_info(1080, 1920, path="a.mp4"), fake_info(1920, 1080, path="b.mp4"),
         fake_info(1080, 1920, path="c.mp4")]
off = mc.select_base_spec(mixed, unify_canvas=False)
check_true("unify=False：横竖混排不设宽高（旧行为）",
           "width" not in off and "height" not in off, off)
on = mc.select_base_spec(mixed, unify_canvas=True)
check("unify=True：画布按多数派竖屏", (on.get("width"), on.get("height")), (1080, 1920))
check("unify=True：打上 canvas 标记", on.get("canvas"), True)

same = [fake_info(640, 360, path="a.mp4"), fake_info(640, 360, path="b.mp4")]
same_spec = mc.select_base_spec(same, unify_canvas=True)
check_true("全同尺寸：不设宽高、不标记 canvas", "width" not in same_spec and not same_spec.get("canvas"),
           same_spec)
check_true("全同尺寸：两段都不需要重编码",
           not any(mc.needs_reencode(i, same_spec)[0] for i in same))
res_only = [fake_info(1920, 1080, path="a.mp4"), fake_info(1280, 720, path="b.mp4")]
res_spec = mc.select_base_spec(res_only, unify_canvas=True)
check("同比例不同分辨率：统一到最大的一段",
      (res_spec.get("width"), res_spec.get("height")), (1920, 1080))

odd_sar = [fake_info(720, 576, sar="64:45", path="a.mp4"), fake_info(720, 576, sar="1:1", path="b.mp4")]
sar_spec = mc.select_base_spec(odd_sar, unify_canvas=True)
check("仅 SAR 不一致也会开统一（尺寸相同）", sar_spec.get("canvas"), True)
check("SAR 非方形那段需要重编码", mc.needs_reencode(odd_sar[0], sar_spec)[0], True)
check("SAR 方形那段不用重编码", mc.needs_reencode(odd_sar[1], sar_spec)[0], False)
check("sar_is_square 认 1:1 / 空 / N/A / 0:1",
      [mc.sar_is_square(v) for v in ("1:1", "", "N/A", "0:1", "4:3")],
      [True, True, True, True, False])

print("\n--- C. H264 模式画布不再变成方框 ---")
h264_spec = mc.select_h264_spec([fake_info(1080, 1920), fake_info(1920, 1080), fake_info(1080, 1920)])
check("H264 混排：取竖屏画布", (h264_spec["width"], h264_spec["height"]), (1080, 1920))

print("\n--- D. 重编码命令必须是等比缩放 + 黑边 ---")
base = {"codec": "h264", "fps": 25.0, "pix_fmt": "yuv420p", "time_base": "1/25",
        "width": 640, "height": 360, "canvas": True}
cmd = mc.build_single_reencode_cmd(
    "in.mp4", "out.mp4", FFMPEG, base, 16, "veryfast", scale_mode="canvas")
text = " ".join(cmd)
check_true("含 force_original_aspect_ratio=decrease",
           "force_original_aspect_ratio=decrease" in text)
check_true("含 pad 到 640x360 且显式黑色",
           "pad=640:360:(ow-iw)/2:(oh-ih)/2:color=black" in text)
check_true("重编码后写 setsar=1", "setsar=1" in text)

print("\n--- E. 端到端：横 + 竖 + 横 合并 ---")
A = make_clip(WORK / "01_横.mp4", 640, 360)
B = make_clip(WORK / "02_竖.mp4", 360, 640)
C = make_clip(WORK / "03_横.mp4", 640, 360)
paths = [A, B, C]
infos = [probe(p, FFPROBE) for p in paths]
print("  源尺寸：", [f"{i.width}x{i.height}" for i in infos])

spec = mc.select_base_spec(infos, unify_canvas=True)
print("  目标画布：", spec.get("width"), "x", spec.get("height"), "canvas=", spec.get("canvas"))
check("画布 = 横屏 640x360", (spec.get("width"), spec.get("height")), (640, 360))
flags = [mc.needs_reencode(i, spec) for i in infos]
check("第 2 段（竖屏）需要重编码", flags[1][0], True)
check("第 1 段保持零损失", flags[0][0], False)
check("第 3 段保持零损失", flags[2][0], False)

prepared, pinfos, workdir, reenc, note = mc.prepare_selective(
    paths, infos, FFMPEG, FFPROBE, spec, crf=16, preset="veryfast",
    scale_mode="canvas")
check("只重编码了第 2 段", reenc, [1])
pi = probe(prepared[1], FFPROBE)
check("重编码段尺寸已统一", (pi.width, pi.height), (640, 360))
check("重编码段 SAR 为方形", pi.sar, "1:1")

out = str(WORK / "合并输出.mp4")
list_path = str(WORK / "concat.txt")
mc.write_concat_list(prepared, list_path, [i.video_duration for i in pinfos], infos=pinfos)
run(mc.build_copy_cmd(out, FFMPEG, list_path))
oinfo = probe(out, FFPROBE, count_packets=True)
print(f"  输出：{oinfo.width}x{oinfo.height} {oinfo.video_duration:.2f}s {oinfo.real_frames} 帧")
check("输出尺寸统一为 640x360", (oinfo.width, oinfo.height), (640, 360))
check_true("总时长约 6 秒", abs(oinfo.video_duration - 6.0) < 0.2, f"{oinfo.video_duration:.3f}")
check("总帧数 150", oinfo.real_frames, 150)

# 竖屏段（2.0~4.0s）应左右有黑边、中间不是黑
r = subprocess.run(
    [FFMPEG, "-y", "-loglevel", "error", "-nostdin", "-ss", "3.0", "-i", out,
     "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
    capture_output=True)
frame = r.stdout
W, H = 640, 360
check("取帧成功", len(frame), W * H * 3)


def px(x, y):
    off = (y * W + x) * 3
    return frame[off], frame[off + 1], frame[off + 2]


left, center, right = px(5, 180), px(320, 180), px(634, 180)
print(f"  左 {left} 中 {center} 右 {right}")
check_true("左侧是黑边", max(left) <= 18, left)
check_true("右侧是黑边", max(right) <= 18, right)
check_true("中间画面正常（非黑）", max(center) > 40, center)

# 同尺寸批次：unify=True 也不该有任何重编码
print("\n--- F. 同尺寸批次保持零损失 ---")
two = [probe(A, FFPROBE), probe(C, FFPROBE)]
spec2 = mc.select_base_spec(two, unify_canvas=True)
prep2, _, wd2, re2, _ = mc.prepare_selective(
    [A, C], two, FFMPEG, FFPROBE, spec2, crf=16, preset="veryfast", scale_mode="plain")
check("同尺寸批次 0 段重编码", re2, [])
check_true("同尺寸批次没有临时目录", wd2 is None, wd2)

# GUI 侧：任务结构里有开关，序列化能往返
print("\n--- G. GUI 任务字段与持久化 ---")
import tkinter as tk  # noqa: E402
from unittest import mock  # noqa: E402
import video_merger as vm  # noqa: E402

CONFIG = Path(r"D:\tools\VideoMerger\config.json")
config_backup = CONFIG.read_bytes() if CONFIG.exists() else None
root = tk.Tk()
root.withdraw()
with mock.patch.object(vm.messagebox, "showinfo"), \
        mock.patch.object(vm.messagebox, "showwarning"), \
        mock.patch.object(vm.messagebox, "showerror"):
    app = vm.VideoMergerApp(root)
    app.start_probe = lambda: None
    check("设置项默认开启统一画面", bool(app.unify_canvas_var.get()), True)
    app.unify_canvas_var.set(False)
    app.close_settings()
    check("关设置后写入 config", bool(app.config.get("unify_canvas")), False)
    app.unify_canvas_var.set(True)

    task = vm.MergeTask(
        paths=[A, C], names=["a.mp4", "c.mp4"], output=str(WORK / "t.mp4"),
        mode="lossless", crf=16, preset="medium", use_nvenc=False,
        base_spec={"codec": "h264", "fps": 25.0, "pix_fmt": "yuv420p",
                   "time_base": "1/25", "width": 640, "height": 360, "canvas": True},
        reencoded=[], flags=[], infos=[], source_size=0,
        expected_duration=4.0, expected_frames=100, ssd_enabled=False, ssd_dir="",
        ffmpeg=FFMPEG, ffprobe=FFPROBE,
        scale_mode="canvas", unify_canvas=True,
    )
    record = app._task_to_dict(task)
    check("序列化含 unify_canvas", record.get("unify_canvas"), True)
    back = app._task_from_dict(record)
    check("反序列化保住开关", back.unify_canvas, True)
    check("反序列化保住 scale_mode", back.scale_mode, "canvas")
    legacy = dict(record)
    legacy.pop("unify_canvas")
    check("老队列文件缺键时按开启处理", app._task_from_dict(legacy).unify_canvas, True)
    try:
        app.on_close()
    except Exception:
        pass

# 测试不该改动用户真实配置
if config_backup is not None:
    CONFIG.write_bytes(config_backup)
    print("已恢复真实 config.json")

print(f"\n===== {len(OKS)} 通过 / {len(FAILS)} 失败 =====")
if FAILS:
    for name in FAILS:
        print("  失败：", name)
    raise SystemExit(1)
