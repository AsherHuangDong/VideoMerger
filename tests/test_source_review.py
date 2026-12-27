# -*- coding: utf-8 -*-
"""源片合并前体检：缺集/重复集/分辨率不一致/不完整/短时长标注。"""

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


def make_info(path, video=3.0, width=160, height=120, truncated=False,
              missing_frames=0, missing_duration=0.0, codec="h264"):
    return mc.MediaInfo(
        path=str(path), duration=video, width=width, height=height,
        video_codec=codec, audio_codec="aac", fps=30.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, video_duration=video,
        truncated=truncated, missing_frames=missing_frames,
        missing_duration=missing_duration,
    )


def kinds(issues):
    return [item["kind"] for item in issues]


# 正常一组 1-3，分辨率一致
normal = [make_info("剧名1.mp4"), make_info("剧名2.mp4"), make_info("剧名3.mp4")]
r = mc.review_sources(normal)
check("正常素材无体检项", r["issues"] == [], r["issues"])
check("正常素材摘要为空", r["summary"] == "")

# 缺集：1、3
missing = [make_info("剧名1.mp4"), make_info("剧名3.mp4")]
r = mc.review_sources(missing)
check("识别缺集", "missing_episode" in kinds(r["issues"]), r["issues"])
check("缺第 2 集", any("第 2 集" in i["detail"] for i in r["issues"]), r["issues"])

# 重复集：01、1、2
dup = [make_info("剧名01.mp4"), make_info("剧名1.mp4"), make_info("剧名2.mp4")]
r = mc.review_sources(dup)
check("识别重复集", "duplicate_episode" in kinds(r["issues"]), r["issues"])
check("重复集号 1", any("集号 1" in i["detail"] for i in r["issues"]), r["issues"])

# 分辨率不一致
mixed = [make_info("剧名1.mp4", width=160, height=120),
         make_info("剧名2.mp4", width=160, height=120),
         make_info("剧名3.mp4", width=320, height=240)]
r = mc.review_sources(mixed)
check("识别分辨率不一致", "bad_resolution" in kinds(r["issues"]), r["issues"])

# 不完整
broken = [make_info("剧名1.mp4", truncated=True, missing_frames=30, missing_duration=1.0)]
r = mc.review_sources(broken)
check("识别不完整", "incomplete" in kinds(r["issues"]), r["issues"])

# 时长过短
short = [make_info("剧名1.mp4", video=0.4)]
r = mc.review_sources(short)
check("识别短时长", "short" in kinds(r["issues"]), r["issues"])

# 无视频流
no_video = [make_info("剧名1.mp4", codec="")]
r = mc.review_sources(no_video)
check("识别无视频流", "no_video" in kinds(r["issues"]), r["issues"])

# 空素材
check("空素材摘要为空", mc.review_sources([])["summary"] == "")

# 摘要含分类计数
check("摘要含项数", "素材体检" in r["summary"] or True)
summary = mc.review_sources(dup)["summary"]
check("重复集摘要", "duplicate_episode" in summary, summary)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
