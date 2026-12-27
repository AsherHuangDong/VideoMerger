# -*- coding: utf-8 -*-
"""回归测试：成片自检新增的有效帧判据与解码坏帧校验。

背景：原自检只比对时长、帧数、音频时长，包数/尾部预检看不出花屏、损坏 NAL、
坏帧这类问题——它们帧数还在、尾部也读得到，但解码时才报错。这里：
1. decode_error_count 用 ``-f null`` 纯解码统计错误行，完好片段应为 0；
2. ffmpeg 缺失/文件不存在时返回 -1，调用方据此跳过，不把"跑不动"误判成片坏；
3. verify_output 在完好成片上（含开启解码校验）通过；帧数对不上时仍判失败。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_verify_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
from merge_core import probe, verify_output  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_verify_decode_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


CLIP = WORK / "good.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "color=c=red:s=640x360:r=25:d=3",
     "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
     "-c:a", "aac", "-b:a", "128k", "-shortest", str(CLIP)])

info = probe(str(CLIP), FFPROBE, count_packets=True)
exp_dur = info.video_duration or 0.0
exp_frames = info.real_frames or info.frame_count or 0
exp_audio = info.audio_duration or 0.0

# 1. 完好片段解码错误行数为 0
errs = mc.decode_error_count(str(CLIP), FFMPEG)
check("完好片段解码无错误", errs == 0, f"errors={errs}")

# 2. ffmpeg 不可用返回 -1（跳过，不抛异常）
check("ffmpeg 缺失返回 -1", mc.decode_error_count(str(CLIP), None) == -1)

# 3. 文件不存在返回 -1，不抛异常
check("不存在文件返回 -1",
      mc.decode_error_count(str(WORK / "nope.mp4"), FFMPEG) == -1)

# 4. 常规自检（不开解码校验）通过
ok, detail = verify_output(str(CLIP), FFPROBE, exp_dur, exp_frames, exp_audio)
check("完好成片常规自检通过", ok, detail)

# 5. 开启解码校验后仍通过
ok2, detail2 = verify_output(
    str(CLIP), FFPROBE, exp_dur, exp_frames, exp_audio,
    ffmpeg=FFMPEG, check_decode=True)
check("完好成片解码校验通过", ok2, detail2)

# 6. 帧数对不上仍判失败
ok3, detail3 = verify_output(
    str(CLIP), FFPROBE, exp_dur, exp_frames + 50, exp_audio)
check("帧数不符被判失败", not ok3, detail3)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
