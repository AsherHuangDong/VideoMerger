# -*- coding: utf-8 -*-
"""回归测试：成片终检扩充——丢音轨告警、整段静音检测、音量探测解析。

背景：原自检只比时长/帧数/音频时长，源有音成片丢轨、整段静音这类问题缺少明确告警。
这里：
1. measure_audio_volume 解析 volumedetect 均值/峰值，有声片峰值高于静音阈值，
   静音片峰值低于阈值；ffmpeg 不可用返回 (None, None) 不抛异常；
2. 源含音频但成片无音轨 → 判缺音轨；不核对（source_has_audio=None）时不误报；
3. check_silence 开启时整段静音判异常，关闭时不误报；
4. 既有时长/帧数核对口径不回归。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_verifyout_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
from merge_core import probe, verify_output  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_verify_out_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


# 有声片：color + 440Hz 正弦
HAS_AUDIO = WORK / "has_audio.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "color=red:s=640x360:r=25:d=3",
     "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
     "-c:a", "aac", "-b:a", "128k", "-shortest", str(HAS_AUDIO)])

# 静音片：color + 静音源
SILENT = WORK / "silent.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "anullsrc=sample_rate=48000:channel_layout=stereo:duration=3",
     "-f", "lavfi", "-i", "color=blue:s=640x360:r=25:d=3",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
     "-c:a", "aac", "-b:a", "128k", "-shortest", str(SILENT)])

# 纯视频片：无音频输入
VIDEO_ONLY = WORK / "video_only.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "color=green:s=640x360:r=25:d=3",
     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
     str(VIDEO_ONLY)])


def expect(clip):
    info = probe(str(clip), FFPROBE, count_packets=True)
    return info.video_duration or 0.0, info.real_frames or info.frame_count or 0, (
        info.audio_duration or 0.0)


# 1. 音量探测：有声片峰值高于阈值
mean_db, max_db = mc.measure_audio_volume(str(HAS_AUDIO), FFMPEG)
check("有声片音量可探测", max_db is not None, f"max={max_db}")
check("有声片峰值高于静音阈值", max_db is not None and max_db > mc.SILENCE_MAX_DB,
      f"max={max_db}")

# 2. 音量探测：静音片峰值低于阈值
s_mean, s_max = mc.measure_audio_volume(str(SILENT), FFMPEG)
check("静音片峰值低于阈值", s_max is not None and s_max <= mc.SILENCE_MAX_DB,
      f"max={s_max}")

# 3. ffmpeg 不可用返回 (None, None)
check("ffmpeg 缺失音量探测返回空",
      mc.measure_audio_volume(str(HAS_AUDIO), None) == (None, None))

# 4. 有声片开启静音/音轨核对，自检通过
dur, frames, audio = expect(HAS_AUDIO)
ok, detail = verify_output(str(HAS_AUDIO), FFPROBE, dur, frames, audio,
                           ffmpeg=FFMPEG, source_has_audio=True, check_silence=True)
check("有声片自检通过", ok, detail)

# 5. 纯视频片、不核对音轨 → 不误报
v_dur, v_frames, _ = expect(VIDEO_ONLY)
ok2, detail2 = verify_output(str(VIDEO_ONLY), FFPROBE, v_dur, v_frames, 0.0,
                             ffmpeg=FFMPEG, source_has_audio=None, check_silence=True)
check("纯视频片不核对音轨时通过", ok2, detail2)

# 6. 纯视频片、源含音频 → 判缺音轨
ok3, detail3 = verify_output(str(VIDEO_ONLY), FFPROBE, v_dur, v_frames, 0.0,
                             ffmpeg=FFMPEG, source_has_audio=True, check_silence=True)
check("源有音成片丢轨判失败", not ok3, detail3)
check("缺音轨告警文案", "缺少音轨" in detail3, detail3)

# 7. 静音片开启静音检测 → 判异常
sil_dur, sil_frames, _ = expect(SILENT)
ok4, detail4 = verify_output(str(SILENT), FFPROBE, sil_dur, sil_frames, 0.0,
                             ffmpeg=FFMPEG, source_has_audio=True, check_silence=True)
check("静音片开启检测判失败", not ok4, detail4)
check("静音告警文案", "静音" in detail4, detail4)

# 8. 静音片关闭静音检测 → 不误报
ok5, detail5 = verify_output(str(SILENT), FFPROBE, sil_dur, sil_frames, 0.0,
                             ffmpeg=FFMPEG, source_has_audio=True, check_silence=False)
check("关闭静音检测不误报", ok5, detail5)

# 9. 帧数不符仍判失败（既有口径回归）
ok6, detail6 = verify_output(str(HAS_AUDIO), FFPROBE, dur, frames + 50, audio)
check("帧数不符仍判失败", not ok6, detail6)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
