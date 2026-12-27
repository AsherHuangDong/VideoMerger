# -*- coding: utf-8 -*-
"""输出编码扩展：H265 / AV1 规格选择与命令工厂编码器分支。"""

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


def info(codec="h264", w=640, h=360):
    return mc.MediaInfo(
        path="x.mp4", duration=3.0, width=w, height=h, video_codec=codec,
        audio_codec="aac", fps=30.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2,
    )


# 规格选择：三种编码都强制全量重编码，codec 透传
for codec in ("h264", "hevc", "av1"):
    spec = mc.select_encode_spec([info()], codec=codec)
    check(f"{codec} 规格 codec 透传", spec["codec"] == codec, spec)
    check(f"{codec} 强制全量重编码", spec["force_all"] is True)
    check(f"{codec} 像素格式 yuv420p", spec["pix_fmt"] == "yuv420p")

# 兼容 wrapper：select_h264_spec 仍产出 h264
wrap = mc.select_h264_spec([info()])
check("select_h264_spec 兼容包装为 h264", wrap["codec"] == "h264", wrap)

# 命令工厂：按目标编码选对应编码器
def cmd_for(codec):
    base = {"codec": codec, "fps": 30.0, "pix_fmt": "yuv420p",
            "time_base": "1/90000", "width": 640, "height": 360}
    return mc.build_single_reencode_cmd(
        "in.mp4", "out.mp4", "ffmpeg", base, crf=18, preset="medium",
        use_nvenc=False, src_fps=30.0, scale_mode="canvas",
    )


hevc_cmd = cmd_for("hevc")
check("HEVC 走 libx265", "-c:v" in hevc_cmd and "libx265" in hevc_cmd, hevc_cmd)
check("HEVC 带 repeat-headers", any("repeat-headers=1" in p for p in hevc_cmd))

av1_cmd = cmd_for("av1")
check("AV1 走 libsvtav1", "-c:v" in av1_cmd and "libsvtav1" in av1_cmd, av1_cmd)
check("AV1 带关键帧参数", any("keyint=" in p for p in av1_cmd))

h264_cmd = cmd_for("h264")
check("H264 走 libx264", "libx264" in h264_cmd, h264_cmd)
check("H264 未误用 nvenc", "h264_nvenc" not in h264_cmd)

# 编码器参数位置：-c:v 之后紧跟编码器
for codec, enc in (("hevc", "libx265"), ("av1", "libsvtav1"), ("h264", "libx264")):
    cmd = cmd_for(codec)
    i = cmd.index("-c:v")
    check(f"{codec} 编码器紧随 -c:v", cmd[i + 1] == enc, cmd[i:i + 2])

# needs_reencode：目标编码与源编码不同即需重编码
_full = {"codec": "av1", "fps": 30.0, "pix_fmt": "yuv420p"}
check("av1 目标 + h264 源需重编码",
      mc.needs_reencode(info("h264"), _full)[0] is True)
_hevc = {"codec": "hevc", "fps": 30.0, "pix_fmt": "yuv420p"}
check("hevc 目标 + hevc 源编码一致可免",
      mc.needs_reencode(info("hevc"), _hevc)[0] is False)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
