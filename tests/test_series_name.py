"""验证集号识别与合并命名规则。

命名统一为「剧名xx-xx」：标记词（第 / EP / 集 / 话）都不进产物名。
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from merge_core import parse_episode_number, build_series_name, group_key_for

# (文件名, 期望集号, 期望剧名)
CASES = [
    ("小姨你好香", None, "小姨你好香"),
    ("小姨你好香10", 10, "小姨你好香"),
    ("小姨你好香01", 1, "小姨你好香"),
    ("第01集", 1, ""),
    ("剧名 第12集", 12, "剧名"),
    ("剧名03话", 3, "剧名"),
    ("Show.S01E03", 3, "Show.S01"),
    ("Show.S02E10", 10, "Show.S02"),
    ("剧名[05]", 5, "剧名"),
    ("剧名（08）", 8, "剧名"),
    ("剧名.EP07", 7, "剧名"),
    ("Movie EP12", 12, "Movie"),
    ("EP03", 3, ""),
    ("第1季第5集", 5, "第1季"),
    ("2024年的电影", None, "2024年的电影"),
    ("1080p高清", None, "1080p高清"),
    ("The Bear", None, "The Bear"),
]

print("=== 单文件解析 ===")
bad = 0
for stem, expect_num, expect_base in CASES:
    info = parse_episode_number(stem)
    ok = info.number == expect_num and info.series_base == expect_base
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{stem!r:22} -> 剧名={info.series_base!r:16} 集号={info.number!r:6} "
          f"标记={info.tag!r}/{info.suffix!r}")

print()
print("=== 批量命名（统一 剧名xx-xx） ===")
BATCH = [
    ([f"小姨你好香{i}.mp4" for i in range(1, 21)], "小姨你好香1-20"),
    (["小姨你好香.mp4", "小姨你好香10.mp4"], "小姨你好香1-10"),
    (["剧名第01集.mp4", "剧名第02集.mp4", "剧名第20集.mp4"], "剧名1-20"),
    (["剧名01.mp4", "剧名02.mp4", "剧名03.mp4"], "剧名1-3"),
    (["剧名03话.mp4", "剧名04话.mp4"], "剧名3-4"),
    (["剧名.EP01.mp4", "剧名.EP02.mp4"], "剧名1-2"),
    (["Show.S01E01.mp4", "Show.S01E02.mp4", "Show.S01E10.mp4"], "Show.S01 1-10"),
    (["剧名[01].mp4", "剧名[02].mp4"], "剧名1-2"),
    (["a.mp4", "b.mp4"], ""),
    (["单文件.mp4"], "单文件"),
    (["Movie EP1.mp4", "Movie EP2.mp4", "Movie EP3.mp4"], "Movie1-3"),
]
for paths, expect in BATCH:
    got = build_series_name(paths)
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{str(paths)[:56]:58} -> {got!r}  (期望 {expect!r})")

print()
print("=== 分组键 ===")
GROUPS = [
    ("剧名第01集.mp4", "剧名"),
    ("剧名01.mp4", "剧名"),
    ("Show.S01E03.mp4", "Show.S01"),
    ("Show.S02E03.mp4", "Show.S02"),
    ("Movie EP3.mp4", "Movie"),
    ("第1季第5集.mp4", "第1季"),
]
for path, expect in GROUPS:
    got = group_key_for(path)
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{path!r:22} -> {got!r}  (期望 {expect!r})")

print()
print(f"失败 {bad} 项")
sys.exit(1 if bad else 0)
