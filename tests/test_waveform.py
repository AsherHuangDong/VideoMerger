# -*- coding: utf-8 -*-
"""回归测试：音频波形提取——PCM 分段电平解析、命令工厂、真机有声/静音/无音频。

解析纯函数用合成 int16 PCM 断言；真机合成正弦波抽出非空波形，静音源电平接近 0，
纯视频（无音频流）返回空列表（空态）。
"""
import array
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_wave_{os.getpid()}.json")

import merge_core as mc  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="vm_wave_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


# 1. 纯函数：前半静音、后半半幅满幅
samples = array.array("h")
samples.extend([0, 0, 0, 0, 0, 0, 0, 0])
samples.extend([16384, 16384, 16384, 16384, 16384, 16384, 16384, 16384])
pcm = samples.tobytes()
wave = mc.parse_pcm_waveform(pcm, segments=4)
check("波形四段长度", len(wave) == 4, wave)
check("前两段静音为 0", wave[0] == 0.0 and wave[1] == 0.0, wave)
check("后两段半幅 0.5", abs(wave[2] - 0.5) < 1e-6 and abs(wave[3] - 0.5) < 1e-6, wave)
check("空 PCM 返回空", mc.parse_pcm_waveform(b"") == [])

# 2. 命令工厂
w_cmd = mc.build_waveform_cmd("v.mp4", FFMPEG, "x.pcm")
check("波形命令含单声道/8k/s16le",
      "-ac" in w_cmd and "1" in w_cmd and "-ar" in w_cmd and "s16le" in w_cmd, w_cmd)
check("波形命令丢弃视频", "-vn" in w_cmd, w_cmd)

# 3. 真机：正弦波有声片
tone = WORK / "tone.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
     "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(tone)])
tone_wave = mc.extract_audio_waveform(str(tone), FFMPEG)
check("有声片抽出非空波形", len(tone_wave) > 0, tone_wave[:5])
check("有声片含电平段", any(v > 0.05 for v in tone_wave), max(tone_wave) if tone_wave else None)

# 4. 真机：静音源（有音频流但全 0，纯音频容器）
sil = WORK / "sil.m4a"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=1",
     "-t", "1", "-c:a", "aac", str(sil)])
sil_wave = mc.extract_audio_waveform(str(sil), FFMPEG)
check("静音源波形存在但电平近 0", len(sil_wave) > 0 and max(sil_wave) < 0.05,
      max(sil_wave) if sil_wave else None)

# 5. 真机：纯视频无音频流 → 空列表
vid = WORK / "vid.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "color=red:s=160x120:r=10:d=1",
     "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(vid)])
vid_wave = mc.extract_audio_waveform(str(vid), FFMPEG)
check("无音频流返回空列表", vid_wave == [], vid_wave)

# 6. ffmpeg 不可用返回空
check("ffmpeg 缺失返回空", mc.extract_audio_waveform(str(tone), None) == [])

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
