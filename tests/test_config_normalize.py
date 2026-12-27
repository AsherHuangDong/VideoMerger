"""配置归一化校验：默认值补齐、枚举/整型/布尔兜底、未知键保留。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from merger.config import DEFAULTS, MODE_CHOICES, normalize_config  # noqa: E402


def check(name, got, want):
    if got != want:
        print(f"FAIL {name}: 期望 {want!r}，实际 {got!r}")
        sys.exit(1)
    print(f"OK {name}")


# 空配置 -> 全部默认值
empty = normalize_config(None)
for key, value in DEFAULTS.items():
    check(f"默认值 {key}", empty[key], value)

# 非法枚举回退默认
bad = normalize_config({
    "mode": "hacker", "preset": "bogus", "trim_mode": "weird",
    "theme": "neon", "concurrency": 99, "crf": -3,
})
check("mode 非法回退", bad["mode"], DEFAULTS["mode"])
check("preset 非法回退", bad["preset"], DEFAULTS["preset"])
check("trim_mode 非法回退", bad["trim_mode"], DEFAULTS["trim_mode"])
check("theme 非法回退", bad["theme"], DEFAULTS["theme"])
check("concurrency 越界回退", bad["concurrency"], DEFAULTS["concurrency"])
check("crf 越界回退", bad["crf"], DEFAULTS["crf"])

# 合法枚举保留
good = normalize_config({
    "mode": "h264", "preset": "fast", "trim_mode": "copy",
    "theme": "dark", "concurrency": 4, "crf": 23,
})
check("mode 合法保留", good["mode"], "h264")
check("preset 合法保留", good["preset"], "fast")
check("trim_mode 合法保留", good["trim_mode"], "copy")
check("theme 合法保留", good["theme"], "dark")
check("concurrency 合法保留", good["concurrency"], 4)
check("crf 合法保留", good["crf"], 23)

# 布尔字符串强转
bools = normalize_config({
    "open_folder": "no", "auto_delete_sources": "1",
    "unify_canvas": 0, "wait_download": "true",
})
check("布尔 no", bools["open_folder"], False)
check("布尔 1", bools["auto_delete_sources"], True)
check("布尔 0", bools["unify_canvas"], False)
check("布尔 true", bools["wait_download"], True)

# 未知键保留（向前兼容）
future = normalize_config({"some_future_key": "keep-me"})
check("未知键保留", future["some_future_key"], "keep-me")

# 字符串键强转
strs = normalize_config({"output_dir": 12345})
check("字符串键强转", strs["output_dir"], "12345")

# 合法模式集合自洽
check("模式集合", tuple(MODE_CHOICES), ("lossless", "h264", "h265", "av1", "playlist"))

print("配置归一化测试全部通过")
