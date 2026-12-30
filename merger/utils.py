"""与界面、合并计算无关的纯函数：格式化、时间码解析、文件名提取、大小统计、自然排序。"""

import csv
import ctypes
import io
import functools
import os
import re
import shutil
from pathlib import Path

from merger.constants import CANVAS_RATIO_CHOICES


def skipped_names_text(paths: list[str], limit: int = 8) -> str:
    """日志里简述被跳过的单文件，最多列 limit 个。"""
    if not paths:
        return ""
    text = "、".join(Path(p).name for p in paths[:limit])
    if len(paths) > limit:
        text += f" 等 {len(paths)} 个"
    return text


def ratio_label(spec: str) -> str:
    """配置值 → 下拉框显示的文字。"""
    for label, value in CANVAS_RATIO_CHOICES:
        if value == spec:
            return label
    if (spec or "").startswith("custom:"):
        return "自定义（" + spec.split(":", 1)[1] + "）"
    return CANVAS_RATIO_CHOICES[0][0]


def ratio_spec_from_label(label: str) -> str:
    """下拉框的文字 → 配置值；"自定义…" 返回 "custom" 由调用方再问。"""
    for text, value in CANVAS_RATIO_CHOICES:
        if text == label:
            return value
    return "auto"


# 连续中文（含中日韩统一表意文字）用于自动命名输出文件。
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")

# 文件名里不允许出现的 Windows/跨平台非法字符。
ILLEGAL_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def extract_chinese_name(paths: list[str], folder_name: str = "") -> str:
    """Derive an output stem from Chinese text in the sources.

    Priority: the folder name (when files came via "add folder"), then the
    first path in list order that actually contains Chinese characters.
    Returns "" when nothing Chinese is found, so caller falls back to a
    timestamped name.
    """
    if folder_name:
        match = _CJK_RE.search(folder_name)
        if match:
            return match.group(0)
    for path in paths:
        match = _CJK_RE.search(Path(path).stem)
        if match:
            return match.group(0)
    return ""


def format_time(seconds: float) -> str:
    if seconds <= 0:
        return "-"
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def format_clock(seconds: float, precise: bool = False) -> str:
    """00:00 / 1:02:03 形式的绝对时间点（裁剪区间显示用，0 也照样显示）。

    ``precise=True`` 时保留一位小数（00:01.5）。剪接点很少正好落在整秒上，
    只显示整秒会让人以为"就差一点"，实际差出去的那几帧正是重复帧和替换
    不干净的原因，所以裁剪/替换的起止时间一律按 0.1 秒显示。
    """
    total = max(0.0, float(seconds))
    if precise:
        whole, tenth = divmod(int(round(total * 10)), 10)
    else:
        whole, tenth = int(round(total)), 0
    minutes, secs = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    base = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
    return f"{base}.{tenth}" if tenth else base


def parse_clock(text: str) -> float | None:
    """把用户输入的时间转成秒：支持 90 / 1:30 / 01:02:03.5 / 1：30（全角冒号）。

    输入非法（含字母、负数、段数过多）时返回 None，由调用方提示。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    raw = raw.replace("：", ":").replace("秒", "").replace("s", "").replace("S", "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        return None
    values: list[float] = []
    for part in parts:
        try:
            values.append(float(part.strip() or 0.0))
        except ValueError:
            return None
    if any(value < 0 for value in values):
        return None
    total = 0.0
    for value in values:
        total = total * 60 + value
    return total


def frames_per_second(fps: float) -> int:
    """时间码用的每秒帧数（剪映那套 时:分:秒:帧 的最后一格）。"""
    try:
        value = int(round(float(fps or 0)))
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else 25


def format_timecode(seconds: float, fps: float = 25.0) -> str:
    """剪映风格的绝对时间码：时:分:秒:帧，例如 00:01:53:03。

    帧号按这段素材自己的帧率换算（25fps 的片子里第 3 帧就是 :03），
    这样写进对话框、列表、日志的时间点，和剪辑软件里看到的是同一个数。
    """
    per_sec = frames_per_second(fps)
    # 取"这一刻所在的那一帧"（向下取整）：1.5 秒在 25fps 里是第 37 帧（:12），
    # 这样格式化和解析能来回对上，也和剪映里看到的帧号一致。
    total_frames = int(max(0.0, float(seconds)) * per_sec + 1e-6)
    frames = total_frames % per_sec
    total_sec = total_frames // per_sec
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}:{frames:02d}"


def timecode_hint(fps: float = 25.0) -> str:
    """时间码输入提示，带上这个视频的帧号上限。"""
    per_sec = frames_per_second(fps)
    return (
        f"格式：时:分:秒:帧，例如 00:01:53:03"
        f"（{per_sec} 帧/秒，最后一格 00-{per_sec - 1:02d}；也支持 1:30、90）"
    )


def parse_timecode(text: str, fps: float = 25.0) -> float | None:
    """把 时:分:秒:帧 解析成秒；也接受 分:秒 / 秒 / 带小数的秒。

    四段式最后一格是帧号，必须小于该视频的帧率，否则返回 None（提示用户改）。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    raw = raw.replace("：", ":").replace("秒", "").replace("s", "").replace("S", "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 4:
        return None
    values: list[float] = []
    for part in parts:
        try:
            values.append(float(part.strip() or 0.0))
        except ValueError:
            return None
    if any(value < 0 for value in values):
        return None
    if len(values) == 4:
        frame = values.pop()
        per_sec = frames_per_second(fps)
        if frame >= per_sec:
            return None
        basis = values[0] * 3600 + values[1] * 60 + values[2]
        return basis + frame / per_sec
    total = 0.0
    for value in values:
        total = total * 60 + value
    return total


def format_size(size_bytes: int) -> str:
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} TB"


