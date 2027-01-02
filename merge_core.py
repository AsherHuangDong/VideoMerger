"""FFmpeg video concatenation core: probing, command building and progress running."""

from __future__ import annotations

import ctypes
import array
import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from merger.utils import (  # noqa: F401 - 门面再导出，保持 mc./vm. 属性访问兼容
    ILLEGAL_NAME_CHARS,
    natural_cmp,
    natural_cmp_paths,
    natural_key,
    natural_key_part,
    sort_paths_naturally,
    split_name,
)
from merger.naming import (  # noqa: F401 - 门面再导出，保持 mc./vm. 属性访问兼容
    EpisodeInfo,
    _EPISODE_RANGE_RES,
    _EPISODE_RES,
    _clean_base,
    build_series_name,
    build_series_parts,
    parse_episode_number,
    plan_regularize_names,
    render_name_template,
    scan_name_candidates,
)

# 兼容旧私有别名：文件名非法字符正则现归 utils。
_ILLEGAL_NAME_CHARS = ILLEGAL_NAME_CHARS

VIDEO_EXTS = {
    ".mp4", ".mkv", ".mov", ".avi", ".m4v", ".ts", ".webm",
    ".flv", ".wmv", ".mpg", ".mpeg", ".3gp", ".vob",
}

# 转封装可输出的目标容器：后缀 -> 界面标签。
REMUX_TARGETS: dict[str, str] = {
    "mp4": "MP4 (.mp4)", "mkv": "MKV (.mkv)", "mov": "MOV (.mov)",
    "avi": "AVI (.avi)", "webm": "WebM (.webm)",
}

FALLBACK_FFMPEG_DIRS = [
    r"C:\ffmpeg\bin",
    r"C:\Program Files\ffmpeg\bin",
]


def no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def find_binary(name: str, explicit: Optional[str] = None) -> Optional[str]:
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    for folder in FALLBACK_FFMPEG_DIRS:
        candidate = Path(folder) / (name + ".exe" if os.name == "nt" else name)
        if candidate.is_file():
            return str(candidate)
    return None


class MergeCancelled(Exception):
    """Raised when the user cancels a merge while a helper step is running."""


def error_log_dir() -> Path:
    """目录：被吞异常的完整 traceback 落盘处（独立于可被清理的临时件）。"""
    folder = Path(tempfile.gettempdir()) / "videomerger_errors"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def record_exception(exc: BaseException, context: str = "") -> str:
    """把原始 traceback 写到错误日志目录，返回日志路径；落盘失败返回空串。

    界面/队列只保留可读结论（``str(exc)``），完整堆栈留在这里供排查——
    宽兜底若连栈一起丢，线上报错就只剩一句无法定位的消息。
    """
    try:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = error_log_dir() / f"error_{stamp}_{os.getpid()}.log"
        body = [
            f"context: {context}",
            f"type: {type(exc).__name__}",
            f"message: {exc}",
            "",
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        ]
        path.write_text("\n".join(body), encoding="utf-8", errors="replace")
        return str(path)
    except OSError:
        return ""


