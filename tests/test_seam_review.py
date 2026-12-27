# -*- coding: utf-8 -*-
"""接缝复核：纯函数判据、跳过分支与合成成片 e2e。"""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import merge_core as mc  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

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


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{proc.stderr[-800:]}")
    return proc


WORK = Path(tempfile.mkdtemp(prefix="vm_seam_review_"))
print("工作目录:", WORK)


def make_clip(path, seconds, color):
    run([FFMPEG, "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c={color}:s=160x120:r=30:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)])


def make_info(path, duration):
    return mc.MediaInfo(
        path=str(path), duration=duration, width=160, height=120,
        video_codec="h264", audio_codec="aac", fps=30.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, video_duration=duration,
    )


# ---------- 接缝时刻累加 ----------
check("三段素材接缝时刻", mc.seam_cut_points([3.0, 4.0, 5.0]) == [3.0, 7.0],
      mc.seam_cut_points([3.0, 4.0, 5.0]))
check("单段无接缝", mc.seam_cut_points([3.0]) == [])
check("空列表无接缝", mc.seam_cut_points([]) == [])

# ---------- 亮度 / 帧差纯函数 ----------
W = H = 4
black = bytes(W * H * 3)
white = bytes([255]) * (W * H * 3)
gray = bytes([128]) * (W * H * 3)
check("全黑帧亮度≈0", mc._frame_luma(black, W, H) < 1.0, mc._frame_luma(black, W, H))
check("全白帧亮度≈255", mc._frame_luma(white, W, H) > 254.0, mc._frame_luma(white, W, H))
check("灰帧亮度≈128", abs(mc._frame_luma(gray, W, H) - 128.0) < 1.0)
check("同帧帧差为 0", mc._frame_diff_rms(black, black, W, H) == 0.0)
check("黑白帧差明显", mc._frame_diff_rms(black, white, W, H) > 200.0,
      mc._frame_diff_rms(black, white, W, H))
check("数据不足帧差为 0", mc._frame_diff_rms(b"x", b"y", W, H) == 0.0)

# ---------- 跳过分支 ----------
r1 = mc.review_seams("x.mp4", [make_info(WORK / "a.mp4", 2.0),
                               make_info(WORK / "b.mp4", 2.0)], None, FFPROBE)
check("ffmpeg 不可用跳过", bool(r1["skipped"]), r1["skipped"])
r2 = mc.review_seams("x.mp4", [make_info(WORK / "a.mp4", 2.0)], FFMPEG, FFPROBE)
check("单段素材跳过", bool(r2["skipped"]), r2["skipped"])

# ---------- e2e：两段纯色合成成片 ----------
clip_a = WORK / "a.mp4"
clip_b = WORK / "b.mp4"
out = WORK / "merged.mp4"
make_clip(clip_a, 1.0, "red")
make_clip(clip_b, 1.0, "blue")
concat_list = WORK / "list.txt"
concat_list.write_text(f"file '{clip_a.name}'\nfile '{clip_b.name}'\n", encoding="utf-8")
run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
     "-i", str(concat_list), "-c", "copy", str(out)])

infos = [make_info(clip_a, 1.0), make_info(clip_b, 1.0)]
review = mc.review_seams(str(out), infos, FFMPEG, FFPROBE)
check("未跳过复核", not review["skipped"], review["skipped"])
check("识别出 1 处接缝", len(review["seams"]) == 1, review["seams"])
if review["seams"]:
    seam = review["seams"][0]
    check("接缝时刻≈1.0", abs(seam["at"] - 1.0) < 0.15, seam["at"])
    check("两侧均读到亮度", seam["luma_left"] is not None and seam["luma_right"] is not None)
    check("未判黑帧", not any("黑帧" in i for i in seam["issues"]), seam["issues"])
check("复核结论透出", "接缝" in review["message"], review["message"])

# 第二段为黑场：接缝右侧应被检出黑帧。
clip_black = WORK / "black.mp4"
make_clip(clip_black, 1.0, "black")
out_black = WORK / "merged_black.mp4"
concat_list2 = WORK / "list2.txt"
concat_list2.write_text(f"file '{clip_a.name}'\nfile '{clip_black.name}'\n", encoding="utf-8")
run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
     "-i", str(concat_list2), "-c", "copy", str(out_black)])
review_black = mc.review_seams(
    str(out_black), [make_info(clip_a, 1.0), make_info(clip_black, 1.0)],
    FFMPEG, FFPROBE)
if review_black["seams"]:
    check("黑场接缝被检出", any("黑帧" in i for i in review_black["seams"][0]["issues"]),
          review_black["seams"][0]["issues"])
    check("黑帧接缝计入可疑", bool(review_black["message"]))
else:
    check("黑场接缝被检出", False, "未识别到接缝")

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
