# -*- coding: utf-8 -*-
"""出片参数预设存取：字段收敛、同名覆盖、删除、非法结构兜底。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from merger import config as cfg  # noqa: E402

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


config: dict = {}
check("初始无预设", cfg.get_presets(config) == {})

snapshot = {
    "mode": "h264", "crf": 18, "preset": "fast", "trim_mode": "exact",
    "unify_canvas": True, "canvas_ratio": "16:9",
    "name_template": "{name}_{date}", "name_suffix": "收藏",
    "auto_delete_sources": False,
    # 环境类字段不应进预设
    "ffmpeg": "D:/ffmpeg.exe", "concurrency": 4, "theme": "dark",
}
cfg.save_preset(config, "收藏档", snapshot)
presets = cfg.get_presets(config)
check("预设已保存", "收藏档" in presets)
saved = presets["收藏档"]
check("环境字段被剔除", "ffmpeg" not in saved and "concurrency" not in saved, saved)
check("出片字段保留", saved["mode"] == "h264" and saved["crf"] == 18, saved)
check("后缀保留", saved["name_suffix"] == "收藏")

# 同名覆盖
cfg.save_preset(config, "收藏档", {**snapshot, "crf": 23, "auto_delete_sources": True})
check("同名覆盖", cfg.get_presets(config)["收藏档"]["crf"] == 23)

# 多预设并存
cfg.save_preset(config, "无损档", {"mode": "lossless", "trim_mode": "copy"})
check("多预设并存", len(cfg.get_presets(config)) == 2)

# 删除
cfg.delete_preset(config, "收藏档")
check("预设已删除", "收藏档" not in cfg.get_presets(config))
cfg.delete_preset(config, "不存在的档")
check("删除不存在不报错", len(cfg.get_presets(config)) == 1)

# 非法结构兜底
check("非法预设结构回空", cfg.get_presets({"presets": "oops"}) == {})

# 空名不保存
before = len(cfg.get_presets(config))
cfg.save_preset(config, "  ", snapshot)
check("空名不保存", len(cfg.get_presets(config)) == before)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
