"""验证输出命名模板：占位符渲染、空值清理、非法字符过滤与分段回退。

模板纯函数落在 merge_core；GUI 侧的回退口径（未配置模板沿用既有自动命名）
由 test_naming_gui / test_naming_e2e 既有用例兜底。
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from merge_core import (
    build_series_name,
    build_series_parts,
    render_name_template,
)

bad = 0


def check(label: str, got: str, expect: str) -> None:
    global bad
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{label:34} -> {got!r}  (期望 {expect!r})")


print("=== 模板占位符渲染 ===")
ctx = {
    "name": "小姨你好香",
    "range": "1-20",
    "index": "3",
    "date": "20261224",
    "suffix": "收藏",
}
check("剧名", render_name_template("{name}", ctx), "小姨你好香")
check("剧名_日期", render_name_template("{name}_{date}", ctx), "小姨你好香_20261224")
check("剧名_后缀", render_name_template("{name}_{suffix}", ctx), "小姨你好香_收藏")
check("日期前缀", render_name_template("合并_{date}", ctx), "合并_20261224")
check("带区间/序号", render_name_template("{name}_{range}_{index}", ctx), "小姨你好香_1-20_3")

print()
print("=== 空值与连接符清理 ===")
empty_ctx = {"name": "", "range": "", "index": "1", "date": "", "suffix": ""}
check("剧名_后缀 后缀为空", render_name_template("{name}_{suffix}", empty_ctx), "")
check("剧名_日期 剧名日期皆空", render_name_template("{name}_{date}", empty_ctx), "")
check("区间为空不残留下划线", render_name_template("{name}_{range}", empty_ctx), "")
check("纯日期 日期为空", render_name_template("合并_{date}", empty_ctx), "合并")

print()
print("=== 非法字符与未知占位符 ===")
check("非法文件名字符被剔除", render_name_template("{name}", {"name": '剧<名>:A/B|?'}), "剧名AB")
check("未知占位符整段移除", render_name_template("{name}_{foo}", {"name": "剧名"}), "剧名")
check("空模板返回空串", render_name_template("", ctx), "")

print()
print("=== 分段（剧名 / 集数范围）与既有命名回归 ===")
PARTS = [
    ([f"小姨你好香{i}.mp4" for i in range(1, 21)], "小姨你好香", "1-20"),
    (["小姨你好香.mp4", "小姨你好香10.mp4"], "小姨你好香", "1-10"),
    (["剧名01.mp4", "剧名02.mp4"], "剧名", "1-2"),
    (["a.mp4", "b.mp4"], "", ""),
    (["单文件.mp4"], "单文件", ""),
]
for paths, expect_name, expect_range in PARTS:
    name, rng = build_series_parts(paths)
    check(f"分段 {paths[0]!r}", f"{name}|{rng}", f"{expect_name}|{expect_range}")

BATCH = [
    ([f"小姨你好香{i}.mp4" for i in range(1, 21)], "小姨你好香1-20"),
    (["小姨你好香.mp4", "小姨你好香10.mp4"], "小姨你好香1-10"),
    (["剧名01.mp4", "剧名02.mp4", "剧名03.mp4"], "剧名1-3"),
    (["a.mp4", "b.mp4"], ""),
    (["单文件.mp4"], "单文件"),
]
for paths, expect in BATCH:
    check(f"既有命名 {paths[0]!r}", build_series_name(paths), expect)

print()
print(f"失败 {bad} 项")
sys.exit(1 if bad else 0)
