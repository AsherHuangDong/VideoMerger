# -*- coding: utf-8 -*-
"""边界矩阵：裁剪区间、画布比例、集号解析、命名模板等纯函数的入参边界。

不依赖 ffmpeg/磁盘，只收敛内核纯函数在空值、越界、非法类型、单侧填写等
边界上的确定行为，防止后续改动把已有兜底退化成异常或误判。
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_matrix_{os.getpid()}.json")

import merge_core as mc  # noqa: E402

OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def make_info(dur=10.0):
    return mc.MediaInfo(
        path="x.mp4", duration=dur, width=640, height=360,
        video_codec="h264", audio_codec="aac", fps=25.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, video_duration=dur)


# ---------- trim_range：单侧填写 / 越界 / 非法类型 ----------
cases = [
    ("无裁剪区间", None, None),
    ("起止都为 0 = 全片", (0, 0), None),
    ("只填开始，结束到片尾", (2, 0), (2.0, 10.0)),
    ("只填结束，从开头截", (0, 5), (0.0, 5.0)),
    ("双侧填写", (1, 4), (1.0, 4.0)),
    ("结束越界截到片尾", (1, 99), (1.0, 10.0)),
    ("区间过短判无意义", (1, 1.02), None),
    ("起点贴近片尾判无裁剪", (9.99, 0), None),
    ("非法起点类型兜底", ("abc", 5), None),
]
for label, pair, expect in cases:
    got = mc.trim_range(make_info(), pair)
    check(f"裁剪区间：{label}", got == expect, f"{got} vs {expect}")

# ---------- parse_canvas_ratio：各类写法与非法值 ----------
ratio_cases = [
    ("空串按 auto", "", ("auto", None)),
    ("auto 关键字", "auto", ("auto", None)),
    ("标准 16:9", "16:9", ("ratio", 16 / 9)),
    ("自定义像素", "custom:1920x1080", ("size", (1920, 1080))),
    ("自定义宽幅比例", "custom:21:9", ("ratio", 21 / 9)),
    ("非法写法返回 None", "not-a-ratio", None),
]
for label, spec, expect in ratio_cases:
    got = mc.parse_canvas_ratio(spec)
    check(f"画布比例：{label}", got == expect, f"{got} vs {expect}")

# ---------- parse_episode_number：区间名与无集号 ----------
ep = mc.parse_episode_number("剧名1-13")
check("区间名起点集号", ep.number == 1, ep.number)
check("区间名终点集号", ep.number_end == 13, ep.number_end)
check("区间名剥离集号后基名", ep.series_base == "剧名", ep.series_base)

ep_none = mc.parse_episode_number("小姨你好香")
check("无集号文件名不解析出集号", ep_none.number is None, ep_none.number)
check("无集号文件名整名归基名", ep_none.series_base == "小姨你好香", ep_none.series_base)

ep_empty = mc.parse_episode_number("")
check("空串不崩且无集号", ep_empty.number is None)

# ---------- render_name_template：占位符替换与缺值/非法字符 ----------
name = mc.render_name_template("{name}_{range}", {"name": "剧", "range": "1-10"})
check("模板占位符替换", name == "剧_1-10", name)

partial = mc.render_name_template("{name}_{missing}", {"name": "剧"})
check("缺值占位符留空", partial == "剧", partial)

illegal = mc.render_name_template("{name}", {"name": 'a/b\\c*d'})
check("非法文件名字符被清掉", illegal == "abcd", illegal)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