def record_step_failure(cmd: list[str], returncode: int, stderr: str = "") -> None:
    """helper 步骤非零退出时，把命令行/退出码/stderr 尾部追加到步骤日志。

    与主合并的 stderr 日志互补：裁剪、单独重编码、统一时间基这些内部步骤
    原先只把 stderr 尾部拼进失败消息，命令行没留下，事后对不上参数。
    """
    try:
        path = error_log_dir() / f"steps_{os.getpid()}.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        tail = (stderr or "").strip()[-500:]
        with path.open("a", encoding="utf-8", errors="replace") as handle:
            handle.write(f"[{stamp}] 退出码 {returncode}\n")
            handle.write("命令：" + " ".join(cmd) + "\n")
            if tail:
                handle.write("stderr：" + tail + "\n")
            handle.write("-" * 60 + "\n")
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    """True when a process with this PID is still running.

    Windows-safe: ``os.kill(pid, 0)`` would TERMINATE the process on Windows,
    so the check goes through OpenProcess/GetExitCodeProcess instead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def temp_tag() -> str:
    """Prefix for every temp artefact, tagged with the owning PID.

    The PID lets a later run recognise leftovers from a crashed/killed
    session and delete them instead of letting them eat disk forever.
    """
    return f"videomerge_{os.getpid()}_"


# 匹配带 PID 标记的新格式临时文件名：videomerge_12345_sel_xxxx
_TEMP_PID_RE = re.compile(r"^videomerge_(\d+)_")


def cleanup_stale_temp_files(extra_dirs: Optional[list[str]] = None) -> tuple[int, int]:
    """Delete temp artefacts left behind by dead runs.

    Scans the system temp dir (plus the optional SSD workspaces) for anything
    this tool created. Two cases are handled:

    * ``videomerge_<pid>_xxx`` — the current naming, which carries the owning
      PID. Deleted only when that PID is no longer alive, so a second running
      instance of the tool is never disturbed.
    * ``videomerge_sel_xxx`` / ``videomerge_tb_xxx`` / ``videomerge_xxx.log``
      — the legacy naming from before PID tagging. These carry no owner, so
      they are deleted only when they have not been touched for a while.

    Returns (number of items removed, bytes freed).
    """
    removed = 0
    freed = 0
    my_pid = os.getpid()
    legacy_cutoff = time.time() - 3600.0  # 一小时没动过的旧格式残留可以清掉

    def size_of(path: Path) -> int:
        if path.is_file():
            try:
                return path.stat().st_size
            except OSError:
                return 0
        total = 0
        try:
            for item in path.rglob("*"):
                if item.is_file():
                    try:
                        total += item.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
        return total

    def drop(entry: Path) -> None:
        nonlocal removed, freed
        freed += size_of(entry)
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass

    def sweep(folder: Path) -> None:
        nonlocal removed, freed
        try:
            entries = list(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.name.startswith("videomerge_"):
                continue
            match = _TEMP_PID_RE.match(entry.name)
            if match:
                pid = int(match.group(1))
                if pid == my_pid or _pid_alive(pid):
                    continue          # 仍被某个活着的会话使用
                drop(entry)
                continue
            # 旧格式（没有 PID 标记）：只有在很久没人动过时才敢清。
            try:
                if entry.stat().st_mtime > legacy_cutoff:
                    continue
            except OSError:
                continue
            drop(entry)

    sweep(Path(tempfile.gettempdir()))
    for folder in extra_dirs or []:
        if not folder:
            continue
        # SSD workspaces are named vmerge_<timestamp>_<pid>
        try:
            entries = list(Path(folder).iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or not entry.name.startswith("vmerge_"):
                continue
            try:
                pid = int(entry.name.rsplit("_", 1)[-1])
            except ValueError:
                continue
            if pid == my_pid or _pid_alive(pid):
                continue
            freed += size_of(entry)
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1

    # 错误/步骤日志是有意保留供排查的，不按临时件清，但超过 7 天的旧日志
    # 顺手回收，避免长期累积占盘。
    try:
        old_cutoff = time.time() - 7 * 86400
        for entry in error_log_dir().iterdir():
            if not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < old_cutoff:
                    entry.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass
    return removed, freed


def _terminate_process(process: subprocess.Popen) -> None:
    """Stop an ffmpeg process and wait until the file handles are released."""
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=10)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


PROCESS_SUSPEND_RESUME = 0x0800


def set_process_paused(pid: int, paused: bool) -> bool:
    """Suspend / resume a running child process (Windows only).

    Used by the queue's pause button: FFmpeg keeps its file handles and its
    decoded state, so a paused merge can continue from exactly where it was
    instead of starting over. Returns True when the kernel call succeeded.
    """
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [
            ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32,
        ]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, int(pid))
        if not handle:
            return False
        try:
            ntdll = ctypes.windll.ntdll
            call = ntdll.NtSuspendProcess if paused else ntdll.NtResumeProcess
            call.argtypes = [ctypes.c_void_p]
            call.restype = ctypes.c_long
            return call(handle) == 0
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError, ValueError):
        return False


def _wait_while_paused(
    process: subprocess.Popen,
    pause_event,
    cancel_event=None,
    on_pause_state=None,
) -> bool:
    """Hold here while the user asked for a pause; True means "keep running".

    The child is really suspended (not just ignored), otherwise FFmpeg would
    keep burning CPU and disk while the task claims to be paused.
    """
    if pause_event is None or not pause_event.is_set():
        return True
    suspended = set_process_paused(process.pid, True)
    if on_pause_state:
        on_pause_state(True, suspended)
    try:
        while pause_event.is_set():
            if cancel_event is not None and cancel_event.is_set():
                return False
            time.sleep(0.15)
    finally:
        if suspended:
            set_process_paused(process.pid, False)
        if on_pause_state:
            on_pause_state(False, suspended)
    return not (cancel_event is not None and cancel_event.is_set())


def run_ffmpeg_step(
    cmd: list[str],
    cancel_event=None,
    pause_event=None,
    on_pause_state=None,
) -> tuple[int, str]:
    """Run one ffmpeg helper step, aborting as soon as cancel is requested.

    The old code used a blocking ``subprocess.run``, so a cancel could not
    take effect until the step had finished on its own — with H264 mode that
    meant re-encoding every remaining segment before anything stopped.
    ``pause_event`` (when set) suspends the child until it is cleared again.
    Returns (returncode, stderr text).
    """
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as errfile:
        process = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=errfile,
            creationflags=no_window_flags(),
        )
        while True:
            if pause_event is not None and pause_event.is_set():
                if not _wait_while_paused(process, pause_event, cancel_event, on_pause_state):
                    _terminate_process(process)
                    return -1, "已取消"
                continue
            try:
                returncode = process.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if cancel_event is not None and cancel_event.is_set():
                    _terminate_process(process)
                    return -1, "已取消"
        errfile.seek(0)
        stderr = errfile.read()
        if returncode != 0:
            record_step_failure(cmd, returncode, stderr)
        return returncode, stderr


def plan_segment_exports(
    src: str,
    intervals: list[tuple[float, float]],
    out_dir: str,
    prefix: str = "",
    duration: float = 0.0,
) -> list[dict]:
    """单文件多段区间批量导出规划（P1-3）：校验区间并生成输出路径。

    ``intervals`` 为 ``(开始秒, 结束秒)``；``duration`` 为源片时长（>0 时才校验上界）。
    返回逐项计划：``index / start / end / out_path / status / reason``，
    ``status`` 为 ``ok`` 或 ``invalid``。纯规划，不执行导出。
    """
    src_path = Path(src)
    stem = prefix or src_path.stem
    out_dir_path = Path(out_dir)
    planned: list[dict] = []
    for index, pair in enumerate(intervals, start=1):
        try:
            start = float(pair[0] or 0.0)
            end = float(pair[1] or 0.0)
        except (TypeError, ValueError, IndexError):
            planned.append({"index": index, "start": 0.0, "end": 0.0,
                            "out_path": "", "status": "invalid", "reason": "区间不是有效数字"})
            continue
        item: dict[str, object] = {
            "index": index, "start": start, "end": end,
            "out_path": "", "status": "ok", "reason": "",
        }
        if start < 0:
            item["status"], item["reason"] = "invalid", "开始时间不能为负"
        elif end <= start:
            item["status"], item["reason"] = "invalid", "结束时间必须晚于开始时间"
        elif duration > 0 and end > duration + 0.05:
            item["status"], item["reason"] = "invalid", "区间超出片长"
        else:
            safe = _ILLEGAL_NAME_CHARS.sub("", stem).strip(" _-.") or "片段"
            out_path = out_dir_path / f"{safe}_part{index:02d}.mp4"
            item["out_path"] = str(out_path)
        planned.append(item)
    return planned


def plan_clip_exports(
    entries: list[dict],
    out_dir: str,
    template: str = "",
    duration_map: Optional[dict[str, float]] = None,
    date_str: str = "",
) -> list[dict]:
    """多源 × 多区间片段裁剪规划（P3-1）：纯规划不落盘。

    ``entries`` 逐项：``path`` 源路径、``intervals`` ``[(开始秒, 结束秒), ...]``、
    ``custom`` 与区间一一对应的逐段自定义名（``None`` 走模板）。

    命名：自定义名优先；否则按 ``template`` 占位符渲染——``{name}`` 源文件名、
    ``{seg}`` 片内段号、``{index}`` 全局序号、``{date}`` 日期、``{suffix}`` 后缀。
    返回逐项 dict：``index / path / seg / start / end / stem / out_path / status / reason``，
    status ∈ ``ok / invalid / conflict``。
    """
    duration_map = duration_map or {}
    out_dir_path = Path(out_dir)
    planned: list[dict] = []
    global_idx = 1
    for entry in entries:
        src = str(entry["path"])
        src_path = Path(src)
        total = float(duration_map.get(src, 0.0) or 0.0)
        intervals = entry.get("intervals", [])
        customs = entry.get("custom", [])
        for seg, pair in enumerate(intervals, start=1):
            item: dict[str, object] = {
                "index": global_idx, "path": src, "seg": seg,
                "start": 0.0, "end": 0.0, "stem": "", "out_path": "",
                "status": "ok", "reason": "",
            }
            try:
                start = float(pair[0] or 0.0)
                end = float(pair[1] or 0.0)
            except (TypeError, ValueError, IndexError):
                item["status"], item["reason"] = "invalid", "区间不是有效数字"
                planned.append(item)
                global_idx += 1
                continue
            item["start"], item["end"] = start, end
            if start < 0:
                item["status"], item["reason"] = "invalid", "开始时间不能为负"
            elif end <= start:
                item["status"], item["reason"] = "invalid", "结束必须晚于开始"
            elif total > 0 and end > total + 0.05:
                item["status"], item["reason"] = "invalid", "区间超出片长"
            else:
                custom = customs[seg - 1] if seg - 1 < len(customs) else None
                if custom and str(custom).strip():
                    stem = str(custom).strip()
                else:
                    ctx = {
                        "name": src_path.stem, "seg": f"{seg:02d}",
                        "index": f"{global_idx:02d}",
                        "date": date_str or time.strftime("%Y%m%d"), "suffix": "",
                    }
                    stem = render_name_template(template, ctx) or f"{src_path.stem}_part{seg:02d}"
                stem = _ILLEGAL_NAME_CHARS.sub("", stem).strip(" _-.") or f"片段{global_idx:02d}"
                item["stem"] = stem
                item["out_path"] = str(out_dir_path / f"{stem}.mp4")
            planned.append(item)
            global_idx += 1

    # 批内重名（忽略大小写）：所有撞名项一并标 conflict
    stem_counts: dict[str, int] = {}
    for item in planned:
        if item["status"] == "ok":
            key = str(item["stem"]).lower()
            stem_counts[key] = stem_counts.get(key, 0) + 1
    for item in planned:
        if item["status"] == "ok" and stem_counts.get(str(item["stem"]).lower(), 0) > 1:
            item["status"], item["reason"] = "conflict", "与其他片段重名"
    return planned


def plan_screenshot_exports(
    sources: list[str],
    out_dir: str,
    seek: Optional[float] = None,
    durations: Optional[dict[str, float]] = None,
    suffix: str = "cover",
) -> list[dict]:
    """封面/截图批量抽取规划（P2-1）：为每个素材算定位时刻与输出路径，纯规划不落盘。

    ``seek`` 为固定秒数；``None`` 时按片长约 10% 处取帧（时长未知则取 0 秒）。
    ``durations`` 为 ``path -> 片长秒数``。返回逐项 dict：
    ``path / src_name / seek / out_path / status / reason``，status ∈ ``ok / invalid``。
    """
    durations = durations or {}
    out_dir_path = Path(out_dir)
    planned: list[dict] = []
    for index, src in enumerate(sources, start=1):
        src_path = Path(src)
        total = float(durations.get(src, 0.0) or 0.0)
        if seek is None:
            ts = max(0.5, total * 0.1) if total > 1 else 0.0
        else:
            ts = max(0.0, float(seek))
        item: dict[str, object] = {
            "index": index, "path": src, "src_name": src_path.name,
            "seek": ts, "out_path": "", "status": "ok", "reason": "",
        }
        if total > 0 and ts > total + 0.05:
            item["status"], item["reason"] = "invalid", "定位时刻超出片长"
            planned.append(item)
            continue
        safe_stem = _ILLEGAL_NAME_CHARS.sub("", src_path.stem).strip(" _-.") or f"片段{index:02d}"
        safe_suffix = _ILLEGAL_NAME_CHARS.sub("", suffix).strip(" _-.") or "cover"
        item["out_path"] = str(out_dir_path / f"{safe_stem}_{safe_suffix}.jpg")
        planned.append(item)
    return planned


def build_screenshot_cmd(
    src: str, dst: str, seek: float, ffmpeg: str, quality: int = 2,
) -> list[str]:
    """抽取单帧截图命令：定位到目标时刻后出一张 JPG，不重编码画面。"""
    return [
        ffmpeg, "-y", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, seek):.2f}", "-i", src,
        "-frames:v", "1", "-q:v", str(int(quality)),
        "-f", "image2", dst,
    ]


def plan_remux_exports(
    sources: list[str], out_dir: str, target: str,
) -> list[dict]:
    """容器转封装规划（P2-2）：流复制换容器，不重编码；纯规划不落盘。

    ``target`` 为目标容器后缀（mp4/mkv/mov/avi/webm）。返回逐项 dict：
    ``index / path / src_name / out_path / status / reason``，
    status ∈ ``ok / invalid``。与原容器相同或目标不受支持时标 invalid。
    """
    target = (target or "").lower().lstrip(".")
    out_dir_path = Path(out_dir)
    planned: list[dict] = []
    for index, src in enumerate(sources, start=1):
        src_path = Path(src)
        item: dict[str, object] = {
            "index": index, "path": src, "src_name": src_path.name,
            "out_path": "", "status": "ok", "reason": "",
        }
        if target not in REMUX_TARGETS:
            item["status"], item["reason"] = "invalid", "不支持的目标容器"
            planned.append(item)
            continue
        if src_path.suffix.lower() == f".{target}":
            item["status"], item["reason"] = "invalid", "与原容器相同，跳过"
            planned.append(item)
            continue
        safe_stem = _ILLEGAL_NAME_CHARS.sub("", src_path.stem).strip(" _-.") or f"片段{index:02d}"
        item["out_path"] = str(out_dir_path / f"{safe_stem}.{target}")
        planned.append(item)
    return planned


def build_remux_cmd(src: str, dst: str, ffmpeg: str) -> list[str]:
    """转封装命令：`-c copy` 直接搬家流，不重编码画面与音频。"""
    return [ffmpeg, "-y", "-loglevel", "error", "-nostdin",
            "-i", src, "-c", "copy", dst]


# GIF 导出默认参数：限帧控体积，限宽保清晰度，高度按比例自适应。
GIF_DEFAULT_FPS = 12
GIF_DEFAULT_WIDTH = 480


def plan_gif_exports(
    sources: list[str],
    out_dir: str,
    durations: Optional[dict[str, float]] = None,
    suffix: str = "gif",
) -> list[dict]:
    """GIF 批量导出规划（P3）：为每个素材算输出路径，纯规划不落盘。

    返回逐项 dict：``index / path / src_name / out_path / status / reason``，
    status ∈ ``ok / invalid``。结构与 :func:`plan_screenshot_exports` 对齐。
    """
    durations = durations or {}
    out_dir_path = Path(out_dir)
    planned: list[dict] = []
    for index, src in enumerate(sources, start=1):
        src_path = Path(src)
        item: dict[str, object] = {
            "index": index, "path": src, "src_name": src_path.name,
            "out_path": "", "status": "ok", "reason": "",
        }
        safe_stem = _ILLEGAL_NAME_CHARS.sub("", src_path.stem).strip(" _-.") or f"片段{index:02d}"
        safe_suffix = _ILLEGAL_NAME_CHARS.sub("", suffix).strip(" _-.") or "gif"
        item["out_path"] = str(out_dir_path / f"{safe_stem}_{safe_suffix}.gif")
        planned.append(item)
    return planned


def build_gif_cmd(
    src: str,
    dst: str,
    ffmpeg: str,
    fps: int = GIF_DEFAULT_FPS,
    width: int = GIF_DEFAULT_WIDTH,
    seek: float = 0.0,
    duration: float = 0.0,
) -> list[str]:
    """转 GIF 命令：单命令内完成双程调色板（split→palettegen→paletteuse）。

    ``fps`` 限帧控制体积，``width`` 限宽、高度等比自适应；``palettegen`` 按
    diff 统计配色板，``paletteuse`` 有序抖动保证色块平滑；``-loop 0`` 无限循环。
    GIF 不承载音频，音频流直接丢弃。``seek / duration`` 非零时只取该片段。
    """
    fps = max(1, int(fps or GIF_DEFAULT_FPS))
    width = max(2, int(width or GIF_DEFAULT_WIDTH))
    vf = (
        f"fps={fps},scale={width}:-1:flags=lanczos,"
        "split[a][b];[a]palettegen=stats_mode=diff[p];"
        "[b][p]paletteuse=dither=bayer:bayer_scale=3"
    )
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-nostdin"]
    if seek > 0:
        cmd.extend(["-ss", f"{seek:.3f}"])
    cmd.extend(["-i", src, "-vf", vf])
    if duration > 0:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-loop", "0", dst])
    return cmd


def plan_timeline_marks(duration: float, count: int = 10) -> list[float]:
    """把整片时长均分成 ``count`` 个取帧时刻，用于缩略图时间线预览。

    取每段中点（避开首尾关键帧边界）；时长未知（<=0）返回空列表。时刻一律
    落在 ``[0, duration]`` 内，越界时收敛到结尾。
    """
    total = max(0.0, float(duration or 0.0))
    count = max(1, int(count))
    if total <= 0:
        return []
    if count == 1:
        return [total * 0.5]
    step = total / count
    return [min(total, step * (i + 0.5)) for i in range(count)]


# ---------------------------------------------------------------- 候选切点检测
# 黑场 / 静音 / 镜头切换只做候选标记，不自动改切点；阈值均可调，检测失败返回空结果。
BLACK_DETECT_MIN_D = 0.2    # 黑场最短时长（秒），短于该值的黑屏忽略
BLACK_PIX_TH = 0.10         # blackdetect 像素亮度阈值
SILENCE_NOISE_DB = -30.0    # 判定静音的噪声阈值（dB）
SILENCE_MIN_D = 0.3         # 静音最短时长（秒）
SCENE_THRESHOLD = 0.4       # 场景切换打分阈值（0~1，越大越严）

_BLACK_RE = re.compile(
    r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)"
    r"(?:\s+black_duration:\s*([\d.]+))?")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([\d.]+)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*([\d.]+)(?:\s*\|\s*silence_duration:\s*([\d.]+))?")
_SCENE_RE = re.compile(r"pts_time:\s*([\d.]+)")


def parse_black_segments(text: str) -> list[dict]:
    """解析 blackdetect 输出，返回 ``[{start, end, duration}]``，按起点升序。"""
    segments: list[dict] = []
    for match in _BLACK_RE.finditer(text or ""):
        start, end = float(match.group(1)), float(match.group(2))
        duration = float(match.group(3)) if match.group(3) else max(0.0, end - start)
        if end > start:
            segments.append({"start": start, "end": end, "duration": duration})
    segments.sort(key=lambda item: item["start"])
    return segments


def parse_silence_segments(text: str) -> list[dict]:
    """解析 silencedetect 输出，配对 silence_start / silence_end，返回静音段列表。"""
    segments: list[dict] = []
    pending: Optional[float] = None
    for line in (text or "").splitlines():
        start_match = _SILENCE_START_RE.search(line)
        if start_match:
            pending = float(start_match.group(1))
            continue
        end_match = _SILENCE_END_RE.search(line)
        if end_match and pending is not None:
            end = float(end_match.group(1))
            duration = float(end_match.group(2)) if end_match.group(2) else max(0.0, end - pending)
            if end > pending:
                segments.append({"start": pending, "end": end, "duration": duration})
            pending = None
    segments.sort(key=lambda item: item["start"])
    return segments


def parse_scene_points(text: str) -> list[float]:
    """解析 showinfo 输出的命中帧时刻，返回去重升序的镜头切换点列表。"""
    points = [float(m.group(1)) for m in _SCENE_RE.finditer(text or "")]
    return sorted(set(points))


def build_blackdetect_cmd(path: str, ffmpeg: str,
                          min_d: float = BLACK_DETECT_MIN_D,
                          pix_th: float = BLACK_PIX_TH) -> list[str]:
    """黑场检测命令：blackdetect 滤镜，结果写 stderr，不落盘。"""
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-i", path,
        "-vf", f"blackdetect=d={max(0.05, min_d):.2f}:pix_th={pix_th:.2f}",
        "-an", "-f", "null", "-",
    ]


def build_silencedetect_cmd(path: str, ffmpeg: str,
                            noise_db: float = SILENCE_NOISE_DB,
                            min_d: float = SILENCE_MIN_D) -> list[str]:
    """静音检测命令：silencedetect 滤镜，结果写 stderr，不落盘。"""
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-i", path,
        "-af", f"silencedetect=noise={noise_db:.1f}dB:d={max(0.05, min_d):.2f}",
        "-vn", "-f", "null", "-",
    ]


def build_scene_detect_cmd(path: str, ffmpeg: str,
                           threshold: float = SCENE_THRESHOLD) -> list[str]:
    """镜头切换检测命令：select 场景打分 + showinfo，命中帧时刻写 stderr。"""
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-i", path,
        "-vf", f"select='gt(scene,{threshold:.2f})',showinfo",
        "-an", "-f", "null", "-",
    ]


def detect_candidate_cuts(
    path: str,
    ffmpeg: Optional[str],
    cancel_event=None,
    min_black_d: float = BLACK_DETECT_MIN_D,
    min_silence_d: float = SILENCE_MIN_D,
    silence_db: float = SILENCE_NOISE_DB,
    scene_threshold: float = SCENE_THRESHOLD,
) -> dict[str, list]:
    """跑黑场 / 静音 / 镜头切换三类检测，汇总候选切点。

    返回 ``{"black": [...], "silence": [...], "scenes": [...]}``；任一检测不可用或
    失败，对应类别返回空列表，不抛异常。检测只读源文件、不回写切点。
    """
    result: dict[str, list] = {"black": [], "silence": [], "scenes": []}
    if not ffmpeg or not Path(ffmpeg).exists() or not Path(path).exists():
        return result

    def _run(cmd: list[str]) -> str:
        try:
            rc, stderr = run_ffmpeg_step(cmd, cancel_event=cancel_event)
            return stderr if rc == 0 else ""
        except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
            return ""

    result["black"] = parse_black_segments(_run(
        build_blackdetect_cmd(path, ffmpeg, min_black_d)))
    result["silence"] = parse_silence_segments(_run(
        build_silencedetect_cmd(path, ffmpeg, silence_db, min_silence_d)))
    result["scenes"] = parse_scene_points(_run(
        build_scene_detect_cmd(path, ffmpeg, scene_threshold)))
    return result


# ---------------------------------------------------------------- 音频波形提取
# 时间线波形：抽低采样率单声道 PCM，分段取峰值电平；无音频流 / 失败返回空列表。
WAVEFORM_SEGMENTS = 80
WAVEFORM_SAMPLE_RATE = 8000


def build_waveform_cmd(path: str, ffmpeg: str, pcm_path: str,
                       sample_rate: int = WAVEFORM_SAMPLE_RATE) -> list[str]:
    """抽取单声道 PCM(s16le) 到文件，供本地分段算电平；不落回源文件。"""
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-i", path,
        "-vn", "-ac", "1", "-ar", str(int(sample_rate)),
        "-f", "s16le", "-y", pcm_path,
    ]


def parse_pcm_waveform(raw: bytes, segments: int = WAVEFORM_SEGMENTS) -> list[float]:
    """解析 int16 LE PCM 为分段峰值电平，归一化到 ``[0, 1]``；空数据返回 []。"""
    if not raw:
        return []
    count = len(raw) // 2
    if count == 0:
        return []
    samples = array.array("h")
    samples.frombytes(raw[:count * 2])
    segments = max(1, int(segments))
    if count <= segments:
        return [min(1.0, abs(v) / 32768.0) for v in samples]
    per = count // segments
    out: list[float] = []
    for i in range(segments):
        chunk = samples[i * per:(i + 1) * per]
        peak = max((abs(v) for v in chunk), default=0)
        out.append(min(1.0, peak / 32768.0))
    return out


def extract_audio_waveform(
    path: str,
    ffmpeg: Optional[str],
    segments: int = WAVEFORM_SEGMENTS,
    cancel_event=None,
) -> list[float]:
    """抽取源片音频波形电平序列；无音频流 / 不可用 / 失败均返回空列表（空态）。"""
    if not ffmpeg or not Path(ffmpeg).exists() or not Path(path).exists():
        return []
    tmp = tempfile.NamedTemporaryFile(suffix=".pcm", delete=False)
    tmp.close()
    cmd = build_waveform_cmd(path, ffmpeg, tmp.name)
    try:
        rc, _ = run_ffmpeg_step(cmd, cancel_event=cancel_event)
        if rc != 0:
            return []
        raw = Path(tmp.name).read_bytes()
        return parse_pcm_waveform(raw, segments)
    except (OSError, subprocess.SubprocessError, ValueError, EOFError):
        return []
    finally:
        Path(tmp.name).unlink(missing_ok=True)


# 音轨编码 → 抽取文件扩展名；字幕编码 → 扩展名（仅文本字幕可抽取）。
_AUDIO_EXTS: dict[str, str] = {
    "aac": "m4a", "mp3": "mp3", "ac3": "ac3", "eac3": "ac3",
    "flac": "flac", "opus": "ogg", "vorbis": "ogg", "alac": "m4a",
    "pcm_s16le": "wav", "pcm_s24le": "wav", "pcm_f32le": "wav",
}
_SUBTITLE_EXTS: dict[str, str] = {
    "subrip": "srt", "srt": "srt", "ass": "ass", "ssa": "ass",
    "mov_text": "srt", "webvtt": "vtt",
}
# 图片型字幕（PGS/VOBSUB 等）无法流复制成文本字幕，标注不支持。
_SUBTITLE_IMAGE_CODECS = {"pgd", "pgssub", "dvd_subtitle", "hdmv_pgs_subtitle"}


def track_extract_extension(codec: str, kind: str) -> str:
    """按编码类型推断抽取文件扩展名；字幕为图片型时返回空串（不可抽取）。"""
    codec = (codec or "").lower()
    if kind == "audio":
        return _AUDIO_EXTS.get(codec, "mka")
    if codec in _SUBTITLE_IMAGE_CODECS:
        return ""
    return _SUBTITLE_EXTS.get(codec, "srt")


def probe_track_streams(path: str, ffprobe: str) -> list[dict]:
    """枚举素材里的音频轨与字幕轨（不改动现有 MediaInfo 探测）。

    返回逐项 dict：``index / kind / codec / language``；探测失败返回空列表。
    """
    if not ffprobe:
        return []
    cmd = [
        ffprobe, "-v", "error", "-show_entries",
        "stream=index,codec_type,codec_name:stream_tags=language",
        "-of", "json", path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    try:
        payload = json.loads(result.stdout or "{}")
    except ValueError:
        return []
    tracks: list[dict] = []
    audio_n = 0
    subtitle_n = 0
    for stream in payload.get("streams", []):
        kind = stream.get("codec_type")
        if kind not in ("audio", "subtitle"):
            continue
        if kind == "audio":
            ordinal = audio_n
            audio_n += 1
        else:
            ordinal = subtitle_n
            subtitle_n += 1
        tracks.append({
            "index": ordinal,
            "kind": "audio" if kind == "audio" else "subtitle",
            "codec": str(stream.get("codec_name") or ""),
            "language": str(stream.get("tags", {}).get("language") or ""),
        })
    return tracks


def build_track_extract_cmd(
    src: str, dst: str, track_index: int, kind: str, ffmpeg: str,
) -> list[str]:
    """抽取单条音轨/字幕轨命令：`-c copy` 流复制，不重编码。"""
    selector = "a" if kind == "audio" else "s"
    return [
        ffmpeg, "-y", "-loglevel", "error", "-nostdin", "-i", src,
        "-map", f"0:{selector}:{track_index}", "-c", "copy", dst,
    ]


def build_mux_tracks_cmd(
    video_src: str,
    dst: str,
    ffmpeg: str,
    audio_extras: Optional[list[str]] = None,
    subtitle_extras: Optional[list[str]] = None,
) -> list[str]:
    """把外部音轨 / 字幕软封装进成片：保留原视频与原音轨，追加附加轨，不烧录画面。

    原视频与原音轨用 ``-map 0`` 保留；每条附加音轨 / 字幕各占一个 ``-i`` 输入，
    依次 ``-map`` 追加。全程 ``-c copy`` 流复制、不重编码；字幕只封装进容器，
    不带 ``subtitles`` 滤镜，因此不会烧进画面。容器能否容纳某条轨（如 PGS 字幕
    需 MKV、Opus 进 MP4 需重编码）由 FFmpeg 校验，失败时在结果里报错。
    """
    audio_extras = list(audio_extras or [])
    subtitle_extras = list(subtitle_extras or [])
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-nostdin", "-i", video_src]
    for extra in audio_extras:
        cmd.extend(["-i", extra])
    for extra in subtitle_extras:
        cmd.extend(["-i", extra])
    # 保留原视频流与原音轨（? 表示缺流也不报错）
    cmd.extend(["-map", "0:v?", "-map", "0:a?"])
    input_index = 1
    for _ in audio_extras:
        cmd.extend(["-map", f"{input_index}:a?"])
        input_index += 1
    for _ in subtitle_extras:
        cmd.extend(["-map", f"{input_index}:s?"])
        input_index += 1
    # 首条音轨 / 字幕标 default：播放器默认选中；缺失流时该标记被忽略。
    cmd.extend(["-disposition:a:0", "default"])
    if subtitle_extras:
        cmd.extend(["-disposition:s:0", "default"])
    cmd.extend(["-c", "copy", dst])
    return cmd


def missing_track_report(
    orig_tracks: list[dict],
    after_tracks: list[dict],
    extra_audio: int = 0,
    extra_subtitle: int = 0,
) -> list[str]:
    """核对混流后轨数是否达到预期，返回缺失描述列表（空列表 = 轨齐全）。

    ``orig_tracks`` / ``after_tracks`` 为 ``probe_track_streams`` 返回结构；
    预期音轨数 = 原片音轨数 + 附加音轨数，字幕同理。流复制丢轨时按类别报短缺。
    """
    exp_audio = sum(t["kind"] == "audio" for t in orig_tracks) + extra_audio
    exp_subtitle = sum(t["kind"] == "subtitle" for t in orig_tracks) + extra_subtitle
    act_audio = sum(t["kind"] == "audio" for t in after_tracks)
    act_subtitle = sum(t["kind"] == "subtitle" for t in after_tracks)
    missing: list[str] = []
    if act_audio < exp_audio:
        missing.append(f"音轨 {act_audio}/{exp_audio}")
    if act_subtitle < exp_subtitle:
        missing.append(f"字幕 {act_subtitle}/{exp_subtitle}")
    return missing


# MP4 容器流复制兼容性受限的音频编码（保守口径：直接 -c copy 进 MP4 播放器兼容性差）
MP4_UNSAFE_AUDIO = {"opus"}


def suggest_output_container(tracks: list[dict], preferred: str = "mp4") -> dict:
    """按各轨编码判断首选容器；不兼容 preferred 时建议 MKV，返回原因清单。

    ``tracks`` 为 ``[{"kind": "audio"/"subtitle", "codec": 编码名}, ...]``。
    返回 ``{"container": 后缀, "issues": [str]}``；``issues`` 为空表示 preferred
    容器可容纳。这里只给容器建议，不触发转码。
    """
    preferred = (preferred or "mp4").lower().lstrip(".")
    issues: list[str] = []
    if preferred == "mp4":
        for track in tracks:
            codec = (track.get("codec") or "").lower()
            kind = track.get("kind")
            if kind == "audio" and codec in MP4_UNSAFE_AUDIO:
                issues.append(f"音频 {codec} 不宜流复制进 MP4")
            elif kind == "subtitle" and codec in _SUBTITLE_IMAGE_CODECS:
                issues.append(f"图片字幕 {codec} 不能封装进 MP4")
    if issues:
        return {"container": "mkv", "issues": issues}
    return {"container": preferred, "issues": []}


_AUDIO_EXT_CODEC = {
    ".aac": "aac", ".mp3": "mp3", ".flac": "flac", ".opus": "opus",
    ".ogg": "vorbis", ".m4a": "aac", ".ac3": "ac3", ".eac3": "ac3",
    ".wav": "pcm_s16le",
}
_SUBTITLE_EXT_CODEC = {
    ".srt": "subrip", ".ass": "ass", ".ssa": "ass", ".vtt": "webvtt",
    ".pgs": "pgssub", ".sub": "dvd_subtitle",
}


def tracks_from_paths(paths: list[str], kind: str) -> list[dict]:
    """按文件后缀推断附加轨编码，输出与 ``probe_track_streams`` 对齐的轨结构。"""
    mapping = _AUDIO_EXT_CODEC if kind == "audio" else _SUBTITLE_EXT_CODEC
    return [
        {"kind": kind, "codec": mapping.get(Path(p).suffix.lower(), "")}
        for p in paths
    ]


def group_key_for(path: str) -> str:
    """Group key = file stem with the trailing sequence number removed.

    视频01.mp4 -> 视频, Part1_001.mp4 -> Part1, 片段 2.mkv -> 片段,
    剧名第01集.mp4 -> 剧名（标记词「第」「集」不算剧名，同一部剧归为一组）。
    A name made only of digits keeps its stem so it still forms a valid group.
    """
    stem = Path(path).stem
    info = parse_episode_number(stem)
    if info.number is not None:
        key = info.series_base
        if not key:
            # 整个文件名都是集号（"第01集"），退而用标记词凑一个组名
            key = _clean_base(f"{info.base}{info.season}{info.tag}{info.suffix}")
        if key:
            return key
    stripped = re.sub(r"[\s_\-]*\d+$", "", stem).rstrip(" ._-")
    return stripped or stem


def group_paths_by_name(paths: list[str]) -> list[tuple[str, list[str]]]:
    """Group sources by name stem (trailing index removed), each group sorted naturally.

    Returns a stable list of (group_key, [paths]) pairs. Groups keep the order of
    their first appearance so the resulting tasks are predictable.
    """
    buckets: dict[str, list[str]] = {}
    order: list[str] = []
    for path in paths:
        key = group_key_for(path)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(path)
    groups: list[tuple[str, list[str]]] = []
    for key in order:
        members = sorted(buckets[key], key=functools.cmp_to_key(natural_cmp_paths))
        groups.append((key, members))
    return groups


def scan_folder_videos(folder: str | Path, recursive: bool = False) -> list[str]:
    """扫描文件夹里的视频。

    默认只扫描一级目录，不进子文件夹：一个文件夹里的素材通常是同一批，
    子目录里放的是别的作品，需要时用户用「添加文件」或拖拽手动加。
    """
    root = Path(folder)
    found: list[str] = []
    if recursive:
        for base, _, names in os.walk(root):
            for name in names:
                if Path(name).suffix.lower() in VIDEO_EXTS:
                    found.append(os.path.join(base, name))
    else:
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.is_file() and Path(entry.name).suffix.lower() in VIDEO_EXTS:
                        found.append(entry.path)
        except OSError:
            return []
    return sort_paths_naturally(found)


def count_subfolders(folder: str | Path) -> int:
    """统计一级子文件夹数量，给用户一个「没扫子目录」的提示。"""
    try:
        with os.scandir(folder) as entries:
            return sum(1 for entry in entries if entry.is_dir())
    except OSError:
        return 0


def select_mergeable_paths(
    candidates: list[str], existing: Optional[list[str]] = None
) -> tuple[list[str], list[str]]:
    """从候选视频里挑出「真正需要合并」的文件。

    用 ``group_key_for`` 归组：同一组至少有两个文件（把列表里已有的素材
    也算上）才需要拼接；孤零零的单文件不进列表，也就不必浪费时间体检。

    返回 ``(需要合并的, 跳过的)``，两组都按自然序排列。
    """
    ordered = list(dict.fromkeys(str(path) for path in candidates))
    if not ordered:
        return [], []
    pool = list(dict.fromkeys([str(p) for p in (existing or [])] + ordered))
    counts = Counter(group_key_for(path) for path in pool)
    keep = {path for path in ordered if counts[group_key_for(path)] >= 2}
    kept = [path for path in ordered if path in keep]
    skipped = [path for path in ordered if path not in keep]
    return kept, skipped


def _fraction(value: str, default: float) -> float:
    try:
        num, den = value.split("/", 1)
        result = float(num) / float(den)
        return result if result > 0 else default
    except (ValueError, ZeroDivisionError):
        try:
            result = float(value)
            return result if result > 0 else default
        except ValueError:
            return default


@dataclass
class MediaInfo:
    path: str
    duration: float
    width: int
    height: int
    video_codec: str
    audio_codec: Optional[str]
    fps: float
    pix_fmt: str
    sample_rate: Optional[int]
    channels: Optional[int]
    format_duration: float = 0.0
    video_duration: float = 0.0
    audio_duration: float = 0.0
    frame_count: int = 0
    video_time_base: str = ""
    # r_frame_rate 是"最大帧率"，avg_frame_rate 才是这条片子真正的平均帧率。
    # 手机/Telegram 下载的视频大量是可变帧率（VFR）：r_frame_rate 报 30，
    # 平均其实只有 24。用 30 去算「帧数 ÷ 帧率 = 时长」会凭空多算 20% 的
    # 时长（实测 1293 秒的片子被算成 1034 秒），时间码也会整体偏掉。
    avg_fps: float = 0.0
    # 实际可读帧数（逐包统计）。当源文件下载不全/损坏时，
    # 容器元数据里的 nb_frames 会谎报总帧数，必须靠实际统计才能发现。
    real_frame_count: int = 0
    declared_frame_count: int = 0
    missing_frames: int = 0
    missing_duration: float = 0.0
    truncated: bool = False
    # 像素宽高比（ffprobe 的 sample_aspect_ratio）。绝大多数视频是 1:1；
    # 老片/DVD 转码常见 10:11、64:45 这种非方形像素，播放时按显示宽高比
    # 拉伸。重编码会写 setsar=1，所以这类段必须一起统一，否则接缝处比例跳变。
    sar: str = ""

    @property
    def time_fps(self) -> float:
        """算时长/时间码该用的帧率：优先平均帧率，没有才退回最大帧率。

        可变帧率的片子（Telegram/手机录屏很常见）最大帧率会明显高于平均值，
        拿它去除帧数会把时长算短一大截。
        """
        if self.avg_fps and 1.0 < self.avg_fps < 1000.0:
            return self.avg_fps
        return self.fps or 25.0

    @property
    def vfr(self) -> bool:
        """是否可变帧率（最大帧率和平均帧率差得明显）。"""
        return bool(self.avg_fps and self.fps and abs(self.fps - self.avg_fps) / self.fps > 0.02)

    @property
    def real_duration(self) -> float:
        """实际可播放的时长（秒），而非容器声称的时长。"""
        if self.real_frame_count > 0 and self.time_fps > 0:
            return self.real_frame_count / self.time_fps
        return self.video_duration or self.duration

    @property
    def real_frames(self) -> int:
        """实际可读帧数；未统计时退回容器声明值。"""
        return self.real_frame_count or self.frame_count

    @property
    def real_audio_duration(self) -> float:
        """实际可听的音频时长。

        截断文件里音视频按同一比例被砍掉（实测：视频剩 68.2% 时音频也剩
        68.2%），所以按视频的保留比例折算音频时长。
        """
        base = self.audio_duration or self.duration
        if not self.truncated:
            return base
        declared = self.declared_frame_count or self.frame_count
        if declared > 0 and self.real_frame_count > 0:
            return base * (self.real_frame_count / declared)
        return self.real_duration

    @property
    def size_label(self) -> str:
        return f"{self.width}x{self.height}" if self.width and self.height else "-"

    @property
    def codec_label(self) -> str:
        audio = self.audio_codec or "无音频"
        return f"{self.video_codec or '?'} / {audio}"


def count_video_packets(path: str, ffprobe: str) -> int:
    """统计实际可读的视频包数量。

    容器元数据（moov/stsz）里记录的总帧数在文件被截断时仍然是"完整"的，
    只有真正逐包读一遍才能知道数据实际到哪为止。实测 160 MB 文件约 0.12 秒，
    成本远低于一次合并，因此可以对每个源文件都做。
    """
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets",
        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line)
    return 0


def decode_error_count(path: str, ffmpeg: Optional[str],
                       timeout: float = 180.0) -> int:
    """逐包解码成片，统计 stderr 里的错误行数。

    包数/尾部预检看不出花屏、损坏 NAL、坏帧这类问题——它们帧数可能还在、
    尾部也读得到，但解码时才报错。这里用 ``-f null`` 走一遍纯解码（不编码、
    不落盘），错误量级远小于一次重编码。

    返回错误行数；ffmpeg 不可用、调用失败或超时返回 ``-1``（调用方据此跳过
    这项校验，不把"工具跑不动"误判成片坏掉）。
    """
    if not ffmpeg or not Path(ffmpeg).exists():
        return -1
    if not Path(path).exists():
        return -1
    cmd = [
        ffmpeg, "-v", "error", "-nostdin", "-hide_banner",
        "-i", path, "-f", "null", "-",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return -1
    return len([ln for ln in (result.stderr or "").splitlines() if ln.strip()])


# 整段静音判据：峰值音量低于此分贝视为近乎无声。实测 440Hz 有声片峰值约 -16dB，
# AAC 静音底噪约 -91dB，-60dB 介于两者之间可稳妥区分。
SILENCE_MAX_DB = -60.0

_VOLUME_RE = re.compile(r"(mean_volume|max_volume):\s*(-?\d+(?:\.\d+)?|-inf)\s*dB")


def measure_audio_volume(path: str, ffmpeg: Optional[str],
                         timeout: float = 180.0) -> tuple[Optional[float], Optional[float]]:
    """跑 ``volumedetect`` 取成片整体均值 / 峰值音量（dB）。

    返回 ``(mean_db, max_db)``；峰值为 `-inf` 时记为 ``float("-inf")``。
    ffmpeg 不可用、文件缺失、调用失败或无音频流时对应值为 ``None``，调用方据此跳过静音判定。
    """
    if not ffmpeg or not Path(ffmpeg).exists() or not Path(path).exists():
        return None, None
    # volumedetect 的均值/峰值统计是 info 级日志，不能用 -v error 抑制，否则取不到音量行。
    # 音量只取决于音频流，-vn 跳过视频解码：大成片不再把整段视频冗余解一遍，
    # 否则收尾自检会在主线程上全片解码视频，长合集表现为“100% 卡死”。
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-vn",
        "-i", path, "-af", "volumedetect", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return None, None
    mean_db: Optional[float] = None
    max_db: Optional[float] = None
    for line in (result.stderr or "").splitlines():
        match = _VOLUME_RE.search(line)
        if not match:
            continue
        kind, raw = match.group(1), match.group(2)
        value = float("-inf") if raw == "-inf" else float(raw)
        if kind == "mean_volume":
            mean_db = value
        else:
            max_db = value
    return mean_db, max_db


def file_size(path: str) -> int:
    """取文件大小；取不到返回 -1。"""
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def file_signature(path: str) -> Optional[tuple[int, float]]:
    """文件的 (大小, 修改时间)，用于判断"内容有没有变过"。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime)


