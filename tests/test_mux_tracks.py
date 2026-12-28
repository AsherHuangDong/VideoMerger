# -*- coding: utf-8 -*-
"""音轨/字幕软封装：保留原轨，追加附加音轨与字幕，不烧录画面。"""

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

# 一条附加音轨 + 一条字幕
cmd = mc.build_mux_tracks_cmd(
    "video.mp4", "out.mkv", FFMPEG,
    audio_extras=["dub.aac"], subtitle_extras=["sub.srt"],
)
maps = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-map"]
check("保留原视频流", "0:v?" in maps, maps)
check("保留原音轨", "0:a?" in maps, maps)
check("追加附加音轨 map 1:a", "1:a?" in maps, maps)
check("追加字幕 map 2:s", "2:s?" in maps, maps)
check("流复制 -c copy", "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy", cmd)
check("不烧录字幕（无 subtitles 滤镜）", not any("subtitles=" in x for x in cmd), cmd)
check("输入数 = 1 视频 + 1 音 + 1 字", cmd.count("-i") == 3, cmd)

# 多条附加轨：输入编号顺序正确
multi = mc.build_mux_tracks_cmd(
    "v.mp4", "o.mkv", FFMPEG,
    audio_extras=["a1.aac", "a2.mp3"], subtitle_extras=["s1.srt", "s2.ass"],
)
mmaps = [multi[i + 1] for i, x in enumerate(multi) if x == "-map"]
check("两条附加音轨 map 1/2:a", "1:a?" in mmaps and "2:a?" in mmaps, mmaps)
check("两条字幕 map 3/4:s", "3:s?" in mmaps and "4:s?" in mmaps, mmaps)
check("四附加轨四个 -i", multi.count("-i") == 5, multi)

# 无附加轨：仅保留原轨，不加额外输入
plain = mc.build_mux_tracks_cmd("v.mp4", "o.mp4", FFMPEG)
pmaps = [plain[i + 1] for i, x in enumerate(plain) if x == "-map"]
check("无附加轨只保留原轨", pmaps == ["0:v?", "0:a?"], pmaps)
check("无附加轨单输入", plain.count("-i") == 1, plain)

# 空列表 / None 等价
none_cmd = mc.build_mux_tracks_cmd("v.mp4", "o.mp4", FFMPEG, [], [])
check("空列表等价无附加轨", none_cmd.count("-i") == 1, none_cmd)

# 轨数保留核对：原片 1 音 1 字 + 1 附加音 1 附加字，成片齐全 → 无缺失
orig = [{"kind": "audio"}, {"kind": "subtitle"}]
after_ok = [{"kind": "audio"}, {"kind": "audio"}, {"kind": "subtitle"}, {"kind": "subtitle"}]
check("轨齐全无缺失", mc.missing_track_report(orig, after_ok, 1, 1) == [],
      mc.missing_track_report(orig, after_ok, 1, 1))

# 丢了一条附加音轨 → 报音轨短缺
after_lose_audio = [{"kind": "audio"}, {"kind": "subtitle"}, {"kind": "subtitle"}]
miss_audio = mc.missing_track_report(orig, after_lose_audio, 1, 1)
check("丢附加音轨有告警", any("音轨" in x for x in miss_audio), miss_audio)

# 丢了字幕 → 报字幕短缺
after_lose_sub = [{"kind": "audio"}, {"kind": "audio"}, {"kind": "subtitle"}]
miss_sub = mc.missing_track_report(orig, after_lose_sub, 1, 1)
check("丢字幕有告警", any("字幕" in x for x in miss_sub), miss_sub)

# 原片无附加轨、成片也无附加轨 → 不误报
plain_orig = [{"kind": "audio"}]
plain_after = [{"kind": "audio"}]
check("无附加轨不误报", mc.missing_track_report(plain_orig, plain_after, 0, 0) == [],
      mc.missing_track_report(plain_orig, plain_after, 0, 0))

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
