# -*- coding: utf-8 -*-
"""回归测试：粗时间基（1/30）不能用来装 60fps 素材。

真实事故：队列里的「女友帮我操闺蜜1-19.mp4」，第 2 段 19.mp4 是 60fps，
而基准时间基是 1/30（早期 H264 模式留下的 1/30 一路传下来）。重编码时
`-video_track_timescale 30` 只能让每帧前进 1 个刻度（33ms），686 秒的片子
被铺成 1372 秒，随后被长度校验拦下（这次拦得对，但素材被判成"坏文件"）。

验证：
1. 基准时间基再粗，重编码命令里的 timescale 也不会低于 90000；
2. 60fps 素材按 1/30 的基准重编码后，时长/帧率仍然正确；
3. normalize_timescales 遇到 1/30 基准 + 60fps 素材时改用 90000。
"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")
import merge_core as mc  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


WORK = Path(tempfile.mkdtemp(prefix="vm_fps_tb_"))
src = WORK / "每秒60帧.mp4"
subprocess.run(
    [FFMPEG, "-y", "-loglevel", "error",
     "-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=3",
     "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
     "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)],
    check=True,
)
info = mc.probe(str(src), FFPROBE)
print(f"素材：{info.width}x{info.height} fps={info.fps} "
      f"时长={info.video_duration:.2f}s tb={info.video_time_base}")

print("\n[1] 时间基 1/30 时，命令里也得用 90000")
coarse = {"codec": "h264", "fps": 30.0, "pix_fmt": "yuv420p",
          "time_base": "1/30", "width": 320, "height": 180}
cmd = mc.build_single_reencode_cmd(str(src), str(WORK / "o1.mp4"), FFMPEG, coarse,
                                   crf=30, preset="ultrafast", src_fps=60.0,
                                   scale_mode="canvas")
scale = cmd[cmd.index("-video_track_timescale") + 1]
check("timescale 抬到 90000", scale, "90000")

print("\n[2] 60fps 素材按 1/30 基准重编码，时长不能翻倍")
out = WORK / "o1.mp4"
res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
check("重编码成功", res.returncode, 0)
got = mc.probe(str(out), FFPROBE)
check("时长 ≈ 3 秒（没有翻倍）", abs(got.video_duration - 3.0) < 0.15, True)
check("帧率保住 60", round(got.fps), 60)
print(f"   输出 {got.video_duration:.2f}s fps={got.fps} tb={got.video_time_base}")

print("\n[3] 时长校验能过：预期=源时长")
expected = info.video_duration
check("实际与预期差 < 0.5s", abs(got.video_duration - expected) < 0.5, True)

print("\n[4] H264 模式的基准时间基改成 1/90000")
spec = mc.select_h264_spec([info])
check("select_h264_spec 用 1/90000", spec["time_base"], "1/90000")

print("\n[5] normalize_timescales：1/30 基准 + 60fps 素材改用 90000")
coarse_info = mc.MediaInfo(
    path=str(src), duration=3.0, width=320, height=180, video_codec="h264",
    audio_codec="aac", fps=30.0, pix_fmt="yuv420p", sample_rate=48000,
    channels=2, format_duration=3.0, video_duration=3.0, audio_duration=3.0,
    video_time_base="1/30",
)
paths, infos, workdir, changed = mc.normalize_timescales(
    [str(src), str(src)], [coarse_info, info], FFMPEG, FFPROBE,
    {"codec": "h264", "fps": 30.0, "pix_fmt": "yuv420p", "time_base": "1/30"},
)
check("有素材被重新封装", changed >= 1, True)
if changed:
    tb = infos[0].video_time_base
    check("统一后时间基是 1/90000", tb, "1/90000")
    dur = infos[0].video_duration
    check("60fps 那段时长没被压", abs(dur - 3.0) < 0.2, True)
    print(f"   统一后 {tb} 时长 {dur:.2f}s")

print(f"\n===== {len(OKS)} 通过 / {len(FAILS)} 失败 =====")
print("工作目录:", WORK)
sys.exit(1 if FAILS else 0)