def wait_file_ready(path: str, timeout: float = 60.0, interval: float = 0.4) -> None:
    """Block until a freshly written file has stopped growing.

    FFmpeg returns as soon as the muxer closed the file, but on Windows the
    data of a multi-gigabyte file is still being flushed to disk. Reading the
    moov (which sits at the END of an MP4) in that window can fail outright —
    ffprobe then exits with code 5 and prints nothing at all. Measured on a
    1.5 GB re-encode: the immediate probe failed, the same probe a moment
    later succeeded.
    """
    deadline = time.monotonic() + timeout
    previous = -1
    stable = 0
    while time.monotonic() < deadline:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = -1
        if size > 0 and size == previous:
            stable += 1
            if stable >= 2:
                return
        else:
            stable = 0
        previous = size
        time.sleep(interval)


def probe(path: str, ffprobe: str, count_packets: bool = False,
          retries: int = 4) -> MediaInfo:
    """Inspect one media file.

    A freshly written file can still be unreadable for a short moment (see
    ``wait_file_ready``). Instead of failing the whole merge on that race,
    the probe is retried a few times with a growing pause.

    重试只在"文件还在变大"时才有意义。旧实现每次失败都等 ``wait_file_ready``
    （最长 20 秒），于是一个真正的坏文件要探测 11.5 秒才报错；现在改为
    尺寸不再变化就立刻放弃重试，坏文件约 1 秒内出结果。
    """
    cmd = [
        ffprobe, "-v", "error", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,time_base,pix_fmt,sample_aspect_ratio,sample_rate,channels,duration,nb_frames",
        "-of", "json", path,
    ]
    result = None
    failure = "ffprobe failed"
    last_size = -1
    stable_failures = 0
    ok = False
    for attempt in range(retries + 1):
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=60, creationflags=no_window_flags(),
            )
        except subprocess.TimeoutExpired:
            result = None
            failure = "ffprobe 超时"
        except (OSError, subprocess.SubprocessError) as exc:
            result = None
            failure = f"ffprobe 无法启动：{exc}"
        if result is not None and result.returncode == 0:
            ok = True
            break
        failure = ((result.stderr if result is not None else "") or "ffprobe failed").strip()[:400]
        if attempt >= retries:
            break
        size = file_size(path)
        if size != last_size:
            # 文件还在写：等它停下来（moov 可能正写在文件末尾）
            last_size = size
            wait_file_ready(path, timeout=3.0, interval=0.25)
            stable_failures = 0
        else:
            # 尺寸自上次失败以来没变 → 文件已经写完，再探也是同样的结果
            stable_failures += 1
            if stable_failures >= 2:
                break
            time.sleep(0.3 * (attempt + 1))
    if not ok:
        raise RuntimeError(failure)
    payload = json.loads(result.stdout or "{}")
    video: dict = {}
    audio: dict = {}
    for stream in payload.get("streams", []):
        if stream.get("codec_type") == "video" and not video:
            video = stream
        elif stream.get("codec_type") == "audio" and not audio:
            audio = stream
    format_duration = float(payload.get("format", {}).get("duration") or 0)
    video_duration = float(video.get("duration") or 0)
    audio_duration = float(audio.get("duration") or 0)
    fps = _fraction(str(video.get("r_frame_rate") or "0/1"), 30.0)
    avg_fps = _fraction(str(video.get("avg_frame_rate") or "0/1"), 0.0)
    if avg_fps <= 0 or avg_fps > 1000:
        avg_fps = fps
    if video_duration <= 0 and video.get("nb_frames") and avg_fps > 0:
        video_duration = float(video["nb_frames"]) / avg_fps
    if video_duration <= 0:
        video_duration = format_duration
    info = MediaInfo(
        path=path,
        duration=video_duration,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        video_codec=str(video.get("codec_name") or ""),
        audio_codec=audio.get("codec_name"),
        fps=fps,
        pix_fmt=str(video.get("pix_fmt") or ""),
        sample_rate=int(audio["sample_rate"]) if audio.get("sample_rate") else None,
        channels=int(audio["channels"]) if audio.get("channels") else None,
        format_duration=format_duration,
        video_duration=video_duration,
        audio_duration=audio_duration,
        frame_count=int(video.get("nb_frames") or 0),
        video_time_base=str(video.get("time_base") or ""),
        avg_fps=avg_fps,
        sar=str(video.get("sample_aspect_ratio") or ""),
    )
    if count_packets:
        real = count_video_packets(path, ffprobe)
        info.real_frame_count = real
        # 容器声称的总帧数：优先用 nb_frames，没有就用 时长 x 平均帧率 推算
        # （必须用平均帧率，用最大帧率会把 VFR 片子算成"缺了一大截帧"）
        declared = info.frame_count
        if declared <= 0 and info.video_duration > 0 and avg_fps > 0:
            declared = int(round(info.video_duration * avg_fps))
        info.declared_frame_count = declared
        if real > 0 and declared > 0 and declared - real > max(2, int(declared * 0.01)):
            info.missing_frames = declared - real
            info.missing_duration = info.missing_frames / avg_fps if avg_fps > 0 else 0.0
            info.truncated = True
    return info


class HealthStatus:
    """文件体检结果。

    ok           正常
    incomplete   容器缺少索引（moov 缺失），文件未写完
    truncated    索引完整但实际数据不足，文件被截断
    unreadable   其它原因无法解析
    """

    OK = "ok"
    INCOMPLETE = "incomplete"
    TRUNCATED = "truncated"
    UNREADABLE = "unreadable"


@dataclass
class HealthReport:
    path: str
    status: str
    detail: str = ""
    real_frames: int = 0
    declared_frames: int = 0
    missing_frames: int = 0
    missing_duration: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status == HealthStatus.OK

    @property
    def label(self) -> str:
        return {
            HealthStatus.OK: "正常",
            HealthStatus.INCOMPLETE: "未写完",
            HealthStatus.TRUNCATED: "已截断",
            HealthStatus.UNREADABLE: "无法解析",
        }.get(self.status, self.status)


def tail_readable(path: str, ffprobe: str, duration: float,
                  tail_seconds: float = 12.0) -> Optional[bool]:
    """快速判断文件末尾的数据是否真的存在（截断预检）。

    精确判定要逐包统计整份文件，等于把整块盘读一遍。绝大多数文件其实是
    完整的，没必要付这个成本：只要读文件末尾一小段时间的包就能判断。

    返回：
        True  末尾区间确实有数据 → 整个文件大概率完整
        False 末尾区间读不到数据 → 很可能被截断，需要全量统计确认
        None  无法判断（文件太短、容器不支持随机访问，或容器时长与实际内容对不上）
    """
    if duration <= 0:
        return None
    if duration <= tail_seconds * 1.5:
        # 文件太短：尾部窗口会覆盖整个文件，分不出"完整"和"截断"
        return None
    start = max(0.0, duration - tail_seconds)
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-read_intervals", f"{start:.3f}%{duration + 5.0:.3f}",
        "-show_entries", "packet=pts_time", "-of", "csv=p=0", path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    values: list[float] = []
    for token in (result.stdout or "").split():
        try:
            values.append(float(token))
        except ValueError:
            continue
    if not values:
        # 末尾区间一帧都读不到：文件的数据在中途就断了
        return False
    if max(values) < start - 1.0:
        # 读到的最后一帧远早于目标位置：随机访问被夹取了（容器声明的时长
        # 大于实际内容），据此下结论不可靠，交给全量统计。
        return None
    return True


def check_file_health(path: str, ffprobe: str, deep: bool = False,
                       retries: int = 1,
                       info: Optional[MediaInfo] = None) -> HealthReport:
    """体检单个文件：判断它是完好的、未写完、还是被截断。

    两种典型坏法：
    - 未写完：MP4 的 moov 索引写在文件末尾，下载/复制中断时 moov 根本不存在，
      ffprobe 直接报 "moov atom not found"，此时文件大小通常远小于预期。
    - 已截断：moov 存在且声称了完整帧数，但实际数据只到一半，
      必须逐包统计才能发现（容器元数据在截断时依然声称"完整"）。

    ``deep=True`` 强制逐包全量统计；默认先用尾部快速预检，只有预检可疑
    或无法判断时才做全量统计，这样完好的文件不必把整块盘读一遍。
    ``info`` 可以传入已经探测好的信息，避免重复读一次元数据。
    """
    name = Path(path).name
    if info is None:
        try:
            info = probe(path, ffprobe, retries=retries)
        except Exception as exc:  # noqa: BLE001
            record_exception(exc, f"体检探测 {Path(path).name}")
            text = str(exc)
            lowered = text.lower()
            if "moov atom not found" in lowered or "moov atom" in lowered:
                return HealthReport(path, HealthStatus.INCOMPLETE, "缺少 moov 索引，文件未写完")
            if "invalid data" in lowered:
                return HealthReport(path, HealthStatus.INCOMPLETE, "数据无效，文件未写完")
            return HealthReport(path, HealthStatus.UNREADABLE, text.strip().splitlines()[-1][:120] if text.strip() else "无法解析")

    declared = info.frame_count
    if declared <= 0 and info.video_duration > 0 and info.fps > 0:
        declared = int(round(info.video_duration * info.fps))

    if not deep:
        # 用视频流自身的时长定位尾部（容器总时长常常比视频长，定位会偏）
        tail = tail_readable(path, ffprobe, info.video_duration or info.format_duration)
        if tail is True:
            # 末尾数据在 → 整个文件完整，直接采信容器声明的帧数
            info.real_frame_count = info.frame_count
            info.declared_frame_count = declared
            return HealthReport(
                path, HealthStatus.OK, "",
                info.real_frame_count, info.declared_frame_count,
            )

    # 预检可疑（或用户要求深度体检）：逐包统计，给出精确的缺失帧数
    real = count_video_packets(path, ffprobe)
    info.real_frame_count = real
    info.declared_frame_count = declared
    if real > 0 and declared > 0 and declared - real > 2:
        info.missing_frames = declared - real
        info.missing_duration = info.missing_frames / info.fps if info.fps > 0 else 0.0
        info.truncated = True
    if info.truncated and info.missing_frames > 0:
        return HealthReport(
            path, HealthStatus.TRUNCATED,
            f"缺失 {info.missing_frames} 帧（约 {info.missing_duration:.1f} 秒）",
            info.real_frame_count, info.declared_frame_count,
            info.missing_frames, info.missing_duration,
        )
    return HealthReport(
        path, HealthStatus.OK, "",
        info.real_frame_count, info.declared_frame_count,
    )


def file_is_still_writing(path: str, sample_seconds: float = 0.4) -> bool:
    """判断文件是否还在写入（下载/复制未完成）。

    做法：间隔采样两次文件大小和修改时间，只要有任何变化就认为还在写。
    """
    try:
        stat1 = Path(path).stat()
    except OSError:
        return False
    time.sleep(sample_seconds)
    try:
        stat2 = Path(path).stat()
    except OSError:
        return False
    return (stat1.st_size, stat1.st_mtime) != (stat2.st_size, stat2.st_mtime)


