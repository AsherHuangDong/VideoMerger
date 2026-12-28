# -*- coding: utf-8 -*-
"""回归测试：候选切点检测——黑场 / 静音 / 镜头切换的 stderr 解析与命令工厂。

解析纯函数用固定 stderr 文本断言；真机部分合成黑场+红片+黑场片段，
blackdetect 应检出两段黑场，scene 应检出颜色切换点；ffmpeg 不可用返回空结果。
检测只读源文件、不回写切点。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_cutdet_{os.getpid()}.json")

import merge_core as mc  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="vm_cut_detect_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


# 1. blackdetect 解析
black_text = (
    "[blackdetect @ 0x1] black_start:0 black_end:1 black_duration:1\n"
    "[blackdetect @ 0x1] black_start:3 black_end:3.96 black_duration:0.96\n"
)
blacks = mc.parse_black_segments(black_text)
check("黑场检出两段", len(blacks) == 2, blacks)
check("黑场首段区间", blacks[0] == {"start": 0.0, "end": 1.0, "duration": 1.0}, blacks[0])
check("黑场按起点升序", blacks[0]["start"] < blacks[1]["start"])

# 2. silencedetect 配对解析
sil_text = (
    "[silencedetect @ 0x1] silence_start:0.5\n"
    "[silencedetect @ 0x1] silence_end:1.2 | silence_duration:0.7\n"
    "[silencedetect @ 0x1] silence_start:2.0\n"
)
sils = mc.parse_silence_segments(sil_text)
check("静音配对出一段", len(sils) == 1, sils)
check("静音段区间", sils[0] == {"start": 0.5, "end": 1.2, "duration": 0.7}, sils[0])

# 3. 场景切换点去重升序
scene_text = (
    "[showinfo] n:1 pts_time:3 mean: [..]\n"
    "[showinfo] n:0 pts_time:1 mean: [..]\n"
    "[showinfo] n:2 pts_time:3 mean: [..]\n"
)
scenes = mc.parse_scene_points(scene_text)
check("切换点去重", scenes == [1.0, 3.0], scenes)

# 4. 命令工厂关键字
b_cmd = mc.build_blackdetect_cmd("v.mp4", FFMPEG)
check("黑场命令含 blackdetect", any("blackdetect=" in x for x in b_cmd), b_cmd)
check("黑场命令丢弃音频", "-an" in b_cmd, b_cmd)
s_cmd = mc.build_silencedetect_cmd("v.mp4", FFMPEG)
check("静音命令含 silencedetect", any("silencedetect=" in x for x in s_cmd), s_cmd)
check("静音命令丢弃视频", "-vn" in s_cmd, s_cmd)
c_cmd = mc.build_scene_detect_cmd("v.mp4", FFMPEG)
check("切换命令含 showinfo", any("showinfo" in x for x in c_cmd), c_cmd)

# 5. 真机：黑场 1s + 红片 2s + 黑场 1s
clip = WORK / "blk.mp4"
run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
     "-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=1",
     "-f", "lavfi", "-i", "color=red:s=320x240:r=25:d=2",
     "-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=1",
     "-filter_complex", "[0][1][2]concat=n=3:v=1",
     "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip)])

detected = mc.detect_candidate_cuts(str(clip), FFMPEG)
check("真机检出黑场段", len(detected["black"]) >= 1, detected["black"])
check("真机检出切换点", len(detected["scenes"]) >= 1, detected["scenes"])
if detected["black"]:
    check("黑场起点落在首尾",
          any(abs(b["start"]) < 0.05 for b in detected["black"]), detected["black"])

# 6. ffmpeg 不可用返回空结果
empty = mc.detect_candidate_cuts(str(clip), None)
check("ffmpeg 缺失返回空", empty == {"black": [], "silence": [], "scenes": []}, empty)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
