# -*- coding: utf-8 -*-
"""可变帧率（VFR）素材的时长探测：不能拿最大帧率去除帧数。

实测背景（用户 2026-12-14 的反馈）：Telegram 下载的三集片子 r_frame_rate 报 30，
真正平均只有 24。旧代码用 real_frames / fps 算时长，21:33 的片子被算成 17:14，
整整少了 4 分多钟；时间码也跟着整体偏。
"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")
import merge_core as mc

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_vfr_"))

OKS, FAILS = [], []


def check(name, got, want):
    ok = got == want
    print(("OK  " if ok else "!!  ") + f"{name}: {got}")
    (OKS if ok else FAILS).append(name)


def check_true(name, cond, detail=""):
    print(("OK  " if cond else "!!  ") + f"{name}{(' -> ' + str(detail)) if detail else ''}")
    (OKS if cond else FAILS).append(name)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("命令失败:", " ".join(cmd), r.stderr[-500:])
        raise SystemExit(1)


print("--- 造一个可变帧率素材（30fps 里每 5 帧丢 1 帧 → 平均 24fps）---")
VFR = str(WORK / "vfr.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", "testsrc2=s=128x96:r=30:d=6",
    "-vf", "select='not(mod(n,5))'",
    "-fps_mode", "passthrough", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", VFR,
])

info = mc.probe(VFR, FFPROBE, count_packets=True)
print(f"  r_frame_rate={info.fps:.3f}  avg_frame_rate={info.avg_fps:.3f}  "
      f"可变={info.vfr}  帧数={info.real_frames}  容器时长={info.format_duration:.3f}")

check_true("识别出可变帧率", info.vfr, f"{info.fps:.2f} vs {info.avg_fps:.2f}")
# 关键断言：算出来的时长必须和容器时长一致（旧算法会按最大帧率把时长算短）
check_true(
    "时长按平均帧率算（不再按最大帧率算短）",
    abs(info.real_duration - info.format_duration) < 0.2,
    f"{info.real_duration:.3f}s vs 容器 {info.format_duration:.3f}s",
)
check_true("没有被误判成截断", not info.truncated, f"缺帧 {info.missing_frames}")

print("\n--- 用户那三集的实际数字（r=30 / avg=24，22.5 万→3 万帧）---")
real = mc.MediaInfo(
    path="神王2.mp4", duration=1293.1, width=848, height=464, video_codec="h264",
    audio_codec="aac", fps=30.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
    format_duration=1293.1, video_duration=1293.1, audio_duration=1293.04,
    frame_count=31035, avg_fps=24.0,
)
real.real_frame_count = 31035
real.declared_frame_count = 31035
check_true("平均帧率被采用", abs(real.time_fps - 24.0) < 0.01, real.time_fps)
check_true("21:33 的片子算出来还是 21:33",
           abs(real.real_duration - 1293.1) < 0.2, f"{real.real_duration:.1f}s")
old = 31035 / 30.0
check_true("旧算法会算成 17:14（证明这个 bug 是真的）", 1293.1 - old > 200,
           f"旧算法 {old:.1f}s / {old // 60:.0f}分{(old % 60):04.1f}秒")
check_true("没有被误判成截断", not real.truncated, f"缺帧 {real.missing_frames}")

print("\n--- 恒定帧率素材不受影响 ---")
CFR = str(WORK / "cfr.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", "testsrc2=s=128x96:r=25:d=3",
    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", CFR,
])
cinfo = mc.probe(CFR, FFPROBE, count_packets=True)
check_true("恒定帧率不算可变", not cinfo.vfr, f"{cinfo.fps:.2f}/{cinfo.avg_fps:.2f}")
check_true("恒定帧率时长正确", abs(cinfo.real_duration - 3.0) < 0.1, f"{cinfo.real_duration:.3f}")
check_true("恒定帧率时间码用 25", abs(cinfo.time_fps - 25.0) < 0.01, f"{cinfo.time_fps}")

print("\n" + "=" * 50)
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    print("失败项：", FAILS)