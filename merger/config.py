"""用户配置（config.json）的读写、默认值与归一化校验。

默认值只在本模块定义一处；界面读取时不再各自写死兜底。``normalize_config``
负责把磁盘上读到的配置与默认值合并，并对枚举/整型/布尔做合法值校验，
非法或缺失的值回退到默认值；未知键保留，便于向前兼容。
"""

import json
import shutil
import sys
from pathlib import Path

from merger.constants import CONFIG_PATH, TASKS_PATH

# 合并模式：零损失流复制 / H264 重编码 / H265 重编码 / AV1 重编码 / 播放列表
MODE_CHOICES = ("lossless", "h264", "h265", "av1", "playlist")
# x264 / NVENC 编码预设
PRESET_CHOICES = (
    "ultrafast", "superfast", "veryfast", "faster", "fast",
    "medium", "slow", "slower",
)
# 裁剪精度：copy=无损流复制按关键帧对齐，exact=重编码帧级精确
TRIM_MODE_CHOICES = ("copy", "exact")
# 主题
THEME_CHOICES = ("light", "dark")
# 并发任务数
CONCURRENCY_CHOICES = (1, 2, 3, 4)

# 集中默认值（缺键或值非法时回退到此）。
DEFAULTS: dict[str, object] = {
    "ffmpeg": "",
    "mode": "lossless",
    "crf": 16,
    "preset": "medium",
    "open_folder": True,
    "ssd_workspace": False,
    "ssd_dir": r"D:\vmerge_work",
    "output_dir": "",
    "concurrency": 2,
    "theme": "light",
    "wait_download": True,
    "archive_output": False,
    "deep_probe": False,
    "auto_delete_sources": True,
    "trim_mode": "exact",
    "unify_output": False,
    "unify_canvas": True,
    "canvas_ratio": "auto",
    "name_template": "",
    "name_suffix": "",
    "intro_path": "",
    "outro_path": "",
}

_BOOL_KEYS = (
    "open_folder", "ssd_workspace", "wait_download", "deep_probe",
    "archive_output", "auto_delete_sources", "unify_output", "unify_canvas",
)
_STR_KEYS = (
    "ffmpeg", "ssd_dir", "output_dir", "canvas_ratio",
    "name_template", "name_suffix", "intro_path", "outro_path",
)


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "y")
    return default


def _as_int(value: object, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def normalize_config(raw: dict | None) -> dict:
    """把读到的原始配置合并默认值并校验合法值，返回可直接使用的配置字典。"""
    raw = raw if isinstance(raw, dict) else {}
    result: dict[str, object] = dict(DEFAULTS)

    for key, default in DEFAULTS.items():
        if key not in raw:
            continue
        value = raw[key]

        if key in _BOOL_KEYS:
            result[key] = _as_bool(value, bool(default))
        elif key == "mode":
            result[key] = str(value) if str(value) in MODE_CHOICES else default
        elif key == "preset":
            result[key] = str(value) if str(value) in PRESET_CHOICES else default
        elif key == "trim_mode":
            result[key] = str(value) if str(value) in TRIM_MODE_CHOICES else default
        elif key == "theme":
            result[key] = str(value) if str(value) in THEME_CHOICES else default
        elif key == "concurrency":
            result[key] = _as_int(value, 1, 4, int(default))
        elif key == "crf":
            result[key] = _as_int(value, 0, 51, int(default))
        elif key in _STR_KEYS:
            result[key] = str(value)
        else:
            result[key] = value

    # 保留磁盘上出现、但本版本不认识的键（向前兼容，后续版本可识别）。
    for key, value in raw.items():
        if key not in DEFAULTS:
            result[key] = value
    return result


def _migrate_legacy_meipass() -> None:
    """把旧版写进 PyInstaller 解包临时目录的配置迁到持久目录。

    旧版单文件包把 config.json/tasks.json 落在每次重建的 ``_MEIPASS``
    里，重启后即丢失。首次在新持久目录启动时，若目标尚不存在、而本次解包
    目录留有旧文件，复制一次；找不到旧文件就直接走默认值，不报错。
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    legacy = Path(meipass)
    for target in (CONFIG_PATH, TASKS_PATH):
        if target.exists():
            continue
        src = legacy / target.name
        if src.is_file():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
            except OSError:
                pass


def load_config() -> dict:
    """读取本地配置并归一化；文件缺失或损坏时返回默认配置。"""
    _migrate_legacy_meipass()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return normalize_config(raw)


def save_config(data: dict) -> None:
    try:
        CONFIG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- 出片参数预设

# 可被一组预设整体覆盖的出片参数；环境类（路径/并发/主题）不进预设。
PRESET_KEYS = (
    "mode", "crf", "preset", "trim_mode", "unify_canvas", "canvas_ratio",
    "name_template", "name_suffix", "auto_delete_sources",
)


def get_presets(config: dict) -> dict:
    """读取已保存的参数预设；结构非法时返回空字典。"""
    raw = config.get("presets")
    return raw if isinstance(raw, dict) else {}


def preset_fields(snapshot: dict) -> dict:
    """从当前参数快照里只保留预设关心的字段。"""
    return {key: snapshot[key] for key in PRESET_KEYS if key in snapshot}


def save_preset(config: dict, name: str, snapshot: dict) -> None:
    """把一组参数存为命名预设；同名覆盖。"""
    name = (name or "").strip()
    if not name:
        return
    presets = get_presets(config)
    presets[name] = preset_fields(snapshot)
    config["presets"] = presets


def delete_preset(config: dict, name: str) -> None:
    """删除命名预设；不存在时静默忽略。"""
    presets = get_presets(config)
    presets.pop(name, None)
    config["presets"] = presets