def total_source_size(paths: list[str]) -> int:
    return sum(Path(path).stat().st_size for path in paths if Path(path).is_file())


def short_text(text: str, limit: int = 60) -> str:
    """长文本截断到 limit 个字，超出末尾加省略号；空白返回空串。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def task_reason(task) -> str:
    """任务可展示的失败/异常原因全文：error 优先，其次自检结论。

    用鸭子类型取字段，避免工具模块反向依赖任务模型；两者都为空时返回空串。
    """
    reason = getattr(task, "error", "") or ""
    if not reason:
        reason = getattr(task, "verify_detail", "") or ""
    return reason.strip()


def trims_to_csv(rows: list[tuple[str, float, float]], fps: float = 25.0) -> str:
    """片段清单 → CSV 文本（带 UTF-8 BOM，便于 Excel 直接打开）。

    ``rows`` 为 ``(文件名, 开始秒, 结束秒)`` 三元组列表。
    """
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["文件名", "开始", "结束"])
    for name, start, end in rows:
        writer.writerow([name, format_timecode(start, fps), format_timecode(end, fps)])
    return buf.getvalue()


def parse_trims_csv(text: str) -> list[dict]:
    """解析片段清单 CSV。

    返回逐项 dict：``index / name / start / end / status / reason``，
    ``start / end`` 为秒（未通过校验时为 None），status ∈ ``ok / invalid``。
    非法行逐项标注、不中断整批；表头自动跳过。
    """
    out: list[dict] = []
    reader = csv.reader(io.StringIO(text or ""))
    rows = [r for r in reader if any((c or "").strip() for c in r)]
    if not rows:
        return out
    has_header = any(("文件名" in c or "开始" in c) for c in rows[0])
    body = rows[1:] if has_header else rows
    for i, raw in enumerate(body, start=2):
        name = (raw[0] if len(raw) > 0 else "").strip()
        start_t = (raw[1] if len(raw) > 1 else "").strip()
        end_t = (raw[2] if len(raw) > 2 else "").strip()
        item: dict[str, object] = {
            "index": i, "name": name, "start": None, "end": None,
            "status": "ok", "reason": "",
        }
        if not name:
            item["status"], item["reason"] = "invalid", "缺少文件名"
            out.append(item)
            continue
        start = parse_timecode(start_t, 25.0)
        end = parse_timecode(end_t, 25.0)
        if start is None or end is None:
            item["status"], item["reason"] = "invalid", "时间格式不对"
            out.append(item)
            continue
        if end <= start:
            item["status"], item["reason"] = "invalid", "结束必须晚于开始"
            out.append(item)
            continue
        item["start"], item["end"] = round(start, 3), round(end, 3)
        out.append(item)
    return out


# ---------------------------------------------------------------- 自然排序

# 「按文件名排序」要和 Windows 资源管理器一致：数字按数值比、扩展名里的
# 数字不参与主名比较。优先调系统 StrCmpLogicalW，拿不到时退回纯 Python 实现。
_LOGICAL_CMP = None
if os.name == "nt":
    try:
        _shlwapi = ctypes.WinDLL("shlwapi")
        _shlwapi.StrCmpLogicalW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        _shlwapi.StrCmpLogicalW.restype = ctypes.c_int
        _LOGICAL_CMP = _shlwapi.StrCmpLogicalW
    except (OSError, AttributeError):  # pragma: no cover - 老系统兜底
        _LOGICAL_CMP = None


def split_name(text: str) -> tuple[str, str]:
    """把文件名拆成 (主名, 扩展名)；``.mp4`` 这类以点开头的整体算主名。"""
    dot = text.rfind(".")
    if dot <= 0:
        return text, ""
    return text[:dot], text[dot:]


def natural_key_part(text: str) -> tuple:
    """把一段文本切成「文本段 / 数字段」交替的可比较键。"""
    key: list[tuple[int, int, str, str]] = []
    for part in re.split(r"(\d+)", text):
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part), part, ""))
        else:
            key.append((1, 0, part.casefold(), part))
    return tuple(key)


def natural_key(text: str) -> tuple:
    """文件名自然序键：主名与扩展名分开比较。"""
    stem, ext = split_name(text)
    return (natural_key_part(stem), natural_key_part(ext))


def natural_cmp(a: str, b: str) -> int:
    """按 Windows 资源管理器的自然序比较两个文件名。"""
    if _LOGICAL_CMP is not None:
        result = _LOGICAL_CMP(a, b)
        if result:
            return result
        return (a > b) - (a < b)
    key_a, key_b = natural_key(a), natural_key(b)
    return (key_a > key_b) - (key_a < key_b)


def natural_cmp_paths(a: str, b: str) -> int:
    """按文件名自然序比较两个完整路径（同名时按整条路径兜底）。"""
    result = natural_cmp(Path(a).name, Path(b).name)
    if result:
        return result
    return (a.casefold() > b.casefold()) - (a.casefold() < b.casefold())


def sort_paths_naturally(paths: list[str]) -> list[str]:
    """按文件名自然序返回排序后的副本。"""
    return sorted(paths, key=functools.cmp_to_key(natural_cmp_paths))


def normalize_path(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return path.lower()


#: 异常类别（供弹窗 / 历史 / 日志统一文案口径，无头回归可直接断言）
ERR_FFMPEG_MISSING = "ffmpeg_missing"
ERR_SOURCE_BROKEN = "source_broken"
ERR_VERIFY_FAILED = "verify_failed"
ERR_DISK_FULL = "disk_full"


def build_error_text(kind: str, detail: str = "") -> str:
    """按异常类别生成统一的用户可读文案。

    detail 为具体补充（文件名、异常信息、自检详情、盘满说明等）。
    纯函数、不依赖界面控件，便于无头回归直接断言关键文案。
    """
    detail = str(detail or "").strip()
    if kind == ERR_FFMPEG_MISSING:
        base = "找不到 FFmpeg，请在设置里指定 ffmpeg.exe"
        return f"{base}（{detail}）" if detail else base
    if kind == ERR_SOURCE_BROKEN:
        if detail:
            return f"素材无法读取：{detail}"
        return "素材无法读取，请检查文件是否损坏或被占用。"
    if kind == ERR_VERIFY_FAILED:
        if detail:
            return f"自检未通过：{detail}"
        return "自检未通过：输出时长/帧数与预期不符。"
    if kind == ERR_DISK_FULL:
        return detail or "目标盘空间不足，请更换输出目录或清理空间。"
    return detail or "合并失败，请查看运行日志。"


#: 可重新排队的终态（失败 / 中断 / 取消都允许再跑一次）
RETRYABLE_STATUSES = ("失败", "已中断", "已取消")
#: 仍占着队列名额的活跃状态（重试 / 入队去重时视为已在队）
ACTIVE_TASK_STATUSES = ("排队中", "执行中", "暂停中", "已暂停", "取消中")


def active_duplicate(tasks, output: str, exclude=None):
    """返回与 ``output`` 相同且处于活跃状态的其它任务；没有则返回 None。

    重试 / 再次入队时用它去重：同一输出名在队列里只允许一条活跃任务，
    避免点两次重试排出两条写向同一产物的任务。
    """
    out = (output or "").strip()
    if not out:
        return None
    for task in tasks:
        if task is exclude:
            continue
        if str(getattr(task, "output", "")) == out and \
                getattr(task, "status", "") in ACTIVE_TASK_STATUSES:
            return task
    return None


def check_free_space(target: str, needed_bytes: int) -> tuple[bool, str]:
    """检查目标盘可用空间是否够放得下输出。"""
    try:
        free = shutil.disk_usage(str(Path(target))).free
    except OSError:
        return True, ""
    if needed_bytes <= 0:
        return True, ""
    # 流复制时输出大小约等于源大小；重编码时可能略大，留 15% 余量。
    required = int(needed_bytes * 1.15)
    if free < required:
        return False, (
            f"目标盘空间不足：约需 {format_size(required)}，"
            f"当前仅剩 {format_size(free)}。请更换输出目录或清理空间。"
        )
    return True, ""


def cleanup_temps(temps: list[str]) -> None:
    """清理本轮产生的临时目录/文件；单个失败不中断其余。"""
    for path in temps:
        try:
            candidate = Path(path)
            if candidate.is_dir():
                shutil.rmtree(candidate, ignore_errors=True)
            else:
                candidate.unlink(missing_ok=True)
        except OSError:
            pass


def delete_partial_output(output: str) -> None:
    """删除合并失败后留下的半成品输出文件。"""
    try:
        candidate = Path(output)
        if candidate.is_file():
            candidate.unlink()
    except OSError:
        pass