def wait_for_file_ready(
    path: str,
    ffprobe: str,
    timeout: float = 300.0,
    interval: float = 2.0,
    on_wait: Optional[Callable[[float], None]] = None,
    deep: bool = False,
) -> HealthReport:
    """等待文件写入完成后再体检。

    下载中的文件会先变好再变坏（moov 还没写到），所以这里轮询直到
    体检通过或超时。

    旧实现只认"文件大小还在变"这一种继续等待的理由，于是"尺寸早已稳定
    但文件本身是坏的"会一路空转到 300 秒超时，而且每轮都重复一次完整探测。
    现在把"已截断"当成终态直接返回；尺寸稳定却连续体检失败，也只再给一次
    缓冲机会就定性为坏文件。
    """
    deadline = time.time() + timeout
    report = HealthReport(path, HealthStatus.UNREADABLE, "尚未就绪")
    stable_failures = 0
    while True:
        if file_is_still_writing(path):
            stable_failures = 0
            if on_wait:
                on_wait(max(0.0, deadline - time.time()))
            if time.time() > deadline:
                return HealthReport(path, HealthStatus.INCOMPLETE, "等待超时，文件仍未写完")
            time.sleep(interval)
            continue
        report = check_file_health(path, ffprobe, deep=deep)
        if report.ok or time.time() > deadline:
            return report
        if report.status == HealthStatus.TRUNCATED:
            # 索引完整但数据不足：文件已经定型，再等也不会变好
            return report
        # 尺寸稳定却体检失败：给一次缓冲机会（moov 可能正写在文件末尾的
        # 尾巴上），仍然失败就定性为坏文件。
        stable_failures += 1
        if stable_failures >= 2:
            return report
        if on_wait:
            on_wait(max(0.0, deadline - time.time()))
        time.sleep(min(1.0, interval))


def collect_source_gaps(infos: list[MediaInfo]) -> list[tuple[str, int, float]]:
    """列出内容不完整的源文件：返回 (文件名, 缺失帧数, 缺失秒数)。

    容器元数据（moov）里的总帧数在文件被截断时依然是"完整"的，必须以
    实际逐包统计到的帧数为准，否则自检会把"源文件损坏"误判成"合并出错"。
    """
    gaps: list[tuple[str, int, float]] = []
    for info in infos:
        if info.truncated and info.missing_frames > 0:
            gaps.append((Path(info.path).name, info.missing_frames, info.missing_duration))
    return gaps


def _container_duration(info: MediaInfo) -> float:
    """容器声明的总时长（concat 用它做时间轴偏移）。"""
    return info.format_duration or info.video_duration or info.duration


def expected_output_duration(infos: list[MediaInfo], audio: bool = False) -> float:
    """按 concat demuxer 的时间轴模型估算输出时长（秒）。

    concat 清单每段 `duration` 钉在视频流真实时长（见 ``write_concat_list``），
    所以完好段的预期也按流真实时长求和，不能拿容器声明时长——MP4 容器常在
    尾部多挂几十毫秒垫片/音频包，N 段累积会把预期抬高 1 秒以上，自检把
    帧数完全守恒的成片误判成"时长不符"。

    只有被截断的源文件需要保留容器时长模型：moov 声明完整而实际数据被砍，
    流复制时缺失位置要按容器时长留空档；这类段前 N-1 段仍取容器时长，
    最后一段取实际可读时长。
    ``audio=True`` 时用音频流时长（截断段按保留比例折算）。
    """
    if not infos:
        return 0.0
    real = [info.real_audio_duration if audio else info.real_duration for info in infos]
    if len(infos) == 1:
        return real[0]
    total = 0.0
    for info in infos[:-1]:
        if info.truncated:
            total += _container_duration(info)
        elif audio:
            total += info.audio_duration or info.duration
        else:
            total += info.video_duration or info.duration
    total += real[-1]
    return total


def can_stream_copy(infos: list[MediaInfo]) -> tuple[bool, str]:
    """Decide whether bit-exact concat is safe.

    Hard blockers (cannot be fixed without re-encoding):
      different codec, pixel format or frame rate.
    Fixable without re-encoding:
      different time_base  -> remux containers to one timescale (bit-exact).
    Tolerated as-is:
      resolution differences (each H264 segment carries its own SPS/PPS).
    Audio is always re-encoded to 48 kHz, so audio differences never block.
    Returns (can_copy, note); note is informational when can_copy is True.
    """
    if not infos or any(info is None for info in infos):
        return False, "部分视频信息探测失败，无法判断能否无损流复制。"
    first = infos[0]
    notes: list[str] = []
    for index, info in enumerate(infos[1:], start=2):
        if info.video_codec != first.video_codec:
            return False, f"第 1 与第 {index} 个视频编码不同（{first.video_codec} / {info.video_codec}）"
        if info.pix_fmt != first.pix_fmt:
            return False, f"第 1 与第 {index} 个像素格式不同（{first.pix_fmt} / {info.pix_fmt}）"
        if abs(info.fps - first.fps) > 0.05:
            return False, f"第 1 与第 {index} 个帧率不同（{first.fps:.2f} / {info.fps:.2f}）"
        if info.video_time_base and first.video_time_base and info.video_time_base != first.video_time_base:
            notes.append("时间基不同（将无损统一，不重编码）")
        if (info.width, info.height) != (first.width, first.height):
            notes.append(f"分辨率不同（{first.size_label} / {info.size_label}）")
    if first.video_codec != "h264":
        return False, f"源编码为 {first.video_codec}，无法保证输出为 H264。"
    return True, "；".join(dict.fromkeys(notes))


def sar_is_square(sar: str) -> bool:
    """像素宽高比是否已经是方形。空值 / N/A / 0:1 视为未知，按方形处理。"""
    text = (sar or "").strip()
    if not text:
        return True
    if text.upper() in ("N/A", "0:1", "1:1"):
        return True
    return False


def pick_canvas_size(infos: list[MediaInfo]) -> tuple[int, int]:
    """统一画面时的目标画布尺寸。

    先按「面积加权」投票决定横屏还是竖屏，再取该方向里画面最大的那一段的
    尺寸当画布。这样：
    · 8 个竖屏 + 2 个横屏 → 输出竖屏画布，不会变成 1920×1920 的方框；
    · 主方向的分辨率原样保留（不缩不放），比例不同的素材等比缩进画布、
      四周补黑边，一个像素都不裁。
    """
    if not infos:
        return 1920, 1080

    def area(info: MediaInfo) -> int:
        return info.width * info.height

    landscape = [i for i in infos if i.width >= i.height]
    portrait = [i for i in infos if i.width < i.height]
    if sum(map(area, landscape)) >= sum(map(area, portrait)) and landscape:
        pool = landscape
    else:
        pool = portrait or list(infos)
    biggest = max(pool, key=area)
    width, height = biggest.width, biggest.height
    # H264/HEVC 的 4:2:0 要求偶数尺寸，奇数分辨率统一收到偶数
    return max(2, width - width % 2), max(2, height - height % 2)


# 剪映那套画面比例。键同时是配置里存的值：auto = 适应（原始），
# 其余按比例定画布；"5.8寸" 按 iPhone 那档固定像素走。
CANVAS_RATIOS: dict[str, tuple[float, float]] = {
    "16:9": (16.0, 9.0),
    "4:3": (4.0, 3.0),
    "2.35:1": (2.35, 1.0),
    "2:1": (2.0, 1.0),
    "1.85:1": (1.85, 1.0),
    "9:16": (9.0, 16.0),
    "3:4": (3.0, 4.0),
    "1:1": (1.0, 1.0),
}
CANVAS_FIXED_PIXELS: dict[str, tuple[int, int]] = {
    "5.8寸": (1080, 2340),
}


def parse_canvas_ratio(spec: str) -> Optional[tuple[str, object]]:
    """把配置里的画面比例说法解析成 (种类, 值)；认不出来返回 None。

    种类：``auto`` / ``ratio``（值是宽高比 float）/ ``size``（值是 (宽, 高)）。
    ``custom:1920x1080`` 和 ``custom:21:9`` 两种写法都收。
    """
    text = (spec or "").strip()
    if not text or text == "auto":
        return ("auto", None)
    if text in CANVAS_FIXED_PIXELS:
        return ("size", CANVAS_FIXED_PIXELS[text])
    if text in CANVAS_RATIOS:
        w, h = CANVAS_RATIOS[text]
        return ("ratio", w / h)
    if text.startswith("custom:"):
        body = text[len("custom:"):].strip().replace("：", ":").replace("×", "x")
        lower = body.lower()
        if "x" in lower:
            left, _, right = lower.partition("x")
            try:
                width, height = int(left.strip()), int(right.strip())
            except ValueError:
                return None
            if width > 0 and height > 0:
                return ("size", (width, height))
            return None
        if ":" in body:
            left, _, right = body.partition(":")
            try:
                lw, lh = float(left), float(right)
            except ValueError:
                return None
            if lw > 0 and lh > 0:
                return ("ratio", lw / lh)
        return None
    return None


def canvas_size_for_ratio(infos: list[MediaInfo], spec: str) -> tuple[int, int]:
    """按剪映那套「画面比例」算画布尺寸。

    定下比例后，尺寸跟着素材走：取所有素材里最大的那条短边当基准，
    另一边按比例算出来。所以 2524x1080 + 1920x1080 选 16:9 会得到
    1920x1080（而不是被最宽的那段带成 2524x1080）。
    """
    valid = [i for i in infos if i.width > 0 and i.height > 0]
    parsed = parse_canvas_ratio(spec)
    if parsed is None or parsed[0] == "auto":
        return pick_canvas_size(valid)
    kind, value = parsed
    if kind == "size":
        width, height = int(value[0]), int(value[1])
        return max(2, width - width % 2), max(2, height - height % 2)
    ratio = float(value)
    short = max((min(i.width, i.height) for i in valid), default=1080)
    short = max(240, short)
    if ratio >= 1.0:
        height, width = short, short * ratio
    else:
        width, height = short, short / ratio
    width, height = int(round(width)), int(round(height))
    # 4:2:0 要求偶数；顺手限一下上限，别被 10:1 这种比例撑爆
    width = max(2, min(width, 7680))
    height = max(2, min(height, 7680))
    return width - width % 2, height - height % 2


def select_base_spec(
    infos: list[MediaInfo],
    unify_canvas: bool = False,
    canvas_ratio: str = "auto",
) -> dict:
    """Pick the reference spec shared by the majority of segments.

    The target codec is the majority SOURCE codec, not hardcoded H264. This
    keeps an all-HEVC batch bit-exact: instead of force-encoding every segment
    to H264 (slow AND lossy), we keep HEVC and stream-copy it. Only segments
    whose codec/fps/pixel-format/resolution differ get converted. Time base
    differences go through normalize_timescales losslessly.

    Resolution IS part of the spec when every source shares one aspect ratio:
    an MP4 has a single global display size, so mixing 1080p and 720p frames
    in one stream makes hardware decoders render corrupted, jittering pictures
    even though each segment carries its own parameter sets. We pick the
    LARGEST resolution so the sharpest segments stay bit-exact and only the
    smaller ones are upscaled.

    ``unify_canvas=True`` additionally handles portrait/landscape mixes and
    odd pixel aspect ratios: one canvas is chosen (see :func:`pick_canvas_size`)
    and the non-matching segments are letterboxed into it. When every source
    already matches, nothing is set and the batch stays a pure stream copy.
    """
    if not infos:
        base = {
            "codec": "h264", "fps": 30.0, "pix_fmt": "yuv420p",
            "time_base": "1/90000", "force_all": False,
        }
    else:
        SUPPORTED_TARGETS = ("h264", "hevc")
        codec_votes = Counter(i.video_codec for i in infos if i.video_codec)
        majority_codec = codec_votes.most_common(1)[0][0] if codec_votes else "h264"
        # Only h264/hevc can be re-encoded losslessly enough for concat; exotic
        # majorities (av1/vp9...) fall back to h264 so a real encoder exists.
        target_codec = majority_codec if majority_codec in SUPPORTED_TARGETS else "h264"
        candidates = [i for i in infos if i.video_codec == majority_codec and i.width > 0]
        if not candidates:
            ref = infos[0]
            base = {
                "codec": target_codec,
                "fps": ref.fps if 1 < ref.fps <= 120 else 30.0,
                "pix_fmt": ref.pix_fmt or "yuv420p",
                "time_base": ref.video_time_base or "1/90000",
                "force_all": False,
            }
        else:
            # Group by rounded fps so 29.97 and 30.0 stay in the same bucket;
            # needs_reencode still uses the 0.05 absolute tolerance to decide.
            groups: dict[tuple, list[MediaInfo]] = {}
            for info in candidates:
                key = (round(info.fps), info.pix_fmt or "yuv420p", info.video_time_base or "")
                groups.setdefault(key, []).append(info)
            key = max(groups, key=lambda item: len(groups[item]))
            members = groups[key]
            fps_votes = Counter(round(info.fps, 3) for info in members)
            base = {
                "codec": target_codec,
                "fps": float(fps_votes.most_common(1)[0][0]),
                "pix_fmt": key[1],
                "time_base": key[2] or "1/90000",
                "force_all": False,
            }

    # Unify resolution only when all sources share one aspect ratio; mixed
    # portrait/landscape batches stay direct-concat unless the user turns on
    # 「统一画面尺寸」 — then every odd segment is letterboxed into one canvas.
    valid = [i for i in infos if i.width > 0 and i.height > 0]
    aspects = {round(i.width / i.height, 4) for i in valid}
    sizes = {(i.width, i.height) for i in valid}
    odd_sar = [i for i in valid if not sar_is_square(i.sar)]
    ratio_spec = parse_canvas_ratio(canvas_ratio)
    forced_ratio = ratio_spec is not None and ratio_spec[0] != "auto"
    if forced_ratio and valid:
        # 用户明确指定了画面比例（剪映那套 16:9 / 9:16 / 2.35:1 …）：不管素材
        # 原来多杂，一律按这个比例定画布，等比缩进 + 补黑边。这样成片尺寸
        # 完全可控，不会被"最宽的那一段"带跑（2524x1080 + 1920x1080 选 16:9
        # 得到的就是 1920x1080）。
        width, height = canvas_size_for_ratio(valid, canvas_ratio)
        base["width"] = width
        base["height"] = height
        base["canvas"] = True
        base["canvas_ratio"] = canvas_ratio
    elif unify_canvas and valid and (len(sizes) > 1 or odd_sar):
        width, height = pick_canvas_size(valid)
        base["width"] = width
        base["height"] = height
        # canvas=True 告诉下游：不合规的段按「等比缩放 + 补黑边」处理，
        # 而不是拉伸填满（拉伸会让人脸变胖、横竖素材互相变形）。
        base["canvas"] = True
    elif len(aspects) == 1 and len(sizes) > 1:
        biggest = max(valid, key=lambda i: i.width * i.height)
        base["width"] = biggest.width
        base["height"] = biggest.height
    return base


def select_encode_spec(
    infos: list[MediaInfo], codec: str = "h264", canvas_ratio: str = "auto",
) -> dict:
    """Build the target spec for a forced re-encode mode (H264 / H265 / AV1).

    The chosen codec is forced instead of following the majority. Every source
    is letterboxed into one common canvas because a single output track can
    only carry one picture size; portrait and landscape material is never
    rotated. The canvas follows the dominant orientation (area-weighted vote)
    instead of "max width × max height", which would otherwise turn a mixed
    batch into 1920×1920. ``canvas_ratio`` pins a 剪映-style aspect ratio.
    """
    valid = [info for info in infos if info.width > 0 and info.height > 0]
    width, height = canvas_size_for_ratio(valid, canvas_ratio)
    return {
        "codec": codec,
        "fps": 30.0,
        "pix_fmt": "yuv420p",
        # 时间基用 1/90000：1/30 这种粗刻度装不下 60fps，会把时长翻倍
        "time_base": "1/90000",
        "force_all": True,
        "width": width,
        "height": height,
    }


def select_h264_spec(infos: list[MediaInfo], canvas_ratio: str = "auto") -> dict:
    """Backward-compatible wrapper: force H264 re-encode."""
    return select_encode_spec(infos, "h264", canvas_ratio)


def needs_reencode(info: MediaInfo, base: dict) -> tuple[bool, str]:
    """Return (needs_reencode, reason) for a single segment."""
    target = base.get("codec", "h264")
    if base.get("force_all") or info.video_codec != target:
        return True, f"编码为 {info.video_codec}，需统一为 {target}"
    if abs(info.fps - base["fps"]) > 0.05:
        return True, f"帧率 {info.fps:.2f} 与基准 {base['fps']:.2f} 不同"
    if info.pix_fmt != base["pix_fmt"]:
        return True, f"像素格式 {info.pix_fmt} 与基准 {base['pix_fmt']} 不同"
    target_width = base.get("width")
    target_height = base.get("height")
    if target_width and target_height and (info.width, info.height) != (target_width, target_height):
        return True, (
            f"分辨率 {info.width}x{info.height} 需统一为 {target_width}x{target_height}"
        )
    # 统一画面时非方形像素也要改：重编码会写 setsar=1，不一起处理的话
    # 这段的显示比例会和别的段不一致（看起来突然变宽/变窄）。
    if base.get("canvas") and not sar_is_square(info.sar):
        return True, f"像素宽高比 {info.sar} 需统一为 1:1"
    return False, ""


def hevc_mixed_paramset_risk(
    infos: list[MediaInfo],
    base: dict,
    reencoded: list[int],
) -> tuple[bool, str]:
    """判断零损失批次是否存在跨编码器参数集不兼容风险。

    HEVC（H.265）段的 SPS/PPS/VPS 参数集对编码器来源很敏感：外部下载的
    HEVC 段与本工具 libx265 重编码段的位流语法/参考帧结构可能不一致。MP4
    容器只保留一份全局 extradata，concat 流复制拼接后，解码器进入第二段会
    沿用错误参数集，找不到参考帧（``Could not find ref with POC``）、RPS
    构造失败，表现为接缝附近花屏/画面定格，音频独立流不受影响。

    规则：目标编码为 HEVC、既有仓内重编码段、又有原样保留的外部源段时，
    判为风险批，应放弃选择性流复制，整片统一重编码到同一套参数集。

    - 全部段都合规（``reencoded`` 为空）：纯外部源段彼此接近，可直接流复制。
    - 全部段都已重编码（``reencoded`` 覆盖全部）：参数集同源，无风险。
    - H264/AV1 目标：编码器参数集兼容性好，不做此退避。

    返回 ``(risk, reason)``；无风险时 ``reason`` 为空。
    """
    target = str(base.get("codec") or "h264").lower()
    if target != "hevc":
        return False, ""
    total = len(infos)
    if total == 0 or not reencoded or len(reencoded) >= total:
        return False, ""
    return True, (
        "HEVC 混合批：外部原始段与仓内重编码段的参数集不一致，"
        "流复制拼接会在接缝处参考帧错乱（花屏/定格），需整片统一重编码。"
    )


