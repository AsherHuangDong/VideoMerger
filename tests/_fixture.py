# -*- coding: utf-8 -*-
"""测试公共夹具：项目根定位与 FFmpeg 二进制探测，避免测试写死本机绝对路径。

测试以单文件方式由 ``_run_all.py`` 或直接 `python tests/test_x.py` 运行，脚本目录
（tests/）自动在 ``sys.path`` 中，因此可直接 `from _fixture import FFMPEG, PROJECT_ROOT`。
"""
import os
import shutil
from pathlib import Path

#: 项目根目录（tests/ 的上一级），与运行位置无关。
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_ffmpeg() -> str:
    """按 环境变量 → PATH → 常见解压目录顺序探测 ffmpeg；都找不到退化为 "ffmpeg"。"""
    env = os.environ.get("VIDEOMERGER_FFMPEG")
    if env and Path(env).is_file():
        return env
    which = shutil.which("ffmpeg")
    if which:
        return which
    candidates = [
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
    ]
    candidates.extend(Path(r"D:\\").glob("ffmpeg-*/bin/ffmpeg.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "ffmpeg"


#: 供真机测试使用的 ffmpeg 路径；干净机缺失时真机用例自行处理失败。
FFMPEG = _resolve_ffmpeg()


def _resolve_ffprobe() -> str:
    """ffprobe 优先与 ffmpeg 同目录，其次环境变量 / PATH / 常见目录。"""
    sibling = Path(FFMPEG).with_name("ffprobe.exe") if FFMPEG else None
    if sibling and sibling.is_file():
        return str(sibling)
    env = os.environ.get("VIDEOMERGER_FFPROBE")
    if env and Path(env).is_file():
        return env
    which = shutil.which("ffprobe")
    if which:
        return which
    candidates = [
        Path(r"C:\ffmpeg\bin\ffprobe.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffprobe.exe"),
    ]
    candidates.extend(Path(r"D:\\").glob("ffmpeg-*/bin/ffprobe.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "ffprobe"


#: 供真机测试使用的 ffprobe 路径。
FFPROBE = _resolve_ffprobe()
