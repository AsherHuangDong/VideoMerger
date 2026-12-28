# -*- coding: utf-8 -*-
"""P1-2 批量规整命名 / P1-3 多段导出规划：纯函数用例。

规划逻辑落在 merge_core；GUI 对话框冒烟在对应界面测试里覆盖。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from merge_core import (  # noqa: E402
    build_remux_cmd, build_screenshot_cmd, build_track_extract_cmd,
    plan_clip_exports, plan_regularize_names, plan_remux_exports,
    plan_segment_exports, plan_screenshot_exports, probe_track_streams,
    track_extract_extension,
)
from merger.utils import trims_to_csv, parse_trims_csv  # noqa: E402

bad = 0


def check(label: str, got, expect) -> None:
    global bad
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{label:36} -> {got!r}  (期望 {expect!r})")


WORK = Path(tempfile.mkdtemp(prefix="vm_regplan_"))


def make(name: str) -> str:
    p = WORK / name
    p.write_bytes(b"\0")
    return str(p)


print("=== P1-2 规整命名规划 ===")
files = [
    make("小姨你好香1.mp4"),
    make("小姨你好香2.mp4"),
    make("剧名第03集.mp4"),
    make("剧名03.mp4"),
    make("无集号.mp4"),
    make("剧名1-13.mp4"),
]
plan = plan_regularize_names(files)
by_stem = {item["old_stem"]: item for item in plan}
check("项数与入参一致", len(plan), 6)
check("单集号补零", by_stem["小姨你好香1"]["new_stem"], "小姨你好香01")
check("第/集标记词去除", by_stem["剧名第03集"]["new_stem"], "剧名03")
check("已规范的保持", by_stem["剧名03"]["status"], "keep")
check("无集号保持", by_stem["无集号"]["status"], "keep")
check("区间命名保持", by_stem["剧名1-13"]["status"], "keep")
check("补零项状态为 rename", by_stem["小姨你好香1"]["status"], "rename")

# 批内目标重名：一个补零后撞上另一个已规范的同名文件（磁盘占用）
dup = [make("Show1.mp4"), make("Show01.mp4")]
dup_plan = plan_regularize_names(dup)
check("补零撞上已规范文件标 conflict",
      [i["status"] for i in dup_plan], ["conflict", "keep"])

# 磁盘已存在同名文件 → conflict（目标不是自身）
disk = [make("旧名5.mp4")]
(WORK / "旧名05.mp4").write_bytes(b"\0")
disk_plan = plan_regularize_names(disk)
check("磁盘占用标 conflict", disk_plan[0]["status"], "conflict")

print()
print("=== P1-3 多段导出规划 ===")
src = make("母片.mp4")
out_dir = WORK / "segs"
out_dir.mkdir()
segs = plan_segment_exports(src, [(0.0, 10.0), (10.0, 25.0)], str(out_dir), duration=30.0)
check("两段都有效", [s["status"] for s in segs], ["ok", "ok"])
check("输出路径命名", [Path(s["out_path"]).name for s in segs],
      ["母片_part01.mp4", "母片_part02.mp4"])

bad_segs = plan_segment_exports(
    src, [(5.0, 5.0), (-1.0, 3.0), (20.0, 40.0)], str(out_dir), duration=30.0)
check("无效区间逐项标注", [s["status"] for s in bad_segs],
      ["invalid", "invalid", "invalid"])
check("越界原因", bad_segs[2]["reason"], "区间超出片长")

prefix_segs = plan_segment_exports(src, [(1.0, 2.0)], str(out_dir), prefix="合集")
check("自定义前缀命名", Path(prefix_segs[0]["out_path"]).name, "合集_part01.mp4")

print()
print("=== P3-1 多源多段片段裁剪规划 ===")
clip_dir = WORK / "clips"
clip_dir.mkdir()
a = make("母片A.mp4")
b = make("母片B.mp4")
entries = [
    {"path": a, "intervals": [(0.0, 8.0), (8.0, 20.0)], "custom": [None, None]},
    {"path": b, "intervals": [(2.0, 12.0)], "custom": [None]},
]
plan = plan_clip_exports(entries, str(clip_dir), "{name}_{seg}",
                         {a: 30.0, b: 20.0}, date_str="20260101")
check("三段都有效", [x["status"] for x in plan], ["ok", "ok", "ok"])
check("模板命名 {name}_{seg}", [x["stem"] for x in plan],
      ["母片A_01", "母片A_02", "母片B_01"])
check("全局序号占位符", [x["index"] for x in plan], [1, 2, 3])

# 逐段自定义名优先于模板
entries2 = [
    {"path": a, "intervals": [(0.0, 8.0), (8.0, 20.0)], "custom": [None, "开场片头"]},
]
plan2 = plan_clip_exports(entries2, str(clip_dir), "{name}_{seg}", {a: 30.0})
check("自定义名覆盖模板", [x["stem"] for x in plan2], ["母片A_01", "开场片头"])

# 批内重名标 conflict
entries3 = [
    {"path": a, "intervals": [(0.0, 8.0), (10.0, 18.0)], "custom": ["同名", "同名"]},
]
plan3 = plan_clip_exports(entries3, str(clip_dir), "{name}_{seg}", {a: 30.0})
check("重名逐项标 conflict", [x["status"] for x in plan3], ["conflict", "conflict"])

# 无效区间
entries4 = [{"path": a, "intervals": [(5.0, 5.0), (20.0, 40.0)], "custom": [None, None]}]
plan4 = plan_clip_exports(entries4, str(clip_dir), "{name}_{seg}", {a: 30.0})
check("无效区间标注", [x["status"] for x in plan4], ["invalid", "invalid"])

# 序号模板
entries5 = [{"path": b, "intervals": [(0.0, 5.0)], "custom": [None]}]
plan5 = plan_clip_exports(entries5, str(clip_dir), "EP{index}", {b: 20.0})
check("{index} 序号占位符", plan5[0]["stem"], "EP01")

print()
print("=== P2-1 截图抽取规划 ===")
shot_dir = WORK / "shots"
shot_dir.mkdir()
shots = [make("母片A.mp4"), make("母片B.mp4")]
plan = plan_screenshot_exports(
    shots, str(shot_dir), durations={shots[0]: 100.0, shots[1]: 100.0})
check("两项均有效", [s["status"] for s in plan], ["ok", "ok"])
check("按片长 10% 处取帧", [round(s["seek"], 2) for s in plan], [10.0, 10.0])
check("输出命名", [Path(s["out_path"]).name for s in plan],
      ["母片A_cover.jpg", "母片B_cover.jpg"])

fixed = plan_screenshot_exports(shots, str(shot_dir), seek=5.0,
                                durations={shots[0]: 100.0, shots[1]: 100.0})
check("固定时刻生效", [s["seek"] for s in fixed], [5.0, 5.0])

over = plan_screenshot_exports([shots[0]], str(shot_dir), seek=90.0,
                                durations={shots[0]: 30.0})
check("越界标 invalid", over[0]["status"], "invalid")
check("越界原因", over[0]["reason"], "定位时刻超出片长")

nodur = plan_screenshot_exports([shots[0]], str(shot_dir))
check("无时长信息取 0 秒", nodur[0]["seek"], 0.0)

illegal = [str(shot_dir / "a<b>c?.mp4")]
illegal_plan = plan_screenshot_exports(illegal, str(shot_dir), suffix="封面")
check("非法字符剥离", Path(illegal_plan[0]["out_path"]).name, "abc_封面.jpg")

cmd = build_screenshot_cmd(shots[0], str(shot_dir / "x.jpg"), 10.0, "ffmpeg")
check("命令含定位/单帧/质量", cmd[1:9], ["-y", "-loglevel", "error", "-nostdin",
                                        "-ss", "10.00", "-i", shots[0]])
check("命令出单帧 JPG",
      "-frames:v" in cmd and "-q:v" in cmd and cmd[-1].endswith(".jpg"), True)

print()
print("=== P2-2 容器转封装规划 ===")
mkv_src = [make("母片A.mp4")]
remux = plan_remux_exports(mkv_src, str(WORK), "mkv")
check("mp4 → mkv 有效", remux[0]["status"], "ok")
check("输出 .mkv", Path(remux[0]["out_path"]).name, "母片A.mkv")
same = plan_remux_exports(mkv_src, str(WORK), "mp4")
check("同容器跳过", same[0]["status"], "invalid")
check("同容器原因", same[0]["reason"], "与原容器相同，跳过")
bad_target = plan_remux_exports(mkv_src, str(WORK), "mpeg")
check("不支持容器标 invalid", bad_target[0]["status"], "invalid")
r_cmd = build_remux_cmd(mkv_src[0], str(WORK / "x.mkv"), "ffmpeg")
check("转封装流复制",
      "-c" in r_cmd and "copy" in r_cmd and r_cmd[-1].endswith(".mkv"), True)

print()
print("=== P2-3 片段清单 CSV 往返 ===")
csv_text = trims_to_csv([("剧集01.mp4", 1.0, 5.5), ("剧集02.mp4", 0.0, 3.0)])
parsed = parse_trims_csv(csv_text)
check("CSV 两行", len(parsed), 2)
check("首行匹配", parsed[0]["name"], "剧集01.mp4")
check("开始秒数", round(parsed[0]["start"], 2), 1.0)
check("结束秒数(帧粒度往返)", 5.4 <= parsed[0]["end"] <= 5.52, True)

broken = parse_trims_csv("文件名,开始,结束\n坏片.mp4,00:00:05:00,00:00:03:00\n,00:00:01,00:00:02")
check("倒序/缺名逐项标注", [r["status"] for r in broken], ["invalid", "invalid"])
check("倒序原因", broken[0]["reason"], "结束必须晚于开始")

print()
print("=== P2-4 音轨/字幕抽取 ===")
check("AAC 音轨扩展名", track_extract_extension("aac", "audio"), "m4a")
check("MP3 音轨扩展名", track_extract_extension("mp3", "audio"), "mp3")
check("SRT 字幕扩展名", track_extract_extension("subrip", "subtitle"), "srt")
check("PGS 图片字幕不可抽取", track_extract_extension("pgssub", "subtitle"), "")
acmd = build_track_extract_cmd("src.mp4", "out.m4a", 0, "audio", "ffmpeg")
check("音轨映射", acmd[8], "0:a:0")
scmd = build_track_extract_cmd("src.mkv", "out.srt", 1, "subtitle", "ffmpeg")
check("字幕映射", scmd[8], "0:s:1")
check("轨抽取流复制", "-c" in acmd and "copy" in acmd, True)
check("不存在素材探测为空", probe_track_streams(str(WORK / "nope.mp4"), "ffprobe"), [])

print()
print(f"失败 {bad} 项")
sys.exit(1 if bad else 0)
