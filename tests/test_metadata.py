# -*- coding: utf-8 -*-
"""成片元数据写入：标签收敛、-metadata 参数生成与插入位置。"""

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


# 合法标签被保留并去空白
m = mc.normalize_metadata({"title": "  我的成片  ", "comment": " 三段合并 "})
check("保留合法标签并去空白", m == {"title": "我的成片", "comment": "三段合并"}, m)

# 空值 / 空串 / 非法键被丢弃
m = mc.normalize_metadata({"title": "", "artist": None, "unknown": "x", "date": "   "})
check("丢弃空值与非法键", m == {}, m)

# 非字典输入返回空
check("None 返回空", mc.normalize_metadata(None) == {})
check("字符串输入返回空", mc.normalize_metadata("abc") == {})

# 超长截断
m = mc.normalize_metadata({"title": "中" * 200})
check("标题超长截断到 120", len(m["title"]) == 120, len(m["title"]))

# 参数生成：成对 -metadata key=value
args = mc.build_metadata_args({"title": "T", "artist": "A"})
check("参数成对生成", args == ["-metadata", "title=T", "-metadata", "artist=A"], args)
check("空元数据参数为空", mc.build_metadata_args({}) == [])

# apply_metadata：插到末项（输出文件）之前
cmd = ["ffmpeg", "-i", "in.mp4", "-c", "copy", "out.mp4"]
out = mc.apply_metadata(cmd, {"title": "T"})
check("元数据插在输出文件前", out[-3] == "-metadata" and out[-2] == "title=T" and out[-1] == "out.mp4", out)
check("原命令未被改写", cmd[-1] == "out.mp4" and len(cmd) == 6, cmd)

# 无标签时命令原样复制
out2 = mc.apply_metadata(cmd, {})
check("无标签原样返回", out2 == cmd)

# 空命令不报错
check("空命令安全", mc.apply_metadata([], {"title": "T"}) == [])

# 等号取值原样保留（含空格的值整体作为一个参数）
args = mc.build_metadata_args({"comment": "a b=c"})
check("含等号/空格值保留", args == ["-metadata", "comment=a b=c"], args)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