def build_single_reencode_cmd(
    input_path: str,
    output_path: str,
    ffmpeg: str,
    base: dict,
    crf: int = 16,
    preset: str = "medium",
    use_nvenc: bool = False,
    src_fps: float = 0.0,
    scale_mode: str = "plain",
    trim_start: float = 0.0,
    trim_duration: float = 0.0,
    has_audio: bool = True,
    closed_interval: bool = False,
) -> list[str]:
    """Convert one odd segment to the majority spec; keep its own resolution.

    HEVC targets are ALWAYS encoded with libx265 and in-band parameter sets
    (``repeat-headers=1:aud=1``), even when NVENC is available. Reason: the
    concat demuxer stream-copies segments into one MP4, but source HEVC and
    NVENC-produced HEVC carry incompatible VPS/SPS/PPS layouts (measured
    2459-byte vs 127-byte extradata on a 640x360 clip). At segment boundaries
    the decoder then loses the reference picture set -- ``Could not find ref
    with POC`` / ``Invalid number of merging MVP candidates`` -- which renders
    as green, jittering corruption. libx265 with repeat-headers emits a full
    parameter set on every IDR so each segment can be decoded independently;
    controlled tests measured 0 decode errors vs 176-302 without it.
    H264 targets keep the fast NVENC path: H264 IDRs carry SPS/PPS in-band
    natively, so mixed-encoder H264 concat stays clean.

    TIMESTAMP HANDLING (critical). There must be NO frame-rate conversion
    anywhere in this command — neither an ``fps`` filter, nor FFmpeg's
    ``-r`` INPUT option, nor the default CFR output mode. Every one of them
    resamples the video against a *constant* frame grid and throws away
    frames whose timestamps do not land on that grid.

    Why that bites real files: a normal H264 clip with B-frames is delivered
    to the decoder in DECODE order, so its presentation timestamps run
    BACKWARDS while they are being handed over (measured on a 64-minute
    clip: 17375 backwards steps of up to 2 frames — perfectly normal). The
    fps filter sees that non-monotonic sequence and drops the frames it
    cannot place, so a whole 46-minute tail of the movie disappears. The
    output then reports 31012 frames / 1033 s instead of 115344 / 3844 s —
    exactly the "expected 133477 frames, got 49132" symptom the user hit.

    The fix is to keep every frame and let the ORIGINAL timing through:
    no ``setpts`` at all (see below) and ``-fps_mode passthrough`` so the
    muxer never re-times the stream. Verified on the same clip: 115344
    frames / 3844.800 s with every frame intact.

    ``scale_mode='canvas'`` letterboxes the segment into one common picture
    size (needed when portrait and landscape sources are merged into a single
    output track); ``'plain'`` stretches to the exact target size, which is
    safe because it is only used when all sources share one aspect ratio.

    WHY THERE IS NO ``setpts=PTS-STARTPTS`` (a real 1970-second data loss).
    A file that was itself produced by concatenating clips occasionally
    changes frame SIZE mid-stream (measured: one 58-minute file was
    1056x1888 for its first 45514 frames, then 704x1248, then 720x1280).
    When FFmpeg's CLI sees those new frame properties it RE-BUILDS the whole
    filtergraph, so every stateful filter expression restarts: ``STARTPTS``
    is re-evaluated at the seam and ``N`` restarts from zero as well. Every
    timestamp after the seam then collapses to ~the same value, and the MP4
    muxer, which cannot go backwards, bumps each packet by a single
    1/90000 tick — 3487 s of video reported as 1517.79 s with all 104508
    frames present. Downstream that made the concat step place the remaining
    segments at the wrong offset, so the finished movie lost 1970 seconds.
    Control runs: with ``setpts=PTS-STARTPTS`` the tail crams at 1517.1 s;
    with ``setpts=N/FRAME_RATE/TB`` it crams identically; with NO setpts the
    same encode ends correctly at 1526.7 s. Passthrough timestamps are
    absolute and start-of-file relative already, and both the concat demuxer
    and the muxer's ``-avoid_negative_ts make_zero`` normalize the small
    (sub-frame) start offset that a source may carry.
    """
    fps = base["fps"]
    pix_fmt = base["pix_fmt"]
    time_base = base["time_base"]
    parts = time_base.split("/")
    timescale = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else 30
    timescale = max(1, timescale)
    # 时间基必须装得下一帧：每帧至少要能分到 1 个刻度。
    # 时间基 1/30 只够 30fps 用，遇到 60fps 素材时，每帧最小也只能前进
    # 1 个刻度（33ms），于是 686 秒的片子被铺成 1372 秒（实测：60fps 的
    # 19.mp4 重编码后正好翻倍，被长度校验当场拦下）。这种情况改按 90000
    # 输出；30fps 内容配 1/30、1/15360 这类够用的时间基则原样沿用，避免
    # 无谓地让各段时间基不一致（拼接前还要额外重新封装）。
    rate = src_fps if src_fps and src_fps > 0 else fps
    if timescale + 0.01 < rate:
        timescale = max(timescale, 90000)
    # The segment keeps its OWN frame rate. The GOP length follows the source
    # rate, but no conversion of the frame timing itself takes place.
    gop = max(1, round(rate))
    filters: list[str] = []
    target_width = base.get("width")
    target_height = base.get("height")
    if target_width and target_height:
        if scale_mode == "canvas":
            # One output track can only have one picture size, so segments of
            # different shapes are letterboxed into a common canvas instead of
            # being stretched.
            filters.append(
                f"scale={target_width}:{target_height}:force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:color=black"
            )
        else:
            # Same aspect ratio guaranteed by select_base_spec: plain scale keeps
            # the picture undistorted, and a smaller clip is upscaled only so the
            # single MP4 has one global display size that hardware decoders accept.
            filters.append(f"scale={target_width}:{target_height}:flags=lanczos")
    filters.extend([
        f"format={pix_fmt}", "setsar=1",
    ])
    video_filter = ",".join(filters)
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-nostdin"]
    # 裁剪区间（精确重编码用）：-ss 放在 -i 前面是快速定位，转码时 FFmpeg 会
    # 先跳到目标之前的关键帧再逐帧丢弃到起点，所以切点精确到帧；-t 限定时长。
    if trim_start > 0:
        cmd.extend(["-ss", f"{trim_start:.3f}"])
    cmd.extend(["-i", input_path, "-vf", video_filter])
    # 闭区间 [start,end]：终点那一帧也要保留，输出时长在半开区间基础上外扩一帧；
    # 半开区间下落在终点时刻的那一帧会被 -t 丢掉。
    eff_duration = trim_duration
    if closed_interval and trim_duration > 0 and src_fps and src_fps > 0:
        eff_duration = trim_duration + 1.0 / src_fps
    if eff_duration > 0:
        cmd.extend(["-t", f"{eff_duration:.3f}"])
    if eff_duration > 0 and has_audio:
        # 裁剪段的音频必须和视频严格一样长。AAC 是按 1024 采样一包切的，
        # 用 -c:a copy 配 -t 时，音频最后一包常常比视频多出 ~23 毫秒，容器
        # 时长于是取音频那条更长的流 —— 拼接时下一段整体后移 23ms，接缝前
        # 那一帧被拉长成 61ms，播放器上就是"有一帧重复/卡一下"。把音频按
        # 同一时长 atrim 掉，两条流就同起同落，接缝才严丝合缝。
        # 这里刻意不接 asetpts=PTS-STARTPTS：素材中途换参数时 FFmpeg 会重建
        # 滤镜链，带状态的 asetpts 会跟着重启，音频时间戳同样会被压扁。
        # atrim 只是丢弃超长的尾巴，时间戳本来就是从 0 起算的。
        cmd.extend(["-af", f"atrim=start=0:duration={eff_duration:.6f}"])
    target_codec = base.get("codec", "h264")
    # HEVC MUST use libx265 with in-band parameter sets. hevc_nvenc output is
    # not safe to concat-copy with source HEVC segments (incompatible SPS/PPS
    # and reference picture sets -> green/jitter at boundaries). The CPU cost
    # applies only to minority segments; source HEVC segments stay bit-exact.
    if target_codec == "hevc":
        # Use ultrafast regardless of the GUI preset: on 1080p CRF16 it is
        # ~2.9x faster than medium (measured 2.95s vs 8.61s per 8s clip) and
        # on par with hevc_nvenc, while repeat-headers keeps concat-safe.
        # CRF still governs quality, so the speed gain costs almost nothing
        # visually. H264 minority segments keep the user-selected preset.
        cmd.extend([
            "-c:v", "libx265", "-preset", "ultrafast", "-crf", str(crf),
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-x265-params", "repeat-headers=1:aud=1:keyint=" + str(gop)
            + ":min-keyint=" + str(gop) + ":scenecut=0",
        ])
        # MP4 系容器里 HEVC 打 hvc1 兼容标记（Apple/部分播放器认 hvc1 不认 hev1）；
        # MKV/WebM 不读该 tag，忽略无害。
        if Path(output_path).suffix.lower() in {".mp4", ".m4v", ".mov"}:
            cmd.extend(["-tag:v", "hvc1"])
    elif target_codec == "av1":
        # SVT-AV1 是本机可用的 CPU AV1 编码器（libaom 慢、rav1e 不稳）。
        # preset 8 折中速度/质量；CRF 控制质量，关键帧间隔跟随 GOP。
        cmd.extend([
            "-c:v", "libsvtav1", "-preset", "8", "-crf", str(crf),
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-svtav1-params", f"keyint={gop}:min-keyint={gop}:scenecut=0",
        ])
    elif use_nvenc:
        quality = max(16, min(28, crf + 4))
        cmd.extend([
            "-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq",
            "-cq", str(quality), "-b:v", "0",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        ])
    else:
        cmd.extend([
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
        ])
    # Keep the source audio parameters untouched. Re-encoding the video must
    # not silently resample audio to 48 kHz: that would manufacture an audio
    # mismatch between segments and drop an otherwise consistent batch out of
    # the all-stream-copy fast path. Final audio unification, if truly needed,
    # is handled once by build_lossless_cmd.
    cmd.extend([
        # Keep the timing exactly as the decoder produced it. The default CFR
        # output mode re-samples the video against a constant grid and drops
        # every frame that does not fit — on a B-frame clip that silently
        # removes most of the movie (measured 115344 -> 31012 frames).
        "-fps_mode", "passthrough",
        "-video_track_timescale", str(timescale),
    ])
    if eff_duration > 0 and has_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        # 不裁剪的段音频原样搬，避免多一代损失。
        cmd.extend(["-c:a", "copy"])
    cmd.append(output_path)
    return cmd


def trim_range(info: MediaInfo, pair) -> Optional[tuple[float, float]]:
    """把一串 (开始秒, 结束秒) 收敛成这段素材真正有效的裁剪区间。

    结束秒为 0 / 大于实际时长时按"到结尾"处理；起点为 0 且终点覆盖全片、
    或者区间短到没有意义（< 0.05 秒）时返回 None —— 表示这段不需要裁剪。
    """
    if not pair:
        return None
    try:
        start = float(pair[0] or 0.0)
        end = float(pair[1] or 0.0)
    except (TypeError, ValueError, IndexError):
        return None
    total = info.video_duration or info.duration or 0.0
    if total <= 0:
        if start <= 0.01 and end <= 0:
            return None
        total = end if end > 0 else start + 0.1
    start = max(0.0, start)
    if start >= total - 0.05:
        return None
    if end <= 0 or end > total:
        end = total
    if end - start < 0.05:
        return None
    if start <= 0.01 and end >= total - 0.05:
        return None
    return (start, end)


def build_copy_trim_cmd(
    src: str, dst: str, start: float, end: float, ffmpeg: str,
    to_end: bool = False,
    has_audio: bool = True,
    fps: float = 0.0,
    closed_interval: bool = False,
) -> list[str]:
    """截取 [start, end]：只搬家不去动码流（-c copy）。

    ``-ss`` 放在 ``-i`` 前面按文件索引快速定位，切点落在起点之前最近的
    关键帧上，因此切口可能有"不到一个关键帧间隔"的偏移；换来的是几乎零
    耗时、画质零损失。需要帧级精确时用重编码方式（见 build_single_reencode_cmd）。

    ``to_end=True`` 表示这一段要一直取到文件结尾。此时**不能**再带 ``-t``：
    实际起点已经前移到关键帧 kf（kf ≤ start），再按"end-start"限长就会把
    结尾一起截短、把多出来的头部帧留在接缝处 —— 用户看到的就是"几帧重复、
    后面还少了一截"。

    ``closed_interval=True`` 时终点帧保留：输出时长在半开区间基础上外扩一帧
    （无损模式仍受关键帧对齐约束，只是尽量把终点那帧带出来）。
    """
    eff_end = end
    if closed_interval and fps and fps > 0 and not to_end:
        eff_end = end + 1.0 / fps
    duration = max(0.05, eff_end - start)
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, start):.3f}",
        "-i", src,
    ]
    if not to_end:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
            "-avoid_negative_ts", "make_zero"]
    if not to_end and has_audio:
        # 同上一条注释的道理：-c:a copy 会把音频最后一包（1024 采样 ≈ 23ms）
        # 带过视频终点，容器时长偏长 → 下一段后移 → 接缝那帧被拉长。这里把
        # 音频按同一时长 atrim 后重编码（视频仍严格 -c copy，画质零损失），
        # 两条流等长，拼接时就不会再有这 20 多毫秒的空洞。
        cmd += ["-af", f"atrim=start=0:duration={duration:.6f},asetpts=PTS-STARTPTS",
                "-c:a", "aac", "-b:a", "192k"]
    else:
        # 切到片尾的段没有硬终点，音频跟着文件自然结束，原样搬即可。
        cmd += ["-c:a", "copy"]
    cmd += [dst]
    return cmd


def trim_segments(
    paths: list[str],
    infos: list[MediaInfo],
    trims: list,
    ffmpeg: str,
    ffprobe: str,
    on_log: Optional[Callable[[str], None]] = None,
    cancel_event=None,
    pause_event=None,
    on_pause_state=None,
    closed_interval: bool = False,
) -> tuple[list[str], list[MediaInfo], Optional[str], int, str]:
    """按每个素材的 (开始, 结束) 秒数逐个无损切割，返回新的路径/信息。

    只对真正设置了区间的素材动手，其余原样保留（不复制、不重编码）。
    切割结果写到临时目录，重新 probe 一遍，后面的逐段判定/拼接照旧走
    原来的链路 —— 对下游来说它们就是普通素材文件。
    """
    pairs = [trim_range(info, trims[i] if i < len(trims) else None)
             for i, info in enumerate(infos)]
    if not any(pairs):
        return paths, infos, None, 0, ""
    workdir = tempfile.mkdtemp(prefix=temp_tag() + "trim_")
    out_paths = list(paths)
    out_infos = list(infos)
    count = 0
    keep_suffixes = {".mp4", ".m4v", ".mov", ".mkv", ".ts", ".flv", ".webm", ".avi"}
    try:
        for index, rng in enumerate(pairs):
            if rng is None:
                continue
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled("已取消合并")
            start, end = rng
            suffix = Path(paths[index]).suffix.lower()
            if suffix not in keep_suffixes:
                suffix = ".mp4"
            out = Path(workdir) / f"{index:03d}_cut{suffix}"
            if on_log:
                on_log(
                    f"  第 {index + 1} 段 {Path(paths[index]).name}："
                    f"截取 {start:.2f} - {end:.2f} 秒（{end - start:.2f} 秒）..."
                )
            cmd = build_copy_trim_cmd(
                paths[index], str(out), start, end, ffmpeg,
                to_end=end >= (infos[index].video_duration or infos[index].duration or 0.0) - 0.05,
                has_audio=bool(infos[index].audio_codec),
                fps=infos[index].time_fps, closed_interval=closed_interval,
            )
            returncode, stderr = run_ffmpeg_step(
                cmd, cancel_event, pause_event, on_pause_state,
            )
            if returncode == -1:
                raise MergeCancelled("已取消合并")
            if returncode != 0:
                raise RuntimeError(
                    f"裁剪失败：{Path(paths[index]).name}\n{(stderr or '')[-800:]}"
                )
            wait_file_ready(str(out))
            # 逐包统计真实帧数：流复制出来的片段容器不一定写 nb_frames，
            # 而拼接自检要求帧数精确，所以这里多花几十毫秒数一遍。
            new_info = probe(str(out), ffprobe, count_packets=True)
            if new_info.video_duration <= 0.02:
                raise RuntimeError(
                    f"裁剪结果没有画面：{Path(paths[index]).name}"
                    "（起点可能在最后一帧之后，请调整裁剪区间）"
                )
            out_paths[index] = str(out)
            out_infos[index] = new_info
            count += 1
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    if not count:
        shutil.rmtree(workdir, ignore_errors=True)
        return paths, infos, None, 0, ""
    note = (
        f"已按裁剪区间无损切割 {count} 段（-c copy，画质零损失）；"
        "无损切割的切点对齐最近的 keyframe，通常有几十到几百毫秒偏差，"
        "需要帧级精确请在设置里改用「精确到帧（重编码）」。"
    )
    return out_paths, out_infos, workdir, count, note


