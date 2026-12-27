# -*- coding: utf-8 -*-
"""GIF 批量导出：规划与命令工厂（双程调色板、限帧限宽、无限循环）。"""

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


FFMPEG = "ffmpeg"

# ---- 规划：逐素材输出 .gif，结构与截图规划对齐 ----
sources = ["剧名01.mp4", "剧名02.mp4"]
plan = mc.plan_gif_exports(sources, "D:/out", durations={s: 3.0 for s in sources})
check("规划条目数", len(plan) == 2, plan)
for item, src in zip(plan, sources):
    check(f"{src} 输出为 .gif", item["out_path"].lower().endswith(".gif"), item["out_path"])
    check(f"{src} 状态 ok", item["status"] == "ok", item["reason"])
    check(f"{src} 带回源路径", item["path"] == src)

# 自定义后缀
plan_suffix = mc.plan_gif_exports(["a.mp4"], "D:/out", suffix="动图")
check("自定义后缀进文件名", plan_suffix[0]["out_path"].endswith("a_动图.gif"),
      plan_suffix[0]["out_path"])

# ---- 命令工厂：双程调色板 + 限帧限宽 + 无限循环 ----
cmd = mc.build_gif_cmd("in.mp4", "out.gif", FFMPEG, fps=10, width=320)
vf = cmd[cmd.index("-vf") + 1]
check("含 fps 限帧", "fps=10" in vf, vf)
check("含限宽 scale", "scale=320:-1" in vf, vf)
check("含 palettegen", "palettegen=stats_mode=diff" in vf, vf)
check("含 paletteuse", "paletteuse=dither=bayer" in vf, vf)
check("无限循环 -loop 0", "-loop" in cmd and cmd[cmd.index("-loop") + 1] == "0", cmd)
check("不编码音频流", not any(x in cmd for x in ("-c:a", "-c:v", "-an")), cmd)

# 片段区间：seek / duration 落到 -ss / -t
seg = mc.build_gif_cmd("in.mp4", "out.gif", FFMPEG, seek=1.5, duration=2.0)
check("片段起点 -ss", "-ss" in seg and seg[seg.index("-ss") + 1] == "1.500", seg)
check("片段时长 -t", "-t" in seg and seg[seg.index("-t") + 1] == "2.000", seg)

# 边界：fps / width 非法值回落默认
safe = mc.build_gif_cmd("in.mp4", "out.gif", FFMPEG, fps=0, width=0)
safe_vf = safe[safe.index("-vf") + 1]
check("fps 非法回落 12", "fps=12" in safe_vf, safe_vf)
check("width 非法回落 480", "scale=480:-1" in safe_vf, safe_vf)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
