# -*- coding: utf-8 -*-
"""逐段音画漂移定位：段内差额、累计偏移、无可疑与无音频段口径。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import merge_core as mc  # noqa: E402

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def make_info(path, video, audio, has_audio=True):
    return mc.MediaInfo(
        path=str(path), duration=video, width=160, height=120,
        video_codec="h264", audio_codec="aac" if has_audio else None,
        fps=30.0, pix_fmt="yuv420p", sample_rate=48000, channels=2,
        video_duration=video, audio_duration=audio if has_audio else None,
    )


# 两段音画一致
even = [make_info("a.mp4", 2.0, 2.0), make_info("b.mp4", 3.0, 3.0)]
r_even = mc.segment_av_drift(even)
check("一致素材无可疑", r_even["suspicious"] == [])
check("一致素材累计偏移≈0", abs(r_even["max_cumulative"]) < 1e-6, r_even["max_cumulative"])
check("一致素材报告为空", mc.drift_report(even) == "")

# 第二段音频长 1.2 秒，其余一致
drifty = [make_info("a.mp4", 2.0, 2.0), make_info("b.mp4", 3.0, 4.2)]
r = mc.segment_av_drift(drifty)
check("识别出 1 段可疑", len(r["suspicious"]) == 1, r["suspicious"])
check("可疑段是第二段", r["suspicious"][0]["index"] == 2, r["suspicious"][0])
check("段差额 +1.2", abs(r["suspicious"][0]["av_delta"] - 1.2) < 1e-3)
check("累计偏移 +1.2", abs(r["max_cumulative"] - 1.2) < 1e-3, r["max_cumulative"])
check("最差段指向第二段", r["worst"]["index"] == 2)
report = mc.drift_report(drifty)
check("报告含段数与最差段", "1 段" in report and "第 2 段" in report, report)
check("报告含累计偏移", "累计偏移" in report, report)

# 无音频段不计差额
no_audio = [make_info("a.mp4", 2.0, 0.0, has_audio=False),
            make_info("b.mp4", 3.0, 3.0)]
r_na = mc.segment_av_drift(no_audio)
check("无音频段不判可疑", r_na["suspicious"] == [])
check("无音频段差额记 0", r_na["segments"][0]["av_delta"] == 0.0)

# 空素材
check("空素材报告为空", mc.drift_report([]) == "")

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