def prepare_selective(
    paths: list[str],
    infos: list[MediaInfo],
    ffmpeg: str,
    ffprobe: str,
    base: dict,
    crf: int = 16,
    preset: str = "medium",
    use_nvenc: bool = False,
    on_log: Optional[Callable[[str], None]] = None,
    force_all: bool = False,
    scale_mode: str = "plain",
    cancel_event=None,
    pause_event=None,
    on_pause_state=None,
    trims: Optional[list] = None,
    closed_interval: bool = False,
) -> tuple[list[str], list[MediaInfo], Optional[str], list[int], str]:
    """Re-encode ONLY non-compliant segments to the majority spec.

    Compliant segments (including large finished videos) keep their compressed
    frames byte-for-byte. The converted segments are written to a temp dir and
    re-probed so the following concat sees one consistent set of parameters.
    Returns (paths, infos, workdir, reencoded_indices, note).

    ``force_all=True`` re-encodes EVERY segment (used by the H264 mode, where
    the whole file has to become H264 anyway). ``scale_mode='canvas'``
    letterboxes each segment into one common picture size.

    ``cancel_event`` aborts the batch between segments AND kills the running
    ffmpeg, so a cancel does not have to wait for the current segment to
    finish. Raises :class:`MergeCancelled` when the user cancels.

    ``trims`` (可选) 与 paths 一一对应，元素是 (开始秒, 结束秒)。传进来就意味着
    走"精确裁剪"：设置了区间的片段即使规格已经合规也会被重编码一次，以便把
    切点做到帧级精确（流复制做不到这一件事）。
    """
    reasons = [needs_reencode(info, base) for info in infos]
    indices = [i for i, (need, _) in enumerate(reasons) if need]
    if force_all:
        indices = list(range(len(paths)))
        reasons = [(True, "H264 模式需要统一重编码") for _ in paths]
    trim_ranges: list[Optional[tuple[float, float]]] = [None] * len(paths)
    if trims:
        for i in range(min(len(trims), len(paths))):
            trim_ranges[i] = trim_range(infos[i], trims[i])
        for i, rng in enumerate(trim_ranges):
            if rng and i not in indices:
                indices.append(i)
                reasons[i] = (True, "需要按裁剪区间精确截取")
        indices.sort()
    if not indices:
        return paths, infos, None, [], ""
    workdir = tempfile.mkdtemp(prefix=temp_tag() + "sel_")
    prepared = list(paths)
    prepared_infos = list(infos)
    try:
        for index in indices:
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled("已取消合并")
            reason = reasons[index][1]
            rng = trim_ranges[index] if trim_ranges else None
            if on_log:
                if rng:
                    on_log(
                        f"  第 {index + 1} 段 {Path(paths[index]).name}："
                        f"按裁剪区间截取 {rng[0]:.2f} - {rng[1]:.2f} 秒（帧级精确），"
                        "正在重编码..."
                    )
                else:
                    on_log(f"  第 {index + 1} 段 {Path(paths[index]).name}：{reason}，正在单独重编码...")
            out = Path(workdir) / f"{index:03d}_fix.mp4"
            cmd = build_single_reencode_cmd(
                paths[index], str(out), ffmpeg, base,
                crf=crf, preset=preset, use_nvenc=use_nvenc,
                src_fps=infos[index].fps, scale_mode=scale_mode,
                trim_start=rng[0] if rng else 0.0,
                trim_duration=(rng[1] - rng[0]) if rng else 0.0,
                has_audio=bool(infos[index].audio_codec),
                closed_interval=closed_interval,
            )
            returncode, stderr = run_ffmpeg_step(
                cmd, cancel_event, pause_event, on_pause_state,
            )
            if returncode == -1:
                raise MergeCancelled("已取消合并")
            if returncode != 0 and use_nvenc:
                # 有些素材 NVENC 直接不收（灰度/10bit 等像素格式），硬件编码器
                # 一拒收整单就废了。退回 CPU libx264 重来一次：编码参数不变，
                # 切点精度也不受影响，只是慢一点。
                if on_log:
                    on_log("  硬件编码器不接受这段素材，改用 CPU（libx264）重试这一段...")
                cmd = build_single_reencode_cmd(
                    paths[index], str(out), ffmpeg, base,
                    crf=crf, preset=preset, use_nvenc=False,
                    src_fps=infos[index].fps, scale_mode=scale_mode,
                    trim_start=rng[0] if rng else 0.0,
                    trim_duration=(rng[1] - rng[0]) if rng else 0.0,
                    closed_interval=closed_interval,
                )
                returncode, stderr = run_ffmpeg_step(
                    cmd, cancel_event, pause_event, on_pause_state,
                )
                if returncode == -1:
                    raise MergeCancelled("已取消合并")
            if returncode != 0:
                raise RuntimeError(
                    f"单独重编码失败：{Path(paths[index]).name}\n{(stderr or '')[-800:]}"
                )
            prepared[index] = str(out)
            # The freshly written segment may still be flushing to disk.
            wait_file_ready(str(out))
            fixed_info = probe(str(out), ffprobe)
            # 校验这一段重编码后的长度。素材内部若在中途换了分辨率，FFmpeg 会
            # 重建滤镜链；这种情况下时间戳会被压扁，帧数还在但时间轴塌了
            # （实测 3487 秒的片子只剩 1517 秒，成片直接少 1970 秒）。重编码
            # 命令已经去掉了所有会重置的 setpts，这里再兜一道：长度对不上就
            # 当场报错，绝不让坏片段流进最终文件。
            expected_len = ((rng[1] - rng[0]) if rng
                            else (infos[index].video_duration or infos[index].duration))
            tolerance = max(0.5, expected_len * 0.005)
            if expected_len > 0 and abs(fixed_info.video_duration - expected_len) > tolerance:
                raise RuntimeError(
                    f"这段素材重编码后长度不对：{Path(paths[index]).name}\n"
                    f"预期 {expected_len:.2f} 秒，实际 {fixed_info.video_duration:.2f} 秒。\n"
                    "常见原因是这个文件本身是「多段视频拼起来的」，而且内部每段"
                    "的尺寸/参数不一样。建议先用别的工具把它重新导出一遍"
                    "（或拆成单个视频）再加入合并。"
                )
            prepared_infos[index] = fixed_info
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    if force_all:
        codec_label = {
            "hevc": "HEVC", "h264": "H264", "av1": "AV1",
        }.get(str(base.get("codec") or "").lower(), str(base.get("codec") or "").upper())
        note = (
            f"{codec_label} 模式：{len(indices)} 个片段全部重编码为 {codec_label} 基准规格，"
            "并完整保留每一帧的原始时间轴（不做帧率转换，不会丢帧）。"
        )
    else:
        note = (
            f"逐段判定完成：{len(indices)} 个片段已单独重编码为基准规格，"
            f"其余 {len(paths) - len(indices)} 个片段保持原始码流（画质零损失）。"
        )
    trimmed = sum(1 for rng in trim_ranges if rng)
    if trimmed:
        note += (
            f" 其中 {trimmed} 个片段按裁剪区间重新编码（帧级精确切点）；"
            f"被裁掉的素材原文件不受影响。"
        )
    return prepared, prepared_infos, workdir, indices, note


def normalize_timescales(
    paths: list[str],
    infos: list[MediaInfo],
    ffmpeg: str,
    ffprobe: str,
    timescale: int = 90000,
    cancel_event=None,
    pause_event=None,
    on_pause_state=None,
) -> tuple[list[str], list[MediaInfo], Optional[str], int]:
    """Unify video time bases by remuxing ONLY when they actually differ.

    If every source shares one time base, no remux is needed at all — the
    concat demuxer handles identical time bases natively and the whole file
    can be stream-copied straight through. Remuxing here would copy multi-GB
    files to temp storage for no reason and was the cause of slow merges.

    When time bases genuinely differ, pick the largest existing denominator
    (the finest base) so the target is a multiple of every source base and
    timestamp conversion stays exact. Changing an MP4 container timescale
    rewrites timestamps but never touches compressed frames (bit-exact).
    Returns (paths, infos, workdir, changed_count).

    Raises :class:`MergeCancelled` when the user cancels; the temp dir is
    removed on the way out so no half-remuxed files are left behind.
    """
    bases = [info.video_time_base for info in infos
             if info.video_time_base and "/" in info.video_time_base]
    if not bases:
        return paths, infos, None, 0
    distinct = set(bases)
    if len(distinct) == 1:
        # All sources already share one time base: nothing to normalize.
        return paths, infos, None, 0

    # Unify to the MAJORITY time base, never the LCM. Using the LCM forces
    # every file to be remuxed (measured 19/19 on 4.3 GB of sources), which is
    # pure IO waste. The majority base already matches most files; ffmpeg
    # re-times the few outliers exactly at frame granularity.
    majority = Counter(bases).most_common(1)[0][0]
    parts = majority.split("/")
    if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        return paths, infos, None, 0
    target = int(parts[1])
    # 多数派的时间基如果太粗，装不下某个素材的帧率（例如 1/30 遇到 60fps），
    # 那一段的时间戳会被压成一帧一个刻度、时长直接翻倍。这时改用 90000：
    # MP4 的常规刻度，60/120fps 都放得下，而且只是改容器时间戳（不重编码）。
    if any(info.fps and info.fps > target + 0.01 for info in infos if info.fps):
        target = max(target, 90000)
    # 注意比对的是 target（可能已经被上面抬到 90000），不是原始多数派：
    # 否则时间基 1/30 的素材会被当成"已经合规"而漏改。
    target_base = f"1/{target}"
    need = [i for i, info in enumerate(infos)
            if info.video_time_base and info.video_time_base != target_base]
    if not need:
        return paths, infos, None, 0
    workdir = tempfile.mkdtemp(prefix=temp_tag() + "tb_")
    prepared = list(paths)
    prepared_infos = list(infos)
    try:
        for index in need:
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled("已取消合并")
            path = paths[index]
            out = Path(workdir) / f"{index:03d}_tb.mp4"
            cmd = [
                ffmpeg, "-y", "-loglevel", "error", "-nostdin", "-i", path,
                "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                # A copied video track must not be re-timed - the default CFR
                # output mode drops frames that do not fit the constant grid.
                "-fps_mode", "passthrough",
                "-video_track_timescale", str(target), str(out),
            ]
            returncode, stderr = run_ffmpeg_step(
                cmd, cancel_event, pause_event, on_pause_state,
            )
            if returncode == -1:
                raise MergeCancelled("已取消合并")
            if returncode != 0:
                raise RuntimeError(f"统一时间基失败：{Path(path).name}\n{(stderr or '')[-800:]}")
            prepared[index] = str(out)
            wait_file_ready(str(out))
            prepared_infos[index] = probe(str(out), ffprobe)
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return prepared, prepared_infos, workdir, len(need)


def _concat_escape(path: str) -> str:
    return Path(path).resolve().as_posix().replace("'", "'\\''")


def write_concat_list(
    paths: list[str],
    list_path: str,
    durations: Optional[list[float]] = None,
    infos: Optional[list["MediaInfo"]] = None,
) -> None:
    """Write a concat list with an explicit per-segment ``duration``.

    The video track is the sync reference, and the two mux chains must share
    the SAME per-segment length:

      * video chain — read from this concat demuxer, copied bit-for-bit;
      * audio chain (fallback) — each segment is trimmed/padded to
        ``video_duration`` in its own filter (see ``build_lossless_cmd``).

    So the list ``duration`` here is pinned to the *video stream duration*, so
    the copied video segment ends on its last real frame. Two things this must
    NOT do:

      * Do not lay segments out by the *container* duration. MP4 containers
        often carry 12~33 ms of tail padding beyond the real stream; copied
        video keeps that padding at every seam and it stacks across a 10~20
        episode batch, stretching the video ahead of the audio.
      * Do not take ``max(video, audio)``. When a source's audio stream runs a
        few tens of ms longer than the video (AAC frame / encoder-delay tail
        padding), pinning to the audio length leaves the video tail hanging
        empty for that margin on every segment; the empty margins stack and
        the video ends up ahead of the audio again. The audio tail padding is
        dropped harmlessly — it is not real sound.

    The compressed packets are still copied bit-for-bit; this only tells the
    demuxer where each segment's timeline ends, so no frames are dropped.

    The earlier green-screen concern was caused by HEVC segments carrying
    incompatible VPS/SPS/PPS layouts (not by the duration line itself); the
    encoder path now repeats parameter sets in-band on every IDR, so a
    boundary gap no longer leaves a decoder on a stale SPS.
    """
    with open(list_path, "w", encoding="utf-8", newline="\n") as handle:
        for index, path in enumerate(paths):
            handle.write(f"file '{_concat_escape(path)}'\n")
            video_dur = durations[index] if durations and index < len(durations) and durations[index] > 0 else 0.0
            audio_dur = 0.0
            if infos and index < len(infos):
                audio_dur = infos[index].audio_duration or 0.0
            # Video is the reference; fall back to audio only when there is no
            # usable video stream (pure-audio segment).
            segment_dur = video_dur if video_dur > 0 else audio_dur
            if segment_dur > 0:
                handle.write(f"duration {segment_dur:.6f}\n")


def audio_params_match(infos: list[MediaInfo]) -> bool:
    """True when every audio track can be stream-copied in one concat.

    The concat demuxer keeps one timebase; mixing sample rates or codecs
    corrupts audio duration. Channels are also normalized by the fast path.
    """
    audio = [i for i in infos if i.audio_codec]
    if not audio or len(audio) != len(infos):
        return False
    first = audio[0]
    return all(
        i.audio_codec == first.audio_codec
        and i.sample_rate == first.sample_rate
        and i.channels == first.channels
        for i in audio[1:]
    )


# 成片可写入的容器元数据标签（MP4/MKV/MOV 通用）。date 为拍摄/制作日期，
# comment 留给合并备注（来源段数、工具链等）；artist 为创作者/作者。
METADATA_KEYS = ("title", "artist", "comment", "date")
_METADATA_MAXLEN = {"title": 120, "artist": 80, "comment": 500, "date": 40}


def normalize_metadata(meta: dict | None) -> dict:
    """收敛成片元数据：只保留合法标签、去首尾空白、丢弃空值与超长截断。

    非法键（或非字典输入）一律忽略，避免把脏参数塞进 ffmpeg 命令行。
    """
    out: dict[str, str] = {}
    if not isinstance(meta, dict):
        return out
    for key in METADATA_KEYS:
        value = meta.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        out[key] = text[:_METADATA_MAXLEN.get(key, 200)]
    return out


def build_metadata_args(meta: dict | None) -> list[str]:
    """生成 ``-metadata key=value`` 命令参数；无有效标签时返回空列表。"""
    args: list[str] = []
    for key, value in normalize_metadata(meta).items():
        args.extend(["-metadata", f"{key}={value}"])
    return args


def apply_metadata(cmd: list[str], meta: dict | None) -> list[str]:
    """把 ``-metadata`` 段插到输出文件（命令末项）之前，返回新命令列表。

    ffmpeg 的输出文件必须是命令最后一项，元数据选项只能放在它之前；
    无有效标签时原样返回，不改动命令。
    """
    args = build_metadata_args(meta)
    if not args or not cmd:
        return list(cmd)
    cmd = list(cmd)
    cmd[-1:-1] = args
    return cmd


def build_copy_cmd(output: str, ffmpeg: str, list_path: str) -> list[str]:
    """Fastest lossless path: stream-copy both video and audio from concat.

    Deliberately NO +faststart: it rewrites the whole file to move the moov
    atom to the front (measured ~18x slower on 1 GB). It only helps HTTP
    progressive playback; local files read moov from the tail instantly.
    """
    return [
        ffmpeg, "-hide_banner", "-nostdin", "-y",
        "-fflags", "+genpts",
        "-f", "concat", "-safe", "0", "-i", list_path,
        "-map", "0:v:0", "-c:v", "copy",
        "-map", "0:a:0?", "-c:a", "copy",
        # Never re-time a copied video track. The default CFR output mode
        # re-samples against a constant grid and drops frames whose
        # timestamps do not fit — with B-frames that removes most of the
        # movie (measured 115344 -> 31012 frames on a 64-minute clip).
        "-fps_mode", "passthrough",
        "-avoid_negative_ts", "make_zero",
        "-progress", "pipe:1", "-nostats",
        output,
    ]


def build_lossless_cmd(
    paths: list[str],
    output: str,
    ffmpeg: str,
    list_path: str,
    infos: list[MediaInfo],
) -> list[str]:
    """Bit-exact video + unified audio in one ffmpeg run.

    Fast path (every segment has audio at the SAME sample rate): a SINGLE
    concat demuxer input feeds both streams — video is copied byte-for-byte,
    audio is decoded, resampled to 48 kHz and re-encoded. Each source file
    is opened ONCE. The old code opened every file a second time via a
    separate -i just for audio, which doubled disk IO on multi-GB segments.

    Fallback (any segment has no audio OR sample rates differ): per-input
    filter graph. CRITICAL: a single concat input cannot safely carry mixed
    44.1k/48k audio — the demuxer keeps one timebase and the 44.1k segments
    get time-stretched, silently dropping ~610s of audio on a 2h batch
    (measured: 7508s video vs 6898s audio -> playback seeks back to start
    and goes silent after ~1h55m). audio_params_match() gates this branch.
    """
    if audio_params_match(infos):
        return [
            ffmpeg, "-hide_banner", "-nostdin", "-y",
            "-fflags", "+genpts",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-map", "0:v:0", "-c:v", "copy",
            "-map", "0:a:0",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-af", "aresample=48000:async=1:first_pts=0",
            # Keep the copied video timing untouched - see build_copy_cmd.
            "-fps_mode", "passthrough",
            "-avoid_negative_ts", "make_zero",
            "-progress", "pipe:1", "-nostats",
            output,
        ]

    filters: list[str] = []
    labels: list[str] = []
    audio_args: list[str] = []
    for index, (path, info) in enumerate(zip(paths, infos)):
        audio_args.extend(["-i", path])
        duration = max(info.video_duration or info.duration, 0.04)
        if info.audio_codec:
            audio_filter = (
                f"[{index + 1}:a:0]asetpts=PTS-STARTPTS,aresample=48000,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=start=0:duration={duration:.6f},apad,"
                f"atrim=start=0:duration={duration:.6f},asetpts=PTS-STARTPTS"
            )
        else:
            audio_filter = (
                "anullsrc=r=48000:cl=stereo,"
                f"atrim=start=0:duration={duration:.6f},asetpts=PTS-STARTPTS"
            )
        filters.append(f"{audio_filter}[a{index}]")
        labels.append(f"[a{index}]")
    filters.append("".join(labels) + f"concat=n={len(paths)}:v=0:a=1[outa]")

    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-y",
        "-fflags", "+genpts",
        "-f", "concat", "-safe", "0", "-i", list_path,
    ]
    cmd.extend(audio_args)
    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0", "-c:v", "copy",
        "-map", "[outa]",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        # Keep the copied video timing untouched - see build_copy_cmd.
        "-fps_mode", "passthrough",
        "-avoid_negative_ts", "make_zero",
        "-progress", "pipe:1", "-nostats",
        output,
    ])
    return cmd


def verify_output(
    output: str,
    ffprobe: str,
    expected_duration: float,
    expected_frames: int,
    expected_audio_duration: float = 0.0,
    source_gaps: Optional[list[tuple[str, int, float]]] = None,
    ffmpeg: Optional[str] = None,
    check_decode: bool = False,
    decode_error_threshold: int = 5,
    source_has_audio: Optional[bool] = None,
    check_silence: bool = False,
) -> tuple[bool, str]:
    """Verify muxed result against the source plan.

    Checks that video duration matches the sum of source video durations and
    that the frame count is preserved (bit-exact stream copy must not add or
    drop frames). When ``expected_audio_duration`` is supplied, audio length
    is checked too — a single concat input with mixed 44.1k/48k audio can
    silently drop minutes of audio while video stays correct, which the
    video-only check used to miss.

    ``source_has_audio`` 为 True 时，若成片探测不到音轨则判缺音轨；为 False/None 不核对。
    ``check_silence`` 开启后对成片跑 ``volumedetect``，整段近乎静音（峰值低于
    ``SILENCE_MAX_DB``）判异常。``expected_duration`` / ``expected_frames`` 必须描述
    源素材 *实际* 包含的内容；``source_gaps`` 列出被截断的源文件以便归因。
    """
    try:
        info = probe(output, ffprobe)
    except Exception as exc:  # noqa: BLE001
        record_exception(exc, f"成片自检探测 {Path(output).name}")
        return False, f"输出探测失败：{exc}"
    video_duration = info.video_duration or info.duration
    duration_delta = abs(video_duration - expected_duration)
    problems: list[str] = []
    notes: list[str] = []
    if expected_duration > 0 and duration_delta > 1.0:
        problems.append(
            f"时长不符（预期 {expected_duration:.2f} 秒，实际 {video_duration:.2f} 秒，"
            f"差 {duration_delta:.2f} 秒）"
        )
    if expected_frames > 0 and info.frame_count > 0 and abs(info.frame_count - expected_frames) > 2:
        problems.append(
            f"帧数不符（预期 {expected_frames}，实际 {info.frame_count}）"
        )
    if not info.video_codec:
        problems.append("输出缺少视频流")
    elif video_duration > 0 and info.frame_count <= 0 and info.real_frame_count <= 0:
        # 有视频流、有时长，但容器不报帧数且逐包也读不到帧：内容可能为空。
        notes.append("成片声明了视频时长，但探测不到有效帧，请人工打开确认")
    if check_decode and ffmpeg:
        decode_errors = decode_error_count(output, ffmpeg)
        if decode_errors < 0:
            notes.append("ffmpeg 不可用，跳过重解码坏帧校验")
        elif decode_errors > decode_error_threshold:
            problems.append(
                f"解码检出 {decode_errors} 处错误（可能存在坏帧/花屏）"
            )
    if source_has_audio and not info.audio_codec:
        problems.append("成片缺少音轨（源素材含音频，成片探测不到音频流）")
    if expected_audio_duration > 0 and info.audio_codec:
        audio_delta = abs((info.audio_duration or 0.0) - expected_audio_duration)
        if audio_delta > 2.0:
            problems.append(
                f"音频时长不符（预期 {expected_audio_duration:.2f} 秒，"
                f"实际 {info.audio_duration:.2f} 秒，差 {audio_delta:.2f} 秒）"
            )
    if check_silence and info.audio_codec and ffmpeg:
        _mean_db, max_db = measure_audio_volume(output, ffmpeg)
        if max_db is None:
            notes.append("音频音量探测跳过（无音频流或探测失败）")
        elif max_db <= SILENCE_MAX_DB:
            problems.append(
                f"成片音频近乎静音（峰值音量 {max_db:.1f} dB，低于 {SILENCE_MAX_DB:.0f} dB）"
            )
    # 源文件本身不完整 —— 这是最常见、也最容易被误诊成"合并出错"的原因。
    if source_gaps:
        total_missing_frames = sum(item[1] for item in source_gaps)
        total_missing_seconds = sum(item[2] for item in source_gaps)
        names = "、".join(item[0] for item in source_gaps[:6])
        if len(source_gaps) > 6:
            names += f" 等 {len(source_gaps)} 个文件"
        gap_note = (
            f"源文件不完整（下载未完成或已损坏）：{names}，"
            f"共缺少 {total_missing_frames} 帧 / {total_missing_seconds:.2f} 秒内容，"
            f"输出对应位置为空白。请重新下载这些文件后再合并。"
        )
        if problems:
            problems.append(gap_note)
        else:
            notes.append(gap_note)
    subtitle_count = sum(
        1 for track in probe_track_streams(output, ffprobe) if track["kind"] == "subtitle"
    )
    subtitle_label = f"，字幕 {subtitle_count} 条" if subtitle_count else ""
    if problems:
        return False, "；".join(problems)
    tail = ("  ⚠ " + "  ⚠ ".join(notes)) if notes else ""
    return True, (
        f"自检通过：视频 {video_duration:.2f} 秒 / {info.frame_count or '?'} 帧，"
        f"编码 {info.video_codec}，音频 {info.audio_codec or '无'} @ {info.sample_rate or '?'} Hz"
        f"{subtitle_label}" + tail
    )


# ---------------------------------------------------------------- 接缝复核

# 判据尺度均为 0~255（RGB 亮度/色差）。
SEAM_BLACK_LUMA = 10.0   # 接缝一侧平均亮度低于此值，判为黑帧
SEAM_DUP_DIFF = 0.5      # 相邻帧像素均方差低于此值，判为近乎重复（仅提示）


def seam_cut_points(durations: list[float]) -> list[float]:
    """按各段视频时长累加，返回成片内每个接缝的时刻（秒）。

    ``durations`` 为各段成片内时长；n 段素材有 n-1 个接缝。
    """
    points: list[float] = []
    acc = 0.0
    for duration in durations[:-1]:
        acc += max(0.0, duration)
        points.append(acc)
    return points


def _frame_luma(pixels: bytes, width: int, height: int) -> float:
    """RGB24 帧的平均亮度（Rec.601 近似）；数据不足时返回 0。"""
    pixels_per_frame = width * height
    if width <= 0 or height <= 0 or len(pixels) < pixels_per_frame * 3:
        return 0.0
    total = 0.0
    for i in range(pixels_per_frame):
        r = pixels[i * 3]
        g = pixels[i * 3 + 1]
        b = pixels[i * 3 + 2]
        total += 0.299 * r + 0.587 * g + 0.114 * b
    return total / pixels_per_frame


def _frame_diff_rms(left: bytes, right: bytes, width: int, height: int) -> float:
    """两帧 RGB 逐像素均方差（0~255）；数据不足时返回 0。"""
    pixels_per_frame = width * height
    if len(left) < pixels_per_frame * 3 or len(right) < pixels_per_frame * 3:
        return 0.0
    square = 0.0
    channel_count = pixels_per_frame * 3
    for i in range(channel_count):
        delta = left[i] - right[i]
        square += delta * delta
    return (square / channel_count) ** 0.5


def _grab_frame_raw(
    path: str, seek: float, width: int, height: int,
    ffmpeg: Optional[str], timeout: float = 15.0,
) -> Optional[bytes]:
    """抽单帧为 RGB24 原始像素；ffmpeg 不可用/失败/超时返回 None（不误判）。"""
    if not ffmpeg or not Path(ffmpeg).is_file():
        return None
    want = width * height * 3
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, seek):.3f}", "-i", path,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=no_window_flags(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    data = proc.stdout
    if len(data) < want:
        return None
    return data[:want]


def review_seams(
    output: str,
    infos: list[MediaInfo],
    ffmpeg: Optional[str],
    ffprobe: str,
    window: float = 0.12,
) -> dict:
    """逐接缝抽帧复核成片画面连续性，不改动既有自检的通过/失败判定。

    返回 ``{"ok", "skipped", "seams", "message"}``：

    - ``seams``：逐接缝记录 ``index / at / left / right / issues /
      luma_left / luma_right / diff``；``issues`` 为判读结论列表。
    - 黑帧、抽帧失败记为可疑项；前后帧近乎重复仅作提示。画面突变/花屏
      需要内容级判据，首轮只透出两侧亮度与帧差指标，不擅自判坏。
    - ``skipped`` 非空表示本次未做复核及原因。
    """
    result: dict[str, object] = {"ok": True, "skipped": "", "seams": [], "message": ""}
    if not ffmpeg or not Path(ffmpeg).is_file():
        result["skipped"] = "ffmpeg 不可用，跳过接缝复核"
        return result
    if not infos or len(infos) < 2:
        result["skipped"] = "单段素材，无接缝"
        return result
    try:
        info = probe(output, ffprobe)
    except Exception as exc:  # noqa: BLE001
        record_exception(exc, f"接缝复核探测 {Path(output).name}")
        result["skipped"] = f"探测失败：{exc}"
        return result
    width, height = info.width, info.height
    if not width or not height:
        result["skipped"] = "读不到画面尺寸，跳过接缝复核"
        return result

    durations = [max(0.0, (item.video_duration or item.duration or 0.0)) for item in infos]
    points = seam_cut_points(durations)
    half = max(0.03, min(window, min(durations) / 2 if durations else window))

    seams: list[dict] = []
    suspicious: list[dict] = []
    for index, at in enumerate(points):
        left_name = Path(infos[index].path).name
        right_name = Path(infos[index + 1].path).name
        prev = _grab_frame_raw(output, at - half, width, height, ffmpeg)
        nxt = _grab_frame_raw(output, at + half, width, height, ffmpeg)
        entry: dict[str, object] = {
            "index": index + 1, "at": round(at, 3),
            "left": left_name, "right": right_name,
            "issues": [], "luma_left": None, "luma_right": None, "diff": None,
        }
        if prev is None or nxt is None:
            entry["issues"] = ["接缝处抽帧失败，未能判定"]
            seams.append(entry)
            suspicious.append(entry)
            continue
        luma_left = _frame_luma(prev, width, height)
        luma_right = _frame_luma(nxt, width, height)
        diff = _frame_diff_rms(prev, nxt, width, height)
        entry["luma_left"] = round(luma_left, 1)
        entry["luma_right"] = round(luma_right, 1)
        entry["diff"] = round(diff, 1)
        issues: list[str] = []
        if luma_left < SEAM_BLACK_LUMA or luma_right < SEAM_BLACK_LUMA:
            issues.append("接缝处出现黑帧")
        if diff <= SEAM_DUP_DIFF:
            issues.append("接缝前后帧近乎重复（提示，需人工确认）")
        entry["issues"] = issues
        seams.append(entry)
        if any("黑帧" in item for item in issues):
            suspicious.append(entry)

    result["seams"] = seams
    if suspicious:
        names = "、".join(f"第 {item['index']} 处" for item in suspicious[:6])
        result["message"] = (
            f"检出 {len(suspicious)} 处可疑接缝（{names}），建议人工打开确认"
        )
    elif seams:
        result["message"] = f"已复核 {len(seams)} 处接缝，未发现黑帧/缺帧"
    return result


# ---------------------------------------------------------------- 接缝自动抽检

# 抽检判据尺度（秒）；时长阈值沿用 ``verify_output`` 的 1.0s 口径。
SEAM_DURATION_TOL = 1.0
# 接缝距最近关键帧超过该秒数（约一个 GOP）即提示人工确认；重编码成片 GOP 由编码器决定。
SEAM_KEYFRAME_TOL = 1.0


def _keyframe_times(path: str, ffprobe: str) -> list[float]:
    """返回成片关键帧 ``pts_time`` 列表（秒，升序）。

    探测失败 / 读不到帧返回空列表；调用方据此把关键帧检查记为「不适用」，
    不据此判坏。
    """
    if not ffprobe or not Path(ffprobe).is_file():
        return []
    # 只读容器包索引（packet）取关键帧标志，不解码帧；frame= 逐帧枚举在长合集上
    # 要扫描全部帧，分钟级才返回，packet 索引读取快一个数量级以上。
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, creationflags=no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError, subprocess.TimeoutExpired):
        return []
    times: list[float] = []
    for line in (result.stdout or "").splitlines():
        parts = [p for p in line.strip().split(",") if p != ""]
        if len(parts) >= 2 and "K" in parts[1]:
            try:
                times.append(float(parts[0]))
            except ValueError:
                continue
    return sorted(times)


def _nearest_keyframe(at: float, keyframes: list[float]) -> tuple[Optional[float], Optional[float]]:
    """返回距接缝时刻最近的关键帧时间戳与距离；无关键帧返回 (None, None)。"""
    if not keyframes:
        return None, None
    nearest = min(keyframes, key=lambda t: abs(t - at))
    return nearest, abs(nearest - at)


def _dump_seam_evidence(result: dict, evidence_path: Optional[str]) -> dict:
    """把抽检结论落为 JSON 证据文件；路径为空则不落盘。"""
    if evidence_path:
        target = Path(evidence_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def audit_seams(
    output: str,
    infos: list[MediaInfo],
    ffmpeg: Optional[str],
    ffprobe: str,
    evidence_path: Optional[str] = None,
    window: float = 0.12,
    meta: Optional[dict] = None,
) -> dict:
    """接缝自动抽检：时长对齐 + 关键帧分布 + 两侧画面连续性，自动分级。

    分级 ``status``：

    - ``ok``：时长对齐通过、各接缝抽帧成功、无黑帧 / 关键帧偏远。
    - ``needs_review``：存在需人工确认的问题（时长未对齐、黑帧、抽帧失败、关键帧偏远）。
    - ``skipped``：工具不可用 / 单段素材 / 探测失败，本次未形成判定。

    不翻转既有自检的通过 / 失败结论，只产出抽检结论与依据；``evidence_path``
    给定时把结构化证据写为 JSON（含接缝时刻、两侧亮度、帧差、最近关键帧与距离、
    问题清单）。
    """
    result: dict[str, object] = {
        "output": str(output),
        "status": "skipped",
        "skipped_reason": "",
        "expected_duration": 0.0,
        "actual_duration": 0.0,
        "duration_delta": None,
        "duration_aligned": None,
        "keyframes": [],
        "seams": [],
        "problems": [],
        "notes": [],
        "message": "",
    }
    if meta:
        result.update(meta)
    if not ffmpeg or not Path(ffmpeg).is_file():
        result["skipped_reason"] = "ffmpeg 不可用，跳过接缝抽检"
        return _dump_seam_evidence(result, evidence_path)
    if not infos or len(infos) < 2:
        result["status"] = "ok"
        result["skipped_reason"] = "单段素材，无接缝"
        result["message"] = "单段素材，无接缝"
        return _dump_seam_evidence(result, evidence_path)

    try:
        info = probe(output, ffprobe)
    except Exception as exc:  # noqa: BLE001
        record_exception(exc, f"接缝抽检探测 {Path(output).name}")
        result["skipped_reason"] = f"探测失败：{exc}"
        return _dump_seam_evidence(result, evidence_path)
    width, height = info.width, info.height
    if not width or not height:
        result["skipped_reason"] = "读不到画面尺寸，跳过接缝抽检"
        return _dump_seam_evidence(result, evidence_path)

    durations = [max(0.0, (item.video_duration or item.duration or 0.0)) for item in infos]
    expected = sum(durations)
    actual = info.video_duration or info.duration or 0.0
    duration_delta = abs(actual - expected) if expected > 0 else None
    duration_aligned = (expected <= 0) or (duration_delta is not None
                                          and duration_delta <= SEAM_DURATION_TOL)
    result["expected_duration"] = round(expected, 3)
    result["actual_duration"] = round(actual, 3)
    result["duration_delta"] = round(duration_delta, 3) if duration_delta is not None else None
    result["duration_aligned"] = duration_aligned
    problems: list[str] = result["problems"]  # type: ignore[assignment]
    if not duration_aligned and duration_delta is not None:
        problems.append(
            f"时长未对齐（预期 {expected:.2f}s，实际 {actual:.2f}s，差 {duration_delta:.2f}s）")

    keyframes = _keyframe_times(output, ffprobe)
    result["keyframes"] = [round(t, 3) for t in keyframes]
    if not keyframes:
        result["notes"].append("关键帧分布探测不到，关键帧检查记为不适用")

    points = seam_cut_points(durations)
    half = max(0.03, min(window, min(durations) / 2 if durations else window))
    seams: list[dict] = []
    for index, at in enumerate(points):
        left_name = Path(infos[index].path).name
        right_name = Path(infos[index + 1].path).name
        prev = _grab_frame_raw(output, at - half, width, height, ffmpeg)
        nxt = _grab_frame_raw(output, at + half, width, height, ffmpeg)
        entry: dict[str, object] = {
            "index": index + 1, "at": round(at, 3),
            "left": left_name, "right": right_name,
            "issues": [], "luma_left": None, "luma_right": None, "diff": None,
            "nearest_keyframe": None, "keyframe_distance": None,
        }
        issues: list[str] = []
        if prev is None or nxt is None:
            issues.append("接缝处抽帧失败，未能判定")
            problems.append(f"第 {index + 1} 处接缝抽帧失败，未能判定")
        else:
            luma_left = _frame_luma(prev, width, height)
            luma_right = _frame_luma(nxt, width, height)
            diff = _frame_diff_rms(prev, nxt, width, height)
            entry["luma_left"] = round(luma_left, 1)
            entry["luma_right"] = round(luma_right, 1)
            entry["diff"] = round(diff, 1)
            if luma_left < SEAM_BLACK_LUMA or luma_right < SEAM_BLACK_LUMA:
                issues.append("接缝处出现黑帧")
                problems.append(f"第 {index + 1} 处接缝出现黑帧")
            if diff <= SEAM_DUP_DIFF:
                issues.append("接缝前后帧近乎重复（提示，需人工确认）")

        nearest, kf_distance = _nearest_keyframe(at, keyframes)
        entry["nearest_keyframe"] = round(nearest, 3) if nearest is not None else None
        entry["keyframe_distance"] = round(kf_distance, 3) if kf_distance is not None else None
        if keyframes and kf_distance is not None and kf_distance > SEAM_KEYFRAME_TOL:
            issues.append(f"接缝距最近关键帧 {kf_distance:.2f}s，建议人工确认")
            problems.append(
                f"第 {index + 1} 处接缝距最近关键帧偏远（{kf_distance:.2f}s）")

        entry["issues"] = issues
        seams.append(entry)
    result["seams"] = seams

    if problems:
        result["status"] = "needs_review"
        result["message"] = f"抽检发现 {len(problems)} 项需人工确认：" + "；".join(problems)
    else:
        result["status"] = "ok"
        result["message"] = (
            f"已抽检 {len(seams)} 处接缝：时长对齐、关键帧与画面连续，未发现异常")
    return _dump_seam_evidence(result, evidence_path)



# ---------------------------------------------------------------- 音画漂移定位

# 单段音画时长差超过此值（秒）即标可疑；段级口径比整片自检更敏感。
DRIFT_SEGMENT_THRESHOLD = 0.5


def segment_av_drift(
    infos: list[MediaInfo], threshold: float = DRIFT_SEGMENT_THRESHOLD,
) -> dict:
    """逐段核算音画时长差与累计偏移，定位音画不齐最严重的段。

    纯基于源片探测数据：每段 ``av_delta = 音频时长 - 视频时长``，
    ``cumulative`` 为到该段结束时音频累计与视频累计的差。无音频段不计差额。
    返回 ``segments / worst / max_cumulative / suspicious``。
    """
    segments: list[dict] = []
    cumulative_v = 0.0
    cumulative_a = 0.0
    worst: Optional[dict] = None
    for index, info in enumerate(infos):
        video = info.real_duration
        has_audio = bool(info.audio_codec)
        audio = info.real_audio_duration if has_audio else 0.0
        cumulative_v += video
        cumulative_a += audio if has_audio else video
        delta = (audio - video) if has_audio else 0.0
        entry: dict[str, object] = {
            "index": index + 1,
            "name": Path(info.path).name,
            "video": round(video, 3),
            "audio": round(audio, 3),
            "av_delta": round(delta, 3),
            "cumulative": round(cumulative_a - cumulative_v, 3),
            "suspicious": bool(has_audio and abs(delta) > threshold),
        }
        segments.append(entry)
        if worst is None or abs(delta) > abs(float(worst["av_delta"])):
            worst = entry
    suspicious = [item for item in segments if item["suspicious"]]
    max_cumulative = max((float(item["cumulative"]) for item in segments), default=0.0)
    return {
        "segments": segments,
        "worst": worst,
        "max_cumulative": round(max_cumulative, 3),
        "suspicious": suspicious,
    }


def drift_report(infos: list[MediaInfo], threshold: float = DRIFT_SEGMENT_THRESHOLD) -> str:
    """生成可读的逐段音画漂移报告；无素材或无可疑段时返回空串。"""
    if not infos:
        return ""
    report = segment_av_drift(infos, threshold)
    suspicious = report["suspicious"]
    if not suspicious:
        return ""
    worst = report["worst"]
    parts = [f"检出 {len(suspicious)} 段音画时长不齐"]
    if worst:
        parts.append(
            f"最差为第 {worst['index']} 段（{worst['name']}，"
            f"音画差 {float(worst['av_delta']):+.2f} 秒）"
        )
    if abs(report["max_cumulative"]) > threshold:
        parts.append(f"累计偏移 {report['max_cumulative']:+.2f} 秒")
    return "，".join(parts)


# ---------------------------------------------------------------- 源片体检

# 短于该秒数视为时长异常（静态画面/残缺素材）。
SOURCE_MIN_DURATION = 1.0


def review_sources(
    infos: list[MediaInfo], min_duration: float = SOURCE_MIN_DURATION,
) -> dict:
    """合并前体检：标注不完整、无视频流、分辨率不一致、缺集/重复集等异常。

    只基于已探测到的元数据，不抽帧/不解码；黑帧、静音等内容级分析另行接入。
    返回 ``{"issues", "summary"}``；每条 issue 为
    ``{path, name, kind, detail}``，kind 取值：
    ``incomplete / no_video / short / bad_resolution /
    duplicate_episode / missing_episode``。
    """
    issues: list[dict] = []
    if not infos:
        return {"issues": issues, "summary": ""}

    by_path = {item.path: item for item in infos}
    groups = group_paths_by_name([item.path for item in infos])

    for _key, members in groups:
        member_infos = [by_path[m] for m in members]
        # 分辨率多数派作为本组基准。
        res_counter = Counter((item.width, item.height) for item in member_infos)
        base_res = res_counter.most_common(1)[0][0]

        episode_seen: dict[int, list[str]] = {}
        for item in member_infos:
            name = Path(item.path).name
            entry: dict[str, object] = {"path": item.path, "name": name, "kind": "", "detail": ""}

            if item.truncated and item.missing_frames > 0:
                entry["kind"] = "incomplete"
                entry["detail"] = (
                    f"内容不完整（缺 {item.missing_frames} 帧 / "
                    f"{item.missing_duration:.2f} 秒）"
                )
                issues.append(entry)
            elif not item.video_codec or not item.width or not item.height:
                entry["kind"] = "no_video"
                entry["detail"] = "读不到视频流"
                issues.append(entry)
            else:
                duration = item.video_duration or item.duration or 0.0
                if duration <= 0:
                    entry["kind"] = "short"
                    entry["detail"] = "时长为 0"
                    issues.append(entry)
                elif duration < min_duration:
                    entry["kind"] = "short"
                    entry["detail"] = f"时长过短（{duration:.2f} 秒）"
                    issues.append(entry)
                if (item.width, item.height) != base_res:
                    issues.append({
                        "path": item.path, "name": name, "kind": "bad_resolution",
                        "detail": f"分辨率与多数素材不一致（{item.width}x{item.height}）",
                    })

            episode = parse_episode_number(Path(item.path).stem)
            if episode.number is not None:
                end = episode.number_end or episode.number
                for number in range(episode.number, end + 1):
                    episode_seen.setdefault(number, []).append(item.path)

        # 重复集号
        for number, paths in episode_seen.items():
            if len(paths) > 1:
                issues.append({
                    "path": paths[0], "name": Path(paths[0]).name,
                    "kind": "duplicate_episode",
                    "detail": f"集号 {number} 出现 {len(paths)} 次",
                })
        # 缺集（集号连续区间内的缺口）
        if episode_seen:
            lo, hi = min(episode_seen), max(episode_seen)
            missing = [n for n in range(lo, hi + 1) if n not in episode_seen]
            for number in missing:
                issues.append({
                    "path": "", "name": "", "kind": "missing_episode",
                    "detail": f"缺第 {number} 集",
                })

    summary = ""
    if issues:
        kinds = Counter(item["kind"] for item in issues)
        summary = f"素材体检：共 {len(issues)} 项提示（" + "，".join(
            f"{label} {count}" for label, count in kinds.items()
        ) + "）"
    return {"issues": issues, "summary": summary}


def resume_clip_plan(clip_plan: list[dict]) -> dict:
    """续做裁剪任务前归一化逐段状态（已成功段保留，只重跑失败/缺失段）。

    - 已完成（done）且产物仍在磁盘的段保留，不再重跑；
    - 已完成但产物已被删除或移走的段回退为 ok，重新导出；
    - 上次失败（failed）及其余异常态的段回退为 ok，重新执行。

    原地修改每条 clip 的 ``status``，返回 ``{retried, kept, missing}``：
    retried=待重跑段数，kept=保留段数，missing=原 done 但产物缺失的段数。
    """
    retried = kept = missing = 0
    for clip in clip_plan:
        status = clip.get("status", "ok")
        out = clip.get("out_path") or ""
        if status == "done":
            if out and Path(out).is_file():
                kept += 1
                continue
            missing += 1
            clip["status"] = "ok"
            retried += 1
        else:
            if status != "ok":
                clip["status"] = "ok"
            retried += 1
    return {"retried": retried, "kept": kept, "missing": missing}


def build_chapter_list(
    infos: list[MediaInfo],
    names: Optional[list[str]] = None,
) -> list[tuple[int, int, str]]:
    """Build one chapter per source segment as (start_ms, end_ms, title)."""
    chapters: list[tuple[int, int, str]] = []
    start_ms = 0
    for index, info in enumerate(infos):
        duration = max(info.video_duration or info.duration or 0.0, 0.0)
        end_ms = start_ms + int(round(duration * 1000))
        if end_ms <= start_ms:
            end_ms = start_ms + 1
        source = names[index] if names and index < len(names) else info.path
        title = Path(source).stem.replace("\r", " ").replace("\n", " ").replace("=", "＝")
        chapters.append((start_ms, end_ms, f"{index + 1:02d} {title}"))
        start_ms = end_ms
    return chapters


def _iter_boxes(data: bytes):
    """Yield (offset, size, type, header_len) for every box inside ``data``."""
    offset = 0
    total = len(data)
    while offset + 8 <= total:
        size = int.from_bytes(data[offset:offset + 4], "big")
        try:
            kind = data[offset + 4:offset + 8].decode("latin1")
        except UnicodeDecodeError:
            break
        header = 8
        if size == 1:
            if offset + 16 > total:
                break
            size = int.from_bytes(data[offset + 8:offset + 16], "big")
            header = 16
        elif size == 0:
            size = total - offset
        if size < header or offset + size > total:
            break
        yield offset, size, kind, header
        offset += size


def _build_chpl_box(chapters: list[tuple[int, int, str]]) -> bytes:
    """Build a QuickTime 'chpl' (chapter list) box.

    The layout follows the version FFmpeg itself writes, which was reverse
    engineered from a real muxer output (byte-exact reference):

        size(4) 'chpl'(4) version(1)=1 flags(4)=0 count(4)
        per chapter: start(8, big endian, 100 ns units) len(1) title(len)

    Version 0 — the layout used by the first implementation — is silently
    IGNORED by FFmpeg's demuxer: it reads the chapter count from the wrong
    offset, ends up with zero chapters and reports an empty chapter list.
    That is why the writer returned True while ffprobe showed no chapters at
    all. The 8-byte 100 ns start also matters: version 1 stores 64-bit
    times, so a 74-minute movie does not overflow.
    """
    payload = bytearray()
    payload += b"\x01"                      # version 1
    payload += b"\x00\x00\x00\x00"          # flags
    payload += len(chapters).to_bytes(4, "big")
    for start_ms, _end_ms, title in chapters:
        payload += int(max(start_ms, 0) * 10000).to_bytes(8, "big")   # ms -> 100 ns
        raw = title.encode("utf-8", "replace")[:255]
        payload += bytes([len(raw)])
        payload += raw
    return (len(payload) + 8).to_bytes(4, "big") + b"chpl" + bytes(payload)


def write_mp4_chapters(path: str, chapters: list[tuple[int, int, str]]) -> bool:
    """Write the chapter list straight into the MP4's moov as a 'chpl' box.

    Feeding an ffmetadata file to FFmpeg has two drawbacks that both showed up
    in real merges: FFmpeg 8 writes the metadata file's data stream into the
    MP4 as a third (bin_data) track, and the chapters themselves were silently
    dropped when the metadata was copied with -map_metadata instead of
    -map_chapters. Writing the QuickTime chapter list directly keeps the file
    at exactly two tracks and puts the chapter markers where players look for
    them.

    The moov box is rewritten in place. It is the last box of every MP4 this
    tool produces, so the media data in front of it never moves; a file whose
    moov sits at the front (faststart) is left untouched instead of being
    rewritten with shifted chunk offsets.
    """
    if not chapters:
        return False
    file_path = Path(path)
    if not file_path.is_file():
        return False
    total = file_path.stat().st_size
    with open(path, "rb") as handle:
        moov_offset = -1
        moov_size = 0
        offset = 0
        while offset + 8 <= total:
            handle.seek(offset)
            header = handle.read(16)
            if len(header) < 8:
                break
            size = int.from_bytes(header[:4], "big")
            kind = header[4:8].decode("latin1", "replace")
            head = 8
            if size == 1:
                size = int.from_bytes(header[8:16], "big")
                head = 16
            elif size == 0:
                size = total - offset
            if size < head:
                break
            if kind == "moov":
                moov_offset = offset
                moov_size = size
                break
            offset += size
        if moov_offset < 0 or moov_offset + moov_size != total:
            # moov is not the last box (faststart) — rewriting it would move
            # the media data and invalidate every chunk offset.
            return False
        handle.seek(moov_offset)
        moov = handle.read(moov_size)
    if len(moov) < 8:
        return False
    body = bytearray(moov[8:])

    chpl = _build_chpl_box(chapters)

    rebuilt = bytearray()
    inserted = False
    for off, size, kind, _head in _iter_boxes(bytes(body)):
        if kind == "chpl":
            continue                          # replace an existing chapter list
        if kind == "udta":
            # The chapter list belongs INSIDE 'udta' - that is where FFmpeg's
            # own muxer puts it and where the demuxer looks for it.
            inner = body[off + _head:off + size]
            new_udta = (
                (len(inner) + 8 + len(chpl)).to_bytes(4, "big")
                + b"udta"
                + chpl
                + bytes(inner)
            )
            rebuilt += new_udta
            inserted = True
            continue
        rebuilt += body[off:off + size]
    if not inserted:
        # No 'udta' in this moov - create one that holds the chapter list.
        rebuilt += (len(chpl) + 8).to_bytes(4, "big") + b"udta" + chpl

    new_moov = (len(rebuilt) + 8).to_bytes(4, "big") + b"moov" + bytes(rebuilt)
    try:
        with open(path, "r+b") as handle:
            handle.seek(moov_offset)
            handle.write(new_moov)
            handle.truncate(moov_offset + len(new_moov))
    except OSError:
        return False
    return True


def probe_chapters(output: str, ffprobe: str) -> list[str]:
    """Return chapter titles from a muxed file; empty when none were written."""
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_chapters", "-of", "json", output],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=no_window_flags(), timeout=120,
        )
        if result.returncode != 0:
            return []
        data = json.loads(result.stdout or "{}")
        return [
            str(chapter.get("tags", {}).get("title", ""))
            for chapter in data.get("chapters", [])
        ]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def estimate_output(
    infos: list[MediaInfo],
    mode: str,
    reencoded: list[int],
    crf: int,
    use_nvenc: bool,
    ssd_enabled: bool = False,
) -> tuple[int, float, list[str]]:
    """Rough estimate of output size and wall-clock time before merging.

    Numbers are intentionally conservative and labelled as estimates in the
    UI; the point is to catch "wrong segment set / unexpectedly huge output"
    before a long run, not to predict exact bytes.
    """
    notes: list[str] = []
    total_seconds = sum(max(i.video_duration or i.duration, 0.0) for i in infos)
    video_bytes = 0.0
    for index, info in enumerate(infos):
        duration = max(info.video_duration or info.duration, 0.0)
        source_bytes = 0
        try:
            source_bytes = Path(info.path).stat().st_size
        except OSError:
            pass
        if mode == "lossless" and index not in reencoded:
            video_bytes += source_bytes * 0.92  # 音频约占 8%
        elif mode == "lossless":
            bps = 15_000_000 if info.video_codec.lower() in ("hevc", "h265") else 12_000_000
            video_bytes += bps * duration / 8
        else:
            bps = max(2_000_000, 20_000_000 - crf * 800_000)
            video_bytes += bps * duration / 8
    audio_bytes = 24_000 * total_seconds  # 192k AAC
    estimated_bytes = int((video_bytes + audio_bytes) * 1.02)

    source_bytes_total = 0
    for info in infos:
        try:
            source_bytes_total += Path(info.path).stat().st_size
        except OSError:
            pass
    disk_speed = 600_000_000 if ssd_enabled else 90_000_000
    copy_seconds = source_bytes_total / disk_speed
    encode_seconds = 0.0
    if mode == "lossless":
        frames = sum(infos[i].real_frames for i in reencoded if 0 <= i < len(infos))
        rate = 180 if use_nvenc else 150
        if infos and infos[0].video_codec.lower() in ("hevc", "h265"):
            rate = 150
        encode_seconds = frames / rate if rate else 0.0
    else:
        frames = sum(i.real_frames for i in infos)
        rate = 400 if use_nvenc else 70
        encode_seconds = frames / rate if rate else 0.0
    estimated_seconds = (copy_seconds + encode_seconds) * 1.15 + 3

    if mode == "lossless":
        notes.append(
            f"{len(infos) - len(reencoded)} 段原码流复制，{len(reencoded)} 段按需重编码"
        )
    else:
        notes.append(f"全部 {len(infos)} 段重编码为 H264")
    notes.append("大小与耗时均为粗略估计，实际取决于素材码率和磁盘/CPU 性能")
    return estimated_bytes, estimated_seconds, notes


def _timestamp(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:06.3f}"


def has_nvenc(ffmpeg: str) -> bool:
    """Check whether this ffmpeg build can use NVIDIA hardware encoding."""
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, creationflags=no_window_flags(),
        )
        return "h264_nvenc" in result.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def run_merge(
    cmd: list[str],
    total_duration: float,
    log_path: str,
    on_progress: ProgressCallback,
    cancel_event,
    pause_event=None,
    on_pause_state=None,
) -> tuple[bool, str]:
    """Run the merge and report progress.

    The cancel check runs on a timer instead of only when a new progress
    line arrives: FFmpeg can go quiet for a long time while it re-times a
    stream, and waiting for the next line meant the cancel button sometimes
    appeared to do nothing for minutes.
    """
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        # 先把实际执行的命令行落进日志：事后排查时 ffmpeg stderr 脱离命令
        # 上下文无法复现，光看报错片段对不上参数。
        log.write("### 命令行\n" + " ".join(cmd) + "\n\n")
        log.flush()
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=log,
            text=True, encoding="utf-8", errors="replace",
            creationflags=no_window_flags(),
        )
        last_status = "准备中..."
        speed = 0.0  # ffmpeg -progress 的 speed=Nx
        started = time.monotonic()
        assert process.stdout is not None

        # 单独线程把 stdout 读进来，主线程只负责轮询取消标志。
        # 如果在主线程里 for line in process.stdout，read() 会阻塞住，
        # 取消信号要等到 FFmpeg 吐出下一行才能被发现。
        lines: list[str] = []

        def reader() -> None:
            try:
                for raw in process.stdout:  # type: ignore[union-attr]
                    lines.append(raw)
            except (OSError, ValueError):
                pass

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()

        cursor = 0
        while True:
            if cancel_event.is_set():
                _terminate_process(process)
                return False, "已取消合并"

            if pause_event is not None and pause_event.is_set():
                # 暂停：挂起 ffmpeg 进程，磁盘和 CPU 都停下来，继续后原地接上
                if not _wait_while_paused(process, pause_event, cancel_event, on_pause_state):
                    _terminate_process(process)
                    return False, "已取消合并"
                continue

            while cursor < len(lines):
                line = lines[cursor].strip()
                cursor += 1
                if line.startswith("speed="):
                    try:
                        speed = float(line.split("=", 1)[1].rstrip("x"))
                    except ValueError:
                        pass
                elif line.startswith("out_time_us="):
                    try:
                        elapsed = int(line.split("=", 1)[1]) / 1_000_000
                        fraction = min(elapsed / total_duration, 1.0) if total_duration > 0 else 0.0
                        parts = [f"{elapsed / 60:.1f}/{total_duration / 60:.1f} 分"]
                        if speed > 0:
                            parts.append(f"{speed:.1f}x")
                            remaining = (total_duration - elapsed) / speed
                            parts.append(f"剩余约 {remaining / 60:.1f} 分")
                        else:
                            wall = time.monotonic() - started
                            if elapsed > 0 and fraction < 1:
                                parts.append(f"预计共约 {wall / fraction / 60:.1f} 分")
                        last_status = " · ".join(parts)
                        on_progress(fraction, last_status)
                    except ValueError:
                        pass
                elif line.startswith("progress=end"):
                    on_progress(1.0, "正在封装 MP4...")

            if process.poll() is not None:
                break
            time.sleep(0.2)

        thread.join(timeout=2)
        return_code = process.wait()
        log.write(f"\n### 退出码 {return_code}\n")
        log.flush()
    if return_code != 0:
        return False, read_log_tail(log_path)
    return True, "合并完成"


def read_log_tail(log_path: str, lines: int = 30) -> str:
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
            content = handle.readlines()
        return "".join(content[-lines:]).strip()[-2500:] or f"FFmpeg 退出码异常（日志为空）"
    except OSError:
        return "无法读取 FFmpeg 日志"


def make_temp_path(suffix: str) -> str:
    handle, path = tempfile.mkstemp(prefix=temp_tag(), suffix=suffix)
    os.close(handle)
    return path


def transfer_file_with_progress(
    src: str,
    dst: str,
    on_progress: Optional[Callable[[float, int, int], None]] = None,
    cancel_event=None,
    remove_source: bool = False,
    pause_event=None,
) -> None:
    """Copy (or move) a file in chunks, reporting progress and honouring cancel.

    Used by the SSD workspace feature: copying multi-GB sources to NVMe and
    moving the finished result back must stay responsive in the GUI and be
    cancellable, unlike a blocking shutil.copy2 call.
    """
    source = Path(src)
    target = Path(dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    # On the same volume a move is an instant rename — no data copy at all.
    if remove_source and source.drive.lower() == target.drive.lower():
        if target.exists():
            target.unlink()
        source.replace(target)
        if on_progress:
            on_progress(1.0, 0, 0)
        return
    total = source.stat().st_size
    done = 0
    with source.open("rb") as reader, target.open("wb") as writer:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                target.unlink(missing_ok=True)
                raise InterruptedError("已取消传输")
            while pause_event is not None and pause_event.is_set():
                # 复制阶段也能暂停：这里是纯 Python 循环，直接原地等即可
                if cancel_event is not None and cancel_event.is_set():
                    target.unlink(missing_ok=True)
                    raise InterruptedError("已取消传输")
                time.sleep(0.15)
            chunk = reader.read(4 * 1024 * 1024)
            if not chunk:
                break
            writer.write(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done / total if total else 1.0, done, total)
    shutil.copystat(source, target)
    if remove_source:
        source.unlink()


def write_playlist(
    paths: list[str],
    infos: list[MediaInfo],
    output: str,
) -> int:
    """Write a classic M3U playlist that references the original files.

    No data is copied or re-encoded — the player reads the source videos in
    list order, so quality is bit-exact by definition. Paths are stored
    relative to the playlist when possible so the folder stays portable.

    Deliberately NO #EXT-X-VERSION: desktop players (PotPlayer, Windows Media
    Player) treat that HLS tag as "this is an HLS stream" and then reject the
    plain MP4 entries with "cannot parse media information". Classic M3U with
    just #EXTM3U + #EXTINF works everywhere.
    Returns the number of entries written.
    """
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    base = target.parent
    lines = ["#EXTM3U"]
    for path, info in zip(paths, infos):
        duration = info.video_duration or info.duration or 0
        try:
            relative = os.path.relpath(path, base)
        except ValueError:  # different Windows drive -> absolute reference
            relative = str(Path(path).resolve())
        reference = relative.replace("\\", "/")
        lines.append(f"#EXTINF:{int(round(duration))},{Path(path).name}")
        lines.append(reference)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (len(lines) - 1) // 2


def write_m3u8(
    paths: list[str],
    infos: list[MediaInfo],
    output: str,
) -> int:
    """Backward-compatible alias; classic M3U content works in .m3u8 too."""
    return write_playlist(paths, infos, output)


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_bool),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def send_to_recycle_bin(path: str) -> bool:
    """Move one file to the Windows recycle bin (undoable, no dependency).

    Deleting a video is never cheap to redo, so the tool never unlinks
    directly: the shell puts the file in the bin and the user can still
    restore it from there.
    """
    if os.name != "nt":
        try:
            Path(path).unlink()
            return True
        except OSError:
            return False
    target = str(Path(path).resolve())
    if not Path(target).exists():
        return True  # already gone: treat as done
    # pFrom 必须是双 NUL 结尾的多字符串
    payload = target + "\0\0"
    buffer = ctypes.create_unicode_buffer(payload, len(payload))
    operation = _SHFILEOPSTRUCTW(
        hwnd=None,
        wFunc=0x0003,          # FO_DELETE
        pFrom=ctypes.cast(buffer, ctypes.c_wchar_p),
        pTo=None,
        fFlags=0x0004 | 0x0010 | 0x0040 | 0x0400,  # SILENT|NOCONFIRM|ALLOWUNDO|NOERRORUI
        fAnyOperationsAborted=False,
        hNameMappings=None,
        lpszProgressTitle=None,
    )
    try:
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    except (AttributeError, OSError):
        return False
    if result != 0 or operation.fAnyOperationsAborted:
        return False
    return not Path(target).exists()


def delete_files_to_recycle_bin(paths: list[str]) -> tuple[list[str], list[str]]:
    """Move many files to the recycle bin; returns (deleted, failed) paths."""
    deleted: list[str] = []
    failed: list[str] = []
    for path in paths:
        if not Path(path).is_file():
            # 已经不存在：不算失败，也不用再删
            deleted.append(path)
            continue
        (deleted if send_to_recycle_bin(path) else failed).append(path)
    return deleted, failed
