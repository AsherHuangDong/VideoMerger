"""Desktop GUI for ordered, lossless FFmpeg video concatenation."""

from __future__ import annotations

import ctypes
import functools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
import tkinter as tk

try:
    from tkinterdnd2 import DND_FILES, Tk as DndTk
except ImportError:  # 拖拽为可选增强，缺库时其余功能照常可用
    DND_FILES = ""
    DndTk = None

from merge_core import (
    VIDEO_EXTS,
    HealthReport,
    HealthStatus,
    MediaInfo,
    MergeCancelled,
    audio_params_match,
    apply_metadata,
    build_chapter_list,
    build_copy_cmd,
    build_copy_trim_cmd,
    build_gif_cmd,
    build_lossless_cmd,
    build_mux_tracks_cmd,
    build_single_reencode_cmd,
    build_screenshot_cmd,
    build_series_name,
    build_series_parts,
    build_remux_cmd,
    build_track_extract_cmd,
    check_file_health,
    cleanup_stale_temp_files,
    collect_source_gaps,
    count_subfolders,
    delete_files_to_recycle_bin,
    estimate_output,
    expected_output_duration,
    file_signature,
    find_binary,
    group_paths_by_name,
    has_nvenc,
    hevc_mixed_paramset_risk,
    make_temp_path,
    natural_cmp,
    natural_cmp_paths,
    needs_reencode,
    normalize_timescales,
    parse_canvas_ratio,
    plan_gif_exports,
    plan_timeline_marks,
    detect_candidate_cuts,
    extract_audio_waveform,
    plan_regularize_names,
    plan_clip_exports,
    plan_screenshot_exports,
    plan_remux_exports,
    probe_track_streams,
    missing_track_report,
    suggest_output_container,
    tracks_from_paths,
    track_extract_extension,
    prepare_selective,
    probe,
    record_exception,
    REMUX_TARGETS,
    probe_chapters,
    read_log_tail,
    render_name_template,
    run_ffmpeg_step,
    run_merge,
    scan_folder_videos,
    scan_name_candidates,
    select_base_spec,
    select_encode_spec,
    select_h264_spec,
    select_mergeable_paths,
    drift_report,
    review_seams,
    audit_seams,
    review_sources,
    resume_clip_plan,
    transfer_file_with_progress,
    trim_range,
    trim_segments,
    verify_output,
    wait_for_file_ready,
    write_concat_list,
    write_mp4_chapters,
    write_playlist,
)

from merger.constants import (
    APP_VERSION, BASE_DIR, TASKS_PATH, ICON_PATH, FILE_PATTERNS,
    MAX_SAVED_TASKS, CANVAS_RATIO_CHOICES,
)
from merger.utils import (
    skipped_names_text, ratio_label, ratio_spec_from_label,
    extract_chinese_name, format_time, format_clock, parse_clock,
    frames_per_second, format_timecode, timecode_hint, parse_timecode,
    format_size, total_source_size, short_text, task_reason,
    trims_to_csv, parse_trims_csv,
    normalize_path, check_free_space, cleanup_temps, delete_partial_output,
    build_error_text, ERR_FFMPEG_MISSING, ERR_SOURCE_BROKEN,
    ERR_VERIFY_FAILED, ERR_DISK_FULL,
    active_duplicate, RETRYABLE_STATUSES,
)
from merger.models import (
    MergeTask, task_to_dict, task_from_dict,
    task_matches_keyword, task_time_text, in_time_range,
)
from merger.config import (
    DEFAULTS, MODE_CHOICES, PRESET_CHOICES, TRIM_MODE_CHOICES,
    delete_preset, get_presets, load_config, save_config, save_preset,
)
from merger.delete_policy import (
    ACTIVE_STATUSES, DECISION_DELETE, DECISION_KEEP, REASON_PARTIAL,
    decide_source_deletion,
)
from merger.audit import (
    CHANNEL_NONE, CHANNEL_RECYCLE_BIN, record_delete_decision,
    seam_evidence_path,
)
from merger.ui_constants import (
    NAME_TEMPLATE_CHOICES, STATUS_TAG_COLORS,
    REENCODE_MODES, MODE_CODEC, MODE_CODEC_LABEL,
    status_tag as _status_tag,
)

if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


# 排序实现统一放在 merge_core：列表排序与自动分组必须用同一套规则，
# 否则 GUI 里看到的顺序和分组后的拼接顺序会对不上。


def _make_check_indicator_images(
    border: str, inner: str, fill: str, mark: str, size: int = 18
) -> tuple[tk.PhotoImage, tk.PhotoImage]:
    """生成勾选框「未选 / 选中」两张自绘图。

    clam 主题默认选中态在框内画一个叉号，容易被读成「关闭」；这里用图片
    element 替换默认 indicator：未选为空心框，选中为主色块加对勾。
    """
    off = tk.PhotoImage(width=size, height=size)
    for y in range(size):
        for x in range(size):
            edge = x == 0 or y == 0 or x == size - 1 or y == size - 1
            off.put(border if edge else inner, (x, y))
    on = tk.PhotoImage(width=size, height=size)
    for y in range(size):
        for x in range(size):
            on.put(fill, (x, y))
    # 对勾折线：左下 → 折点 → 右上，粗 2px
    seg = [(4, 10), (7, 13), (14, 5)]
    for (x1, y1), (x2, y2) in zip(seg, seg[1:]):
        steps = max(abs(x2 - x1), abs(y2 - y1)) + 1
        for i in range(steps):
            t = i / (steps - 1) if steps > 1 else 0
            x = round(x1 + (x2 - x1) * t)
            y = round(y1 + (y2 - y1) * t)
            for dx in (0, 1):
                for dy in (0, 1):
                    if 0 <= x + dx < size and 0 <= y + dy < size:
                        on.put(mark, (x + dx, y + dy))
    return off, on


# ttk 勾选 indicator element 的全局递增序号（进程内跨窗口/实例唯一）。
_CHECK_EL_COUNTER = 0

# 可改参数的任务状态：尚未被 worker 接手（排队中 / 排队中被暂停）。
EDITABLE_TASK_STATUSES = ("排队中", "已暂停")


class VideoMergerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config = load_config()
        self.paths: list[str] = []
        self.infos: dict[str, MediaInfo | None] = {}
        # 裁剪页独立素材列表（与合并页互不影响）
        self.crop_paths: list[str] = []
        self.crop_infos: dict[str, MediaInfo | None] = {}
        self.probe_errors: dict[str, str] = {}  # 探测失败原因，避免永久显示「探测中」
        self.health: dict[str, HealthReport] = {}  # 素材体检结果（未写完 / 已截断 / 正常）
        # 每个文件上次探测时的 (大小, 修改时间)：内容没变就不用重新探测
        self.probe_signatures: dict[str, tuple[int, float]] = {}
        self.probe_generation = 0
        self.probe_running = False  # 有一轮体检正在跑
        # 本轮体检覆盖、但还没出结果的素材：这些文件没体检完就不允许合并
        self.probe_pending: set[str] = set()
        # P1-1 缩略图：懒加载抽帧，单 worker 串行；关闭时清空队列与图片引用
        self.thumbs_enabled = tk.BooleanVar(value=False)
        self._thumbs: dict[str, "tk.PhotoImage"] = {}
        self._thumb_pending: set[str] = set()
        self._thumb_queue: deque[str] = deque()
        self._thumb_lock = threading.Lock()
        self._thumb_dir: str = ""
        self._thumb_worker_started = False
        self._deferred_action = ""  # 体检完成后自动续跑的操作名
        self._refresh_pending = False  # 列表刷新节流：探测期间合并重绘
        # 列表当前渲染出来的行序：用来判断刷新时能不能只改单元格（保住选中状态）
        self._row_paths: list[str] = []
        # 列表内改名：叠在单元格上的输入框
        self._rename_entry: tk.Widget | None = None
        self._rename_index = -1
        # 改名时旧路径 → 新路径：体检结果回来时按这个表转到新路径上
        self._probe_renames: dict[str, str] = {}
        # 拖动排序状态
        self._drag_press_item = ""
        self._drag_press_y = 0
        self._drag_press_x = 0
        self._drag_active = False
        self._drag_indices: list[int] = []
        self._drag_order: list[int] = []
        self._drag_press_selected = False
        self._range_active = False
        self._band_anchor = (0, 0)
        # 任务队列拖拽区间多选状态
        self._task_press_item = ""
        self._task_anchor = (0, 0)
        self.cancel_event = threading.Event()
        self.busy_widgets: list[tk.Widget] = []
        # 多任务队列状态
        self.tasks: list[MergeTask] = []
        # 队列持久化文件：测试或绿色版可以用环境变量指到别处，避免污染真实队列
        self.tasks_path = Path(os.environ.get("VIDEOMERGER_TASKS") or TASKS_PATH)
        self.task_executor: ThreadPoolExecutor | None = None
        self.queue_running = False
        self.queue_generation = 0
        self.suppress_queue_dialog = False  # 自动分组合并时静默完成，不弹模态框
        self.folder_source = ""  # 最近一次「添加文件夹」的目录名，用于输出命名
        self.auto_named = True  # 输出名是否仍是工具自动生成的（由输出框内容实时推导）

        root.title(f"视频无损合并工具 · FFmpeg · v{APP_VERSION}")
        # 先定尺寸并定位；主窗在 main() 里构建完成后才显示，避免默认位置闪现。
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        win_w = min(1180, max(1040, screen_w - 40))
        win_h = min(860, max(760, screen_h - 80))
        saved_geometry = str(self.config.get("window_geometry", "") or "")
        if self._restore_geometry(saved_geometry, screen_w, screen_h):
            pass
        else:
            root.geometry(f"{win_w}x{win_h}")
            root.update_idletasks()
            self.center_window()
        root.minsize(1040, 760)
        if ICON_PATH.is_file():
            try:
                root.iconbitmap(str(ICON_PATH))
            except tk.TclError:
                pass

        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 15, "bold"))
        style.configure("Hint.TLabel", foreground="#6b7d7c")
        style.configure("Summary.TLabel", font=("Microsoft YaHei UI", 11, "bold"))

        self.ffmpeg_var = tk.StringVar(value=self.config.get("ffmpeg") or find_binary("ffmpeg") or "")
        self.mode_var = tk.StringVar(value=self.config.get("mode", DEFAULTS["mode"]))
        self.crf_var = tk.StringVar(value=str(self.config.get("crf", DEFAULTS["crf"])))
        self.preset_var = tk.StringVar(value=self.config.get("preset", DEFAULTS["preset"]))
        self.output_var = tk.StringVar()
        # 最近一次由工具自动生成的输出名。用户手动改过之后，任何刷新动作都不再覆盖它。
        self._auto_output_value = ""
        # 监听输出框内容变化：只要内容与「最近一次自动生成值」不同，就认定是用户改的。
        # 用变量 trace 而不是按键事件，因为纯按键事件会被方向键之类的无改动操作误触发。
        self.output_var.trace_add("write", self._on_output_var_changed)
        # 默认输出目录：留空 = 跟素材放在同一个文件夹（用户要求的默认行为）。
        # 只有用户明确指定过目录才集中存放。
        default_out_dir = str(self.config.get("output_dir") or "")
        self.output_dir_var = tk.StringVar(value=default_out_dir)
        # 默认不集中存放：合并结果就跟素材放一起（用户明确要的默认行为）
        self.unify_output_var = tk.BooleanVar(value=bool(self.config.get("unify_output", DEFAULTS["unify_output"])))
        self.open_folder_var = tk.BooleanVar(value=bool(self.config.get("open_folder", DEFAULTS["open_folder"])))
        self.ssd_var = tk.BooleanVar(value=bool(self.config.get("ssd_workspace", DEFAULTS["ssd_workspace"])))
        self.ssd_dir_var = tk.StringVar(value=self.config.get("ssd_dir", DEFAULTS["ssd_dir"]))
        self.wait_download_var = tk.BooleanVar(value=bool(self.config.get("wait_download", DEFAULTS["wait_download"])))
        self.deep_probe_var = tk.BooleanVar(value=bool(self.config.get("deep_probe", DEFAULTS["deep_probe"])))
        self.archive_var = tk.BooleanVar(value=bool(self.config.get("archive_output", DEFAULTS["archive_output"])))
        # 合并自检通过后删掉已合并的素材：默认开启，删除走回收站，可恢复
        self.auto_delete_var = tk.BooleanVar(value=bool(self.config.get("auto_delete_sources", DEFAULTS["auto_delete_sources"])))
        # 每个素材的裁剪区间（路径 → (开始秒, 结束秒)），只对本次列表有效
        self.trims: dict[str, tuple[float, float]] = {}
        # 切割精度：copy=无损流复制（快，切点对齐关键帧）；exact=重编码（帧级精确）
        # 默认走精确：用户要的是剪映那种"切在哪一帧就是哪一帧"，无损切割受
        # 关键帧限制，切点会前后漂移到几百毫秒，容易看起来像"帧重复/少一截"。
        trim_mode = str(self.config.get("trim_mode") or DEFAULTS["trim_mode"])
        self.trim_mode_var = tk.StringVar(value=trim_mode if trim_mode in ("copy", "exact") else DEFAULTS["trim_mode"])
        # 统一画面尺寸：横竖混排 / 比例不同的素材等比缩进一个画布并补黑边。
        # 默认开启 —— 直接拼不同尺寸在硬件解码器上会抖、手机也会识别异常。
        self.unify_canvas_var = tk.BooleanVar(value=bool(self.config.get("unify_canvas", DEFAULTS["unify_canvas"])))
        # 画面比例（剪映那套）：auto=适应原始，其余按比例定画布
        self.canvas_ratio = str(self.config.get("canvas_ratio") or DEFAULTS["canvas_ratio"])
        if parse_canvas_ratio(self.canvas_ratio) is None:
            self.canvas_ratio = "auto"
        self.canvas_ratio_var = tk.StringVar(value=ratio_label(self.canvas_ratio))
        self.canvas_ratio_combo: Optional[ttk.Combobox] = None
        # 输出命名模板（空 = 沿用既有自动命名）与自定义后缀
        self.name_template_var = tk.StringVar(value=str(self.config.get("name_template") or ""))
        self.name_suffix_var = tk.StringVar(value=str(self.config.get("name_suffix") or ""))
        # 固定片头/片尾模板（可选）：合并时自动插到每部合集首尾，不参与自动删除
        self.intro_var = tk.StringVar(value=str(self.config.get("intro_path") or ""))
        self.outro_var = tk.StringVar(value=str(self.config.get("outro_path") or ""))
        self.canvas_size_var = tk.StringVar(value="")
        self.output_label_var = tk.StringVar(value="输出文件（MP4）")
        self.merge_btn_var = tk.StringVar(value="开始合并")
        self.run_queue_var = tk.StringVar(value="开始队列")
        concurrency_default = int(self.config.get("concurrency", DEFAULTS["concurrency"]))
        self.concurrency_var = tk.StringVar(value=str(concurrency_default if concurrency_default in (1, 2, 3, 4) else DEFAULTS["concurrency"]))
        self.theme_var = tk.StringVar(value=self.config.get("theme", DEFAULTS["theme"]) if self.config.get("theme", DEFAULTS["theme"]) in ("light", "dark") else DEFAULTS["theme"])
        self.hint_var = tk.StringVar()
        self.probe_hint_var = tk.StringVar()
        self.status_var = tk.StringVar(value="就绪：添加两个或以上视频，按列表顺序合并")
        self.summary_var = tk.StringVar(value="素材汇总：0 个视频 · 总时长 - · 总大小 -")
        self.compare_var = tk.StringVar(value="合并后对比：尚未合并")
        # 首页任务队列关键字过滤（匹配任务名 / 输出文件 / 素材名）
        self.task_filter_var = tk.StringVar()
        self.task_filter_var.trace_add("write", lambda *_: self._refresh_task_rows())
        self.list_signature: tuple[str, ...] = ()

        self._apply_theme()
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 上次的任务队列是长期保存的：启动时恢复，未跑完的标记为「已中断」
        self._load_tasks()
        # 上次如果是被强杀/崩溃结束的，临时文件会留在系统临时目录里白占空间。
        # 启动时顺手清掉属于「已经死掉的进程」的残留。
        self._cleanup_after_id = self.root.after(200, self._cleanup_stale_temp)

    def _cleanup_stale_temp(self) -> None:
        """启动后清掉上次残留的临时文件（属于已结束进程的）。"""
        try:
            extra = [self.ssd_dir_var.get().strip()] if self.ssd_var.get() else []
            removed, freed = cleanup_stale_temp_files(extra)
        except Exception:  # noqa: BLE001 - 清理失败不能影响启动
            return
        if removed:
            self.append_log(
                f"已清理上次残留的临时文件 {removed} 项，释放 {format_size(freed)}。"
            )

    def _apply_theme(self) -> None:
        """切换 ttk 配色（clam 主题下可完整控制），登录偏好即时生效。"""
        dark = self.theme_var.get() == "dark"
        s = ttk.Style()
        if "clam" in s.theme_names():
            s.theme_use("clam")
        if dark:
            # 深色：沿用中性底，主色换成与浅色一致的青绿系（设计 token）
            bg, fg = "#17211f", "#dce6e4"
            field, sel = "#22302e", "#263d3c"
            hint, accent = "#93a6a4", "#35a3a1"
            tree_bg, tree_alt = "#1e2a28", "#233230"
            border = "#384846"
            # 选中态：深色背景配亮字
            sel_bg, sel_fg = "#2f5552", "#ffffff"
            hover = "#2a3a38"
            self._band_fill, self._band_edge = "#263d3c", "#35a3a1"
        else:
            # 设计 token：冷纸底 + 白面板 + 青绿主色（见 design/console/index.html :root）
            bg, fg = "#e9eeed", "#0f2322"
            field, sel = "#ffffff", "#e2efee"
            hint, accent = "#6b7d7c", "#176C6B"
            tree_bg, tree_alt = "#ffffff", "#f1f5f4"
            border = "#d6e0de"
            # 选中态：青绿浅底 + 深青字，避免白底深字不可读
            sel_bg, sel_fg = "#e2efee", "#135C5B"
            hover = "#f1f5f4"
            self._band_fill, self._band_edge = "#e2efee", "#176C6B"
        self.root.configure(bg=bg)
        s.configure(".", background=bg, foreground=fg, fieldbackground=field,
                    troughcolor=field, bordercolor=border, insertcolor=fg)
        s.configure("TFrame", background=bg)
        s.configure("TLabel", background=bg, foreground=fg)
        s.configure("Hint.TLabel", background=bg, foreground=hint)
        s.configure("Title.TLabel", background=bg, foreground=fg,
                    font=("Microsoft YaHei UI", 11, "bold"))
        s.configure("Summary.TLabel", background=bg, foreground=fg,
                    font=("Microsoft YaHei UI", 10, "bold"))
        # clam 主题 TButton 默认 width=-11（固定最小宽），与文本长度无关，导致工具条按钮
        # 恒宽 93px、窄窗口下右端被裁。显式 width=0 让按钮按文本自适应宽度。
        s.configure("TButton", background=field, foreground=fg, bordercolor=border, width=0)
        s.map("TButton", background=[("active", hover), ("disabled", field)])
        s.configure("Accent.TButton", foreground="#ffffff", background=accent)
        s.map("Accent.TButton", background=[("active", "#135C5B"), ("disabled", "#bcd6d5")])
        s.configure("TEntry", fieldbackground=field, foreground=fg, bordercolor=border)
        s.configure("TCombobox", fieldbackground=field, foreground=fg, bordercolor=border)
        # 自绘勾选 indicator：clam 默认选中态画叉号易被误读为关闭。
        # ttk 元素表在进程内跨窗口/实例全局共享，这里用模块级递增计数器
        # 给每次重建分配唯一 element 名（ttk 不允许同名 element 重复创建）；
        # 图片挂到实例上避免被 GC；未选=空心框，选中=主色块+白勾。
        global _CHECK_EL_COUNTER
        _CHECK_EL_COUNTER += 1
        _off, _on = _make_check_indicator_images(border, field, accent, "#ffffff")
        self._check_imgs = (_off, _on)
        _check_el = f"check.ind.{_CHECK_EL_COUNTER}"
        s.element_create(_check_el, "image", _off, ("selected", _on), ("disabled", _off))
        s.layout("TCheckbutton", [
            (_check_el, {"side": "left", "sticky": ""}),
            ("TCheckbutton.padding", {"side": "left", "sticky": "nswe",
             "children": [("TCheckbutton.label", {"sticky": ""})]}),
        ])
        s.configure("TCheckbutton", background=bg, foreground=fg)
        s.configure("TRadiobutton", background=bg, foreground=fg)
        s.configure("TLabelframe", background=bg, foreground=fg)
        s.configure("TLabelframe.Label", background=bg, foreground=fg)
        s.configure("TNotebook", background=bg, bordercolor=border)
        s.configure("TNotebook.Tab", background=field, foreground=fg, bordercolor=border)
        s.map("TNotebook.Tab", background=[("selected", bg)])
        s.configure("Treeview", background=tree_bg, fieldbackground=tree_bg,
                    foreground=fg, rowheight=24, bordercolor=border)
        # 显式指定选中态前景色：clam 主题默认用系统白字，
        # 在浅色选中背景上几乎不可读，这里覆盖为高对比度配色。
        s.map("Treeview",
              background=[("selected", sel_bg)],
              foreground=[("selected", sel_fg)],
              selectbackground=[("selected", sel_bg)],
              selectforeground=[("selected", sel_fg)])
        s.configure("Treeview.Heading", background=field, foreground=fg, bordercolor=border)
        s.map("Treeview.Heading", background=[("active", hover)])
        s.configure("TSeparator", background=border)
        s.configure("Vertical.TScrollbar", background=field, troughcolor=bg, bordercolor=border)
        # 日志文本框不是 ttk 控件，单独配色
        if getattr(self, "log_text", None) is not None:
            self.log_text.configure(bg=field, fg=fg, insertbackground=fg)

    def on_theme_changed(self) -> None:
        self._apply_theme()
        self.config["theme"] = self.theme_var.get()
        save_config(self.config)

    def _restore_geometry(self, geometry: str, screen_w: int, screen_h: int) -> bool:
        """恢复上次的窗口位置/大小；无效或超出屏幕则放弃，回到居中。"""
        match = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geometry.strip())
        if not match:
            return False
        w, h, x, y = map(int, match.groups())
        if w < 640 or h < 480 or x < -w + 100 or y < 0 or x > screen_w - 100 or y > screen_h - 80:
            return False
        try:
            self.root.geometry(geometry.strip())
            return True
        except tk.TclError:
            return False

    def center_window(self) -> None:
        """把主窗口放到屏幕水平 + 垂直中心（以含标题栏的外框为准）。"""
        root = self.root
        root.update_idletasks()
        w, h = root.winfo_width(), root.winfo_height()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        if w < 10 or h < 10:
            w, h = 1180, 860
        # Windows 下 geometry 描述客户区；外框左右各多 8px，标题栏 + 下边框约 39px。
        frame_w, frame_h = w + 16, h + 39
        x = max(0, (sw - frame_w) // 2)
        y = max(0, (sh - frame_h) // 2)
        root.geometry(f"{w}x{h}+{x}+{y}")

    def _center_toplevel(self, win: tk.Toplevel, width: int = None, height: int = None) -> None:
        """把弹窗相对主窗口客户区居中，并补偿标题栏/边框偏移，map 后再校准一次。

        只给宽高、不显式给坐标的 Toplevel 会落在屏幕左上角；统一走这里摆位。
        geometry 的 +x+y 是窗口外框，而 winfo_rootx/rooty 返回客户区，两者差标题栏
        与边框，先按客户区中心摆一次再回退这个差值；窗口未 map 时量不到偏移，
        因此再用 after(20) 校准一次。
        """
        root = self.root
        if width and height:
            win.geometry(f"{width}x{height}")
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w = win.winfo_width() or width or 400
        h = win.winfo_height() or height or 300
        try:
            pw, ph = root.winfo_width(), root.winfo_height()
            px, py = root.winfo_rootx(), root.winfo_rooty()
        except tk.TclError:
            pw, ph, px, py = sw, sh, 0, 0
        if pw <= 1 or ph <= 1:
            pw, ph, px, py = sw, sh, 0, 0
        x, y = px + (pw - w) // 2, py + (ph - h) // 2
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.update_idletasks()
        try:
            dx, dy = win.winfo_rootx() - x, win.winfo_rooty() - y
        except tk.TclError:
            dx = dy = 0
        if dx or dy:
            x, y = x - dx, y - dy
        x = max(0, min(x, max(0, sw - w)))
        y = max(0, min(y, max(0, sh - h)))
        win.geometry(f"{w}x{h}+{x}+{y}")

        def _fine_tune() -> None:
            try:
                if not win.winfo_exists():
                    return
                cx, cy, gm = win.winfo_rootx(), win.winfo_rooty(), win.wm_geometry()
            except tk.TclError:
                return
            tx, ty = px + (pw - w) // 2, py + (ph - h) // 2
            ddx, ddy = cx - tx, cy - ty
            if abs(ddx) <= 2 and abs(ddy) <= 2:
                return
            parts = gm.replace("x", "+").split("+")
            if len(parts) != 4:
                return
            gx, gy = int(parts[2]), int(parts[3])
            win.geometry(f"{w}x{h}+{max(0, gx - ddx)}+{max(0, gy - ddy)}")

        win.after(20, _fine_tune)

    def _build_ui(self) -> None:
        """VSCode 风格：菜单栏 / 工具条 / 工作区 / 状态栏；配置收进设置对话框。"""
        # 配色由 _apply_theme() 统一设置，这里只处理菜单。

        # ---------- 菜单栏（VSCode 风格） ----------
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="文件(F)", menu=file_menu)
        file_menu.add_command(label="添加视频...", command=self.add_files)
        file_menu.add_command(label="添加文件夹...", command=self.add_folder)
        file_menu.add_separator()
        file_menu.add_command(label="片段替换（换掉一段画面）...", command=self.open_replace_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="播放选中视频", command=self.play_selected_videos)
        file_menu.add_separator()
        file_menu.add_command(label="移除（仅列表）", command=self.remove_selected)
        file_menu.add_command(label="删除文件（移到回收站）", command=self.delete_selected_files)
        file_menu.add_command(label="清空列表", command=self.clear_files)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self.on_close)

        edit_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="编辑(E)", menu=edit_menu)
        edit_menu.add_command(label="重命名选中项...", command=self.rename_selected)
        edit_menu.add_command(label="批量规整文件名...", command=self.open_regularize_names)
        edit_menu.add_command(label="片段裁剪...", command=self.open_segment_export)
        edit_menu.add_command(label="封面/截图抽取...", command=self.open_screenshot_export)
        edit_menu.add_command(label="容器转封装...", command=self.open_remux_export)
        edit_menu.add_command(label="导出 GIF...", command=self.open_gif_export)
        edit_menu.add_command(label="导出片段清单 CSV...", command=self.export_trim_csv)
        edit_menu.add_command(label="导入片段清单 CSV...", command=self.import_trim_csv)
        edit_menu.add_command(label="抽取音轨/字幕...", command=self.open_track_extract)
        edit_menu.add_command(label="混流音轨/字幕...", command=self.open_track_mux)
        edit_menu.add_separator()
        edit_menu.add_command(label="↑ 上移", command=lambda: self.move_selected(-1))
        edit_menu.add_command(label="↓ 下移", command=lambda: self.move_selected(1))
        edit_menu.add_separator()
        edit_menu.add_command(label="按文件名排序（升序）", command=self.sort_by_name)
        edit_menu.add_command(label="按修改时间排序（新→旧）", command=self.sort_by_mtime)
        edit_menu.add_separator()
        edit_menu.add_command(label="复制选中文件名", command=self.copy_selected_names)
        edit_menu.add_command(label="播放选中视频", command=self.play_selected_videos)

        view_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="视图(V)", menu=view_menu)
        self.queue_menu_var = tk.BooleanVar(value=True)
        view_menu.add_checkbutton(label="任务队列", variable=self.queue_menu_var, command=self.toggle_task_queue)
        self.log_menu_var = tk.BooleanVar(value=False)
        view_menu.add_checkbutton(label="运行日志", variable=self.log_menu_var, command=self.toggle_log)
        view_menu.add_separator()
        view_menu.add_command(label="历史记录…", command=self.open_history_dialog)
        view_menu.add_command(label="命名预览…", command=self.open_name_preview)

        settings_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="设置(S)", menu=settings_menu)
        settings_menu.add_command(label="偏好设置...", command=self.open_settings)

        help_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="帮助(H)", menu=help_menu)
        help_menu.add_command(label="使用说明", command=self.show_help)

        # ---------- 顶部导航：合并 / 裁剪 两个主页面 ----------
        nav = ttk.Frame(self.root)
        nav.pack(side=tk.TOP, fill=tk.X, padx=(12, 8), pady=(8, 6))
        self.nav_btns: dict[str, ttk.Button] = {}
        for key, text in (("merge", "合并"), ("crop", "片段裁剪")):
            b = ttk.Button(nav, text=text, command=lambda k=key: self._show_page(k))
            b.pack(side=tk.LEFT, padx=(0, 6))
            self.nav_btns[key] = b
        self.current_page = "merge"

        main = ttk.Frame(self.root, padding=(12, 8))
        main.pack(fill=tk.BOTH, expand=True)
        self.merge_page = main
        self.crop_page = ttk.Frame(self.root)
        self.crop_built = False
        main.columnconfigure(0, weight=1)
        for row in (0, 1, 2, 4, 5):
            main.rowconfigure(row, weight=0)
        main.rowconfigure(3, weight=1, minsize=340)

        # ---------- 顶部工具条：所有操作按钮集中在此，工作区只留列表和队列 ----------
        # 行 1：素材列表操作
        bar1 = ttk.Frame(main)
        bar1.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(bar1, text="素材", style="Hint.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        self.add_btn = ttk.Button(bar1, text="添加视频", command=self.add_files)
        self.add_btn.pack(side=tk.LEFT)
        self.add_folder_btn = ttk.Button(bar1, text="添加文件夹", command=self.add_folder)
        self.add_folder_btn.pack(side=tk.LEFT, padx=6)
        self.clear_btn = ttk.Button(bar1, text="清空", command=self.clear_files)
        self.clear_btn.pack(side=tk.LEFT, padx=6)
        ttk.Separator(bar1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        self.sort_name_btn = ttk.Button(bar1, text="文件名排序", command=self.sort_by_name)
        self.sort_name_btn.pack(side=tk.LEFT)
        self._attach_tip(self.sort_name_btn, "按素材文件名文字顺序排列")
        self.sort_time_btn = ttk.Button(bar1, text="时间排序", command=self.sort_by_mtime)
        self.sort_time_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.sort_time_btn, "按文件修改时间排列，新文件在前")
        self.regularize_btn = ttk.Button(bar1, text="按模板重命名", command=self.open_regularize_names)
        self.regularize_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.regularize_btn, "按命名模板批量重命名素材文件；先预览对照表，不改动已合并的成片")
        self.screenshot_btn = ttk.Button(bar1, text="抽帧导出", command=self.open_screenshot_export)
        self.screenshot_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.screenshot_btn, "批量抽取指定时间点的封面/截图，导出到素材所在目录")
        self.remux_btn = ttk.Button(bar1, text="转封装", command=self.open_remux_export)
        self.remux_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.remux_btn, "不重新编码，只把素材换到 MP4 / MKV 等容器封装")
        self.gif_btn = ttk.Button(bar1, text="GIF 导出", command=self.open_gif_export)
        self.gif_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.gif_btn, "把选中片段导出为 GIF 动图")
        self.thumbs_cb = ttk.Checkbutton(
            bar1, text="缩略图", variable=self.thumbs_enabled,
            command=self.toggle_thumbs,
        )
        self.thumbs_cb.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Separator(bar1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        self.recheck_btn = ttk.Button(bar1, text="重新体检", command=lambda: self.start_probe(force=True))
        self.recheck_btn.pack(side=tk.LEFT)
        self._attach_tip(self.recheck_btn, "强制重新探测时长 / 分辨率 / 编码，不沿用本次缓存结果")
        self.skip_bad_btn = ttk.Button(bar1, text="跳过坏文件", command=self.skip_bad_files)
        self.skip_bad_btn.pack(side=tk.LEFT, padx=6)
        self._attach_tip(self.skip_bad_btn, "体检不通过的坏文件不参与合并")
        # 体检状态提示：未完成时明确告诉用户为什么不能合并
        self.probe_hint_label = ttk.Label(bar1, textvariable=self.probe_hint_var, style="Hint.TLabel")
        self.probe_hint_label.pack(side=tk.RIGHT)

        # 行 2：模式 / 输出 / 合并
        bar2 = ttk.Frame(main)
        bar2.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(bar2, text="合并", style="Hint.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        for text, value in (
            ("零损失", "lossless"), ("H264", "h264"), ("H265", "h265"),
            ("AV1", "av1"), ("播放列表", "playlist"),
        ):
            ttk.Radiobutton(
                bar2, text=text, variable=self.mode_var, value=value,
                command=self.update_mode_state,
            ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Separator(bar2, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Label(bar2, textvariable=self.output_label_var).pack(side=tk.LEFT)
        self.output_entry = ttk.Entry(bar2, textvariable=self.output_var, width=26)
        self.output_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 4))
        # 用户一旦亲手改过输出名，就不再被自动生成的默认名覆盖
        self.output_entry.bind("<KeyRelease>", self._on_output_edited)
        self.output_entry.bind("<<Paste>>", self._on_output_edited)
        self.output_entry.bind("<<Cut>>", self._on_output_edited)
        # 右键输出框可以恢复成自动生成的默认名（误改后不至于卡住）
        self.output_menu = tk.Menu(self.root, tearoff=0)
        self.output_menu.add_command(label="恢复默认名称", command=self.reset_output_name)
        self.output_entry.bind("<Button-3>", self.on_output_right_click)
        self.browse_output_btn = ttk.Button(bar2, text="浏览", command=self.choose_output, width=6)
        self.browse_output_btn.pack(side=tk.LEFT)
        ttk.Separator(bar2, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        self.mode_echo_var = tk.StringVar()
        ttk.Label(bar2, textvariable=self.mode_echo_var, style="Hint.TLabel").pack(side=tk.LEFT)
        self.merge_btn = ttk.Button(
            bar2, textvariable=self.merge_btn_var, command=self.start_merge,
            style="Accent.TButton", width=12,
        )
        self.merge_btn.pack(side=tk.LEFT)
        self.autogroup_btn = ttk.Button(
            bar2, text="自动分组合并", command=self.auto_group_merge, width=12,
        )
        self.autogroup_btn.pack(side=tk.LEFT, padx=(6, 0))

        # 行 3：任务控制 / 结果 / 面板
        bar3 = ttk.Frame(main)
        bar3.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(bar3, text="任务", style="Hint.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        self.remove_task_btn = ttk.Button(bar3, text="移除任务", command=self.remove_tasks)
        self.remove_task_btn.pack(side=tk.LEFT)
        self.retry_btn = ttk.Button(bar3, text="重试失败", command=self.retry_failed_tasks, width=9)
        self.retry_btn.pack(side=tk.LEFT)
        self.edit_task_btn = ttk.Button(bar3, text="编辑参数", command=self.edit_selected_task, width=9)
        self.edit_task_btn.pack(side=tk.LEFT)
        self.history_btn = ttk.Button(bar3, text="历史记录", command=self.open_history_dialog, width=9)
        self.history_btn.pack(side=tk.LEFT, padx=(6, 0))
        self.name_preview_btn = ttk.Button(bar3, text="命名预览", command=self.open_name_preview, width=9)
        self.name_preview_btn.pack(side=tk.LEFT, padx=(6, 0))
        self.cancel_btn = ttk.Button(bar3, text="取消", command=self.cancel_merge, state=tk.DISABLED, width=6)
        self.cancel_btn.pack(side=tk.LEFT, padx=6)
        self.pause_task_btn = ttk.Button(bar3, text="暂停", command=self.pause_selected_tasks, width=6)
        self.pause_task_btn.pack(side=tk.LEFT)
        self.resume_task_btn = ttk.Button(bar3, text="继续", command=self.resume_selected_tasks, width=6)
        self.resume_task_btn.pack(side=tk.LEFT, padx=6)
        self.open_output_btn = ttk.Button(bar3, text="打开结果", command=self.open_output_folder, width=9)
        self.open_output_btn.pack(side=tk.LEFT)
        self.log_btn = ttk.Button(bar3, text="日志 ▸", command=self.toggle_log, width=9)
        self.log_btn.pack(side=tk.LEFT, padx=6)
        ttk.Button(bar3, text="设置", command=self.open_settings, width=7).pack(side=tk.RIGHT)

        # ---------- 工作区：左列表 + 右队列 ----------
        workspace = ttk.Frame(main)
        workspace.grid(row=3, column=0, sticky="nsew", pady=(0, 8))
        self.workspace = workspace
        workspace.columnconfigure(0, weight=3, minsize=460)
        workspace.columnconfigure(1, weight=2, minsize=352)
        workspace.rowconfigure(0, weight=1, minsize=300)

        left = ttk.Frame(workspace)
        left.grid(row=0, column=0, sticky="nsew")
        left.rowconfigure(1, weight=1, minsize=180)
        left.columnconfigure(0, weight=1)
        head = ttk.Frame(left)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(head, text="视频列表", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(head, text="  ·  按此顺序拼接", style="Hint.TLabel").pack(side=tk.LEFT)
        self.list_count_label = ttk.Label(head, text="", style="Hint.TLabel")
        self.list_count_label.pack(side=tk.RIGHT)

        tree_frame = ttk.Frame(left)
        tree_frame.grid(row=1, column=0, sticky="nsew")
        tree_frame.rowconfigure(0, weight=1, minsize=180)
        tree_frame.columnconfigure(0, weight=1)
        self.tree_frame = tree_frame  # 行内改名时把输入框叠在这里（Treeview 本身不是容器）
        self.tree = ttk.Treeview(
            tree_frame,
            columns=("thumb", "index", "name", "duration", "size", "filesize", "codec"),
            show="headings", selectmode="extended", height=14,
        )
        # 列宽合计刻意留出余量，避免窄窗口下常驻横向滚动条；文件名列伸缩吸收富余宽度。
        for key, text, width in (
            ("thumb", "", 84),
            ("index", "#", 36),
            ("name", "文件名", 210),
            ("duration", "时长", 68),
            ("size", "分辨率", 74),
            ("filesize", "文件大小", 70),
            ("codec", "编码", 88),
        ):
            self.tree.heading(key, text=text)
            self.tree.column(
                key, width=width, minwidth=36,
                stretch=(key == "name"),
                anchor=tk.W if key == "name" else tk.CENTER,
            )
        scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="播放（默认播放器）", command=self.play_selected_videos)
        self.context_menu.add_command(label="设置裁剪区间…", command=self.trim_selected_video)
        self.context_menu.add_command(label="清除裁剪", command=self.clear_selected_trim)
        self.context_menu.add_command(label="片段裁剪…", command=self.open_segment_export)
        self.context_menu.add_command(label="封面/截图抽取…", command=self.open_screenshot_export)
        self.context_menu.add_command(label="容器转封装…", command=self.open_remux_export)
        self.context_menu.add_command(label="导出 GIF…", command=self.open_gif_export)
        self.context_menu.add_command(label="抽取音轨/字幕…", command=self.open_track_extract)
        self.context_menu.add_command(label="混流音轨/字幕…", command=self.open_track_mux)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="复制文件名", command=self.copy_selected_names)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="重命名（同步改硬盘文件）", command=self.rename_selected)
        self.context_menu.add_command(label="打开所在文件夹", command=self.open_selected_folder)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="移除（仅列表）", command=self.remove_selected)
        self.context_menu.add_command(label="删除文件（移到回收站）", command=self.delete_selected_files)
        self.tree.bind("<Button-3>", self.on_tree_right_click)
        # 双击任意一行 → 用系统默认播放器打开这个视频
        self.tree.bind("<Double-1>", self.on_tree_double_click)
        # F2 → 给选中项改名（改名不再是双击手势，避免和「双击播放」抢）
        self.tree.bind("<F2>", lambda _e: self.rename_selected())
        self.tree.bind("<Delete>", lambda _e: self.delete_selected_files())
        # 拖动行 → 调整拼接顺序
        self.tree.bind("<ButtonPress-1>", self.on_tree_press)
        self.tree.bind("<B1-Motion>", self.on_tree_motion)
        # 裁剪区间改成悬停提示（原来那一列删了，信息不能丢）
        self._trim_tip = None
        self._trim_tip_var = None
        # 通用按钮悬停气泡（区别于裁剪区间专用提示）
        self._btn_tip = None
        self._btn_tip_var = None
        self._btn_tip_after = None
        self.tree.bind("<Motion>", self._on_tree_hover)
        self.tree.bind("<Leave>", lambda _e: self._hide_trim_tip())
        self.tree.bind("<ButtonRelease-1>", self.on_tree_release)
        if DndTk is not None:
            try:
                self.tree.drop_target_register(DND_FILES)
                self.tree.dnd_bind("<<Drop>>", self.on_files_dropped)
            except tk.TclError:
                pass

        summary_box = ttk.Frame(left)
        summary_box.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(summary_box, textvariable=self.summary_var, style="Summary.TLabel").pack(anchor=tk.W)
        ttk.Label(summary_box, textvariable=self.compare_var, wraplength=560, justify=tk.LEFT).pack(
            anchor=tk.W, pady=(3, 0)
        )

        right = ttk.Frame(workspace)
        right.grid(row=0, column=1, sticky="nesw", padx=(10, 0))
        self.right_panel = right
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1, minsize=140)  # 队列撑满右栏，消除下方空白
        qhead = ttk.Frame(right)
        qhead.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(qhead, text="任务队列", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(qhead, text="  ·  多批次并行", style="Hint.TLabel").pack(side=tk.LEFT)
        ttk.Label(qhead, text="搜索", style="Hint.TLabel").pack(side=tk.RIGHT, padx=(6, 2))
        ttk.Entry(qhead, textvariable=self.task_filter_var, width=14).pack(side=tk.RIGHT)

        queue_row = ttk.Frame(right)
        queue_row.grid(row=1, column=0, sticky="nsew")
        queue_row.rowconfigure(0, weight=1, minsize=140)
        queue_row.columnconfigure(0, weight=1)
        self.task_tree = ttk.Treeview(
            queue_row,
            columns=("id", "name", "status", "progress"),
            show="headings", selectmode="extended", height=7,
        )
        for key, text, width in (
            ("id", "#", 34), ("name", "任务", 190),
            ("status", "状态", 92), ("progress", "进度", 50),
        ):
            self.task_tree.heading(key, text=text)
            self.task_tree.column(key, width=width, anchor=tk.W if key == "name" else tk.CENTER)
        for tag, color in STATUS_TAG_COLORS.items():
            self.task_tree.tag_configure(tag, foreground=color)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        # 双击任务 → 直接播放合并结果
        self.task_tree.bind("<Double-1>", self.on_task_double_click)
        # 按住上下拖动 → 区间多选（和素材列表同一套手势）
        self.task_tree.bind("<ButtonPress-1>", self.on_task_press)
        self.task_tree.bind("<B1-Motion>", self.on_task_motion)
        self.task_tree.bind("<ButtonRelease-1>", self.on_task_release)
        self.task_tree.bind("<Leave>", lambda _e: self._hide_trim_tip())
        # 工具条上的「取消选中」按钮已移除，改为在任务队列里右键操作
        self.task_context_menu = tk.Menu(self.root, tearoff=0)
        self.task_context_menu.add_command(label="播放结果", command=self.on_task_double_click_open)
        self.task_context_menu.add_command(label="打开所在文件夹", command=self.open_task_folder)
        self.task_context_menu.add_separator()
        self.task_context_menu.add_command(label="暂停", command=self.pause_selected_tasks)
        self.task_context_menu.add_command(label="继续", command=self.resume_selected_tasks)
        self.task_context_menu.add_command(label="取消任务", command=self.cancel_selected_tasks)
        self.task_context_menu.add_command(label="重试/重新执行", command=self.retry_failed_tasks)
        self.task_context_menu.add_separator()
        self.task_context_menu.add_command(label="设置输出文件…", command=self.set_task_output)
        self.task_context_menu.add_command(label="移除任务", command=self.remove_tasks)
        self.task_tree.bind("<Button-3>", self.on_task_right_click)
        task_scroll = ttk.Scrollbar(queue_row, orient=tk.VERTICAL, command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=task_scroll.set)
        task_scroll.grid(row=0, column=1, sticky="ns")

        # 提示文案已收进「帮助 → 使用说明」，队列区保持干净。
        # hint_var 仍保留供内部状态更新，界面不再常驻显示。

        # ---------- 状态栏：只留状态文案。每任务的进度已经在任务队列的
        # 「进度」列里展示，底部再放一条整体进度条在并行任务时只会在各任务
        # 之间来回跳动，不带来额外信息，因此去掉。
        statusbar = ttk.Frame(main)
        statusbar.grid(row=4, column=0, sticky="ew")
        self.status_label = ttk.Label(statusbar, textvariable=self.status_var, anchor=tk.W)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # ---------- 日志（折叠） ----------
        self.log_body = ttk.Frame(main)
        self.log_visible = False
        self.log_text = scrolledtext.ScrolledText(self.log_body, height=6, wrap=tk.WORD, font=("Consolas", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self._apply_theme()  # 日志控件创建后再刷一次配色

        self._build_settings_dialog()
        # 注意：必须在设置对话框创建之后再收集，browse_ffmpeg_btn 等控件在那里创建。
        self.busy_widgets = [
            self.add_btn, self.add_folder_btn, self.clear_btn,
            self.sort_name_btn, self.sort_time_btn,
            self.merge_btn, self.browse_output_btn, self.browse_ffmpeg_btn,
            self.browse_ssd_btn, self.browse_out_dir_btn,
            self.autogroup_btn, self.recheck_btn, self.skip_bad_btn,
        ]
        self.update_mode_state()
        self.append_log(f"FFmpeg: {self.ffmpeg_var.get() or '未找到，请手动选择'}")
        self.append_log("已就绪。")

    def _build_settings_dialog(self) -> None:
        """一次性配置项收进独立对话框，主界面不再展示。"""
        win = tk.Toplevel(self.root)
        win.title("设置")
        win.withdraw()
        win.transient(self.root)
        win.resizable(False, True)
        win.geometry("560x720")
        self.settings_win = win

        nb = ttk.Notebook(win)
        nb.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)

        # 常规页五组内容较长，包一层 Canvas 滚动区，避免在默认窗口高度下被裁掉。
        p1_host = ttk.Frame(nb)
        nb.add(p1_host, text="常规")
        _p1_canvas = tk.Canvas(p1_host, highlightthickness=0)
        _p1_sb = ttk.Scrollbar(p1_host, orient="vertical", command=_p1_canvas.yview)
        _p1_canvas.configure(yscrollcommand=_p1_sb.set)
        _p1_sb.pack(side=tk.RIGHT, fill=tk.Y)
        _p1_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        p1 = ttk.Frame(_p1_canvas, padding=10)
        _p1_win = _p1_canvas.create_window((0, 0), window=p1, anchor="nw")
        p1.bind("<Configure>",
                lambda e: _p1_canvas.configure(scrollregion=_p1_canvas.bbox("all")))
        _p1_canvas.bind("<Configure>",
                        lambda e: _p1_canvas.itemconfigure(_p1_win, width=e.width))

        def _p1_wheel(e: tk.Event) -> None:
            _p1_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

        _p1_canvas.bind("<Enter>",
                        lambda e: _p1_canvas.bind_all("<MouseWheel>", _p1_wheel))
        _p1_canvas.bind("<Leave>",
                        lambda e: _p1_canvas.unbind_all("<MouseWheel>"))

        def _group(title: str) -> ttk.LabelFrame:
            box = ttk.LabelFrame(p1, text=title, padding=(10, 8))
            box.pack(fill=tk.X, pady=(0, 10))
            box.columnconfigure(1, weight=1)
            return box

        # ---- 路径 ----
        g_path = _group("路径")
        ttk.Label(g_path, text="FFmpeg：").grid(row=0, column=0, sticky="w", pady=4)
        self.ffmpeg_entry = ttk.Entry(g_path, textvariable=self.ffmpeg_var, width=46)
        self.ffmpeg_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        self.browse_ffmpeg_btn = ttk.Button(g_path, text="浏览", command=self.choose_ffmpeg, width=7)
        self.browse_ffmpeg_btn.grid(row=0, column=2, pady=4)
        ttk.Label(g_path, text="默认存储目录：").grid(row=1, column=0, sticky="w", pady=4)
        self.output_dir_entry = ttk.Entry(g_path, textvariable=self.output_dir_var, width=46)
        self.output_dir_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        self.browse_out_dir_btn = ttk.Button(g_path, text="浏览", command=self.choose_output_dir, width=7)
        self.browse_out_dir_btn.grid(row=1, column=2, pady=4)
        ttk.Button(
            g_path, text="跟随素材", command=self.follow_sources_dir, width=9,
        ).grid(row=1, column=3, padx=(4, 0), pady=4)
        ttk.Checkbutton(
            g_path,
            text="统一输出到上面这个目录（不勾选 = 输出跟素材放在同一文件夹）",
            variable=self.unify_output_var,
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(0, 2))

        # ---- 输出行为 ----
        g_out = _group("输出行为")
        ttk.Checkbutton(
            g_out, text="完成后打开并选中输出文件", variable=self.open_folder_var,
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=2)
        ttk.Checkbutton(
            g_out, text="素材未下载完时自动等待就绪", variable=self.wait_download_var,
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Label(
            g_out, text="开启后，检测到文件仍在写入会等待其完成再体检；未写完的文件会被标记出来。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Label(g_out, text="界面主题：").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.theme_combo = ttk.Combobox(
            g_out, textvariable=self.theme_var, width=14, state="readonly",
            values=["light", "dark"],
        )
        self.theme_combo.grid(row=3, column=1, sticky="w", padx=6, pady=(8, 0))
        self.theme_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_theme_changed())
        ttk.Checkbutton(
            g_out, text="合并自检通过后，自动删除已合并的素材", variable=self.auto_delete_var,
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(10, 0))
        ttk.Label(
            g_out,
            text="只有「输出自检通过」才会删；删除是移到回收站，仍可还原。"
                 "自检异常或失败时一律不删，素材原样保留。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, 0))

        # ---- 画质与画面 ----
        g_q = _group("画质与画面")
        ttk.Label(g_q, text="裁剪精度：").grid(row=0, column=0, sticky="w", pady=4)
        self.trim_mode_box = ttk.Frame(g_q)
        self.trim_mode_box.grid(row=0, column=1, columnspan=2, sticky="w", pady=4)
        ttk.Radiobutton(
            self.trim_mode_box, text="无损切割", variable=self.trim_mode_var, value="copy",
        ).pack(side=tk.LEFT)
        ttk.Radiobutton(
            self.trim_mode_box, text="精确到帧（重编码）", variable=self.trim_mode_var, value="exact",
        ).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Label(
            g_q,
            text="列表里设置了裁剪区间的素材按这里的方式截取："
                 "无损切割几乎不耗时、画质零损失，但切点只能落在关键帧上；"
                 "精确到帧会把这一段重新编码，切点准确。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
        ttk.Checkbutton(
            g_q,
            text="统一画面尺寸：横竖混排时等比缩放并补黑边",
            variable=self.unify_canvas_var,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(
            g_q,
            text="开启后，尺寸/宽高比不一致的素材会被等比缩进同一个画布（按面积"
                 "多数的那一边定横竖），四周补黑边，画面不裁切、不变形；"
                 "只有这些不合规的片段需要重编码，同尺寸的片段仍然零损失直拼。"
                 "全部素材尺寸一致时不产生任何重编码。",
            style="Hint.TLabel", wraplength=380, justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, 0))
        ratio_row = ttk.Frame(g_q)
        ratio_row.grid(row=4, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(ratio_row, text="画面比例：").pack(side=tk.LEFT)
        self.canvas_ratio_combo = ttk.Combobox(
            ratio_row, textvariable=self.canvas_ratio_var, width=18,
            state="readonly", values=[label for label, _ in CANVAS_RATIO_CHOICES],
        )
        self.canvas_ratio_combo.pack(side=tk.LEFT)
        self.canvas_ratio_combo.bind("<<ComboboxSelected>>", self.on_canvas_ratio_changed)
        ttk.Label(
            g_q,
            text="剪映那套比例：选 16:9 / 9:16 / 2.35:1 等之后，成片尺寸就固定按"
                 "这个比例算（取素材里最大的短边当基准，等比缩进并补黑边），"
                 "不再被最宽的那一段带跑。选「自定义…」可填 1920x1080 或 21:9。"
                 "「适应（原始）」= 跟着素材走。",
            style="Hint.TLabel", wraplength=380, justify=tk.LEFT,
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(2, 0))

        # ---- 命名 ----
        g_name = _group("命名")
        ttk.Label(g_name, text="命名模板：").grid(row=0, column=0, sticky="w", pady=(4, 0))
        self.name_template_combo = ttk.Combobox(
            g_name, state="readonly", width=18,
            values=[label for label, _ in NAME_TEMPLATE_CHOICES],
        )
        self.name_template_combo.grid(row=0, column=1, sticky="w", padx=6, pady=(4, 0))
        self.name_template_combo.set(self._name_template_label())
        self.name_template_combo.bind(
            "<<ComboboxSelected>>", self.on_name_template_selected
        )
        ttk.Label(g_name, text="名称后缀：").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.name_suffix_entry = ttk.Entry(
            g_name, textvariable=self.name_suffix_var, width=18
        )
        self.name_suffix_entry.grid(row=1, column=1, sticky="w", padx=6, pady=(6, 0))
        ttk.Label(
            g_name,
            text="后缀只在模板里选了「剧名_后缀」时使用；模板留空则沿用原来的自动命名。"
                 "占位符：{name} 剧名、{range} 集数范围、{index} 批次序号、{date} 日期。",
            style="Hint.TLabel", wraplength=380, justify=tk.LEFT,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 0))

        # 出片参数预设：把一组模式/精度/画布/命名/删源整体存为命名预设，一键套用。
        preset_row = ttk.Frame(g_name)
        preset_row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(12, 0))
        ttk.Label(preset_row, text="参数预设：").pack(side=tk.LEFT)
        self.preset_combo = ttk.Combobox(preset_row, state="readonly", width=16)
        self.preset_combo.pack(side=tk.LEFT, padx=6)
        ttk.Button(preset_row, text="套用", width=6,
                   command=self._apply_selected_preset).pack(side=tk.LEFT)
        ttk.Button(preset_row, text="存为", width=6,
                   command=self._save_current_preset).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(preset_row, text="删除", width=6,
                   command=self._delete_selected_preset).pack(side=tk.LEFT, padx=(6, 0))
        self._refresh_preset_combo()

        # ---- 片头片尾 ----
        g_intro = _group("片头片尾")
        ttk.Label(g_intro, text="片头：").grid(row=0, column=0, sticky="w", pady=4)
        self.intro_entry = ttk.Entry(g_intro, textvariable=self.intro_var, width=46)
        self.intro_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(g_intro, text="浏览", command=self.choose_intro, width=7).grid(
            row=0, column=2, pady=4)
        ttk.Label(g_intro, text="片尾：").grid(row=1, column=0, sticky="w", pady=6)
        self.outro_entry = ttk.Entry(g_intro, textvariable=self.outro_var, width=46)
        self.outro_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        ttk.Button(g_intro, text="浏览", command=self.choose_outro, width=7).grid(
            row=1, column=2, pady=6)
        ttk.Label(
            g_intro,
            text="选填：合并时自动把片头插到最前、片尾插到最后；这两段模板不会被自动删除。",
            style="Hint.TLabel", wraplength=380, justify=tk.LEFT,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 0))

        p2 = ttk.Frame(nb, padding=10)
        nb.add(p2, text="编码")
        self.h264_box = ttk.LabelFrame(p2, text="H264 重编码参数", padding=8)
        self.h264_box.pack(fill=tk.X)
        crf_row = ttk.Frame(self.h264_box)
        crf_row.pack(fill=tk.X)
        ttk.Label(crf_row, text="画质 CRF：").pack(side=tk.LEFT)
        self.crf_combo = ttk.Combobox(
            crf_row, textvariable=self.crf_var, width=16, state="readonly",
            values=["0（数学无损）", "12（极高）", "16（近无损，推荐）", "18（高质量）", "23（标准）"],
        )
        self.crf_combo.pack(side=tk.LEFT)
        preset_row = ttk.Frame(self.h264_box)
        preset_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(preset_row, text="编码预设：").pack(side=tk.LEFT)
        self.preset_combo = ttk.Combobox(
            preset_row, textvariable=self.preset_var, width=16, state="readonly",
            values=["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"],
        )
        self.preset_combo.pack(side=tk.LEFT)
        ttk.Label(
            self.h264_box,
            text="关键帧间隔固定 1 秒，并在每个拼接点强制插入关键帧。仅在 H264 模式下生效。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(8, 0))

        p3 = ttk.Frame(nb, padding=10)
        nb.add(p3, text="性能")
        ttk.Label(p3, text="并发数：").grid(row=0, column=0, sticky="w", pady=4)
        self.concurrency_combo = ttk.Combobox(
            p3, textvariable=self.concurrency_var, width=8, state="readonly",
            values=["1", "2", "3", "4"],
        )
        self.concurrency_combo.grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(p3, text="同时运行的合并任务数，1-4 可调。", style="Hint.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w"
        )
        self.ssd_check = ttk.Checkbutton(
            p3, text="先复制到 SSD 工作区再合并（机械盘素材提速）",
            variable=self.ssd_var, command=self.on_ssd_toggle,
        )
        self.ssd_check.grid(row=2, column=0, columnspan=3, sticky="w", pady=(16, 0))
        self.ssd_row = ttk.Frame(p3)
        self.ssd_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(self.ssd_row, text="工作区：").pack(side=tk.LEFT)
        self.ssd_entry = ttk.Entry(self.ssd_row, textvariable=self.ssd_dir_var)
        self.ssd_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6))
        self.browse_ssd_btn = ttk.Button(self.ssd_row, text="浏览", command=self.choose_ssd_dir, width=7)
        self.browse_ssd_btn.pack(side=tk.LEFT)

        ttk.Separator(p3, orient=tk.HORIZONTAL).grid(row=4, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        ttk.Checkbutton(
            p3, text="输出按批次归档到独立子目录", variable=self.archive_var,
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(12, 0))
        ttk.Label(
            p3, text="开启后每次合并输出到「输出目录/日期_批次」子目录，避免多个文件混在一起。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(2, 0))
        self.deep_probe_cb = ttk.Checkbutton(
            p3, text="深度体检：逐包校验文件完整性（结果更稳但更慢）",
            variable=self.deep_probe_var,
        )
        self.deep_probe_cb.grid(row=8, column=0, columnspan=3, sticky="w", pady=(12, 0))
        ttk.Label(
            p3, text="合并前会自动检查目标盘可用空间，不足时提前拦截而不是合并到一半失败。",
            style="Hint.TLabel", wraplength=360, justify=tk.LEFT,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))

        btn_row = ttk.Frame(win)
        btn_row.pack(fill=tk.X, padx=12, pady=(0, 10))
        ttk.Button(btn_row, text="关闭", command=self.close_settings, width=10).pack(side=tk.RIGHT)
        win.protocol("WM_DELETE_WINDOW", self.close_settings)

    def open_settings(self) -> None:
        win = self.settings_win
        win.deiconify()
        self._center_toplevel(win)
        win.lift()
        try:
            win.grab_set()
        except tk.TclError:
            pass

    def _name_template_label(self) -> str:
        """当前模板串对应的界面标签（找不到预设时回退自动项）。"""
        token = self.name_template_var.get()
        for label, candidate in NAME_TEMPLATE_CHOICES:
            if candidate == token:
                return label
        return NAME_TEMPLATE_CHOICES[0][0]

    def on_name_template_selected(self, _event=None) -> None:
        """模板下拉选中：把界面标签映射回模板串落进变量。"""
        label = self.name_template_combo.get()
        for candidate_label, token in NAME_TEMPLATE_CHOICES:
            if candidate_label == label:
                self.name_template_var.set(token)
                return

    def on_canvas_ratio_changed(self, _event=None) -> None:
        """画面比例下拉框变了：选了「自定义…」就问一句尺寸，其余直接生效。"""
        label = self.canvas_ratio_var.get()
        spec = ratio_spec_from_label(label)
        if spec == "custom":
            text = simpledialog.askstring(
                "画面比例",
                "输入宽x高（如 1920x1080），或比例（如 21:9）：",
                parent=self.settings_win or self.root,
            )
            if not text:
                self.canvas_ratio_var.set(ratio_label(self.canvas_ratio))
                return
            candidate = "custom:" + text.strip().replace("×", "x").replace("：", ":")
            if parse_canvas_ratio(candidate) is None:
                messagebox.showwarning(
                    "画面比例",
                    f"看不懂「{text}」。\n请输入 1920x1080 这样的尺寸，或 21:9 这样的比例。",
                    parent=self.settings_win or self.root,
                )
                self.canvas_ratio_var.set(ratio_label(self.canvas_ratio))
                return
            self.canvas_ratio = candidate
        else:
            self.canvas_ratio = spec
        self.canvas_ratio_var.set(ratio_label(self.canvas_ratio))
        self.config["canvas_ratio"] = self.canvas_ratio
        save_config(self.config)

    def close_settings(self) -> None:
        try:
            self.settings_win.grab_release()
        except tk.TclError:
            pass
        # 设置一关就落盘：自动删素材这类开关不该等到退出才生效
        self.config["auto_delete_sources"] = self.auto_delete_var.get()
        self.config["trim_mode"] = self.trim_mode_var.get()
        self.config["unify_canvas"] = self.unify_canvas_var.get()
        self.config["canvas_ratio"] = self.canvas_ratio
        self.config["name_template"] = self.name_template_var.get()
        self.config["name_suffix"] = self.name_suffix_var.get().strip()
        self.config["intro_path"] = self.intro_var.get().strip()
        self.config["outro_path"] = self.outro_var.get().strip()
        try:
            self.config["concurrency"] = self._concurrency()
        except Exception:  # noqa: BLE001
            pass
        save_config(self.config)
        self.settings_win.withdraw()

    # ------------------------------------------------------------ 参数预设

    def _refresh_preset_combo(self) -> None:
        """刷新预设下拉；空集合时清空选中。"""
        names = list(get_presets(self.config).keys())
        self.preset_combo["values"] = names
        if names:
            self.preset_combo.set(names[0])
        else:
            self.preset_combo.set("")

    def _current_preset_snapshot(self) -> dict:
        """把当前出片参数收敛成可进预设的快照（环境类参数不纳入）。"""
        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            crf = int(crf_text)
        except ValueError:
            crf = DEFAULTS.get("crf", 18)
        return {
            "mode": self.mode_var.get(),
            "crf": crf,
            "preset": self.preset_var.get(),
            "trim_mode": self.trim_mode_var.get(),
            "unify_canvas": bool(self.unify_canvas_var.get()),
            "canvas_ratio": self.canvas_ratio,
            "name_template": self.name_template_var.get(),
            "name_suffix": self.name_suffix_var.get().strip(),
            "auto_delete_sources": bool(self.auto_delete_var.get()),
        }

    def _selected_preset_name(self) -> str:
        return (self.preset_combo.get() or "").strip()

    def _apply_selected_preset(self) -> None:
        """把选中的预设回填到各出片变量并刷新界面状态。"""
        name = self._selected_preset_name()
        preset = get_presets(self.config).get(name)
        if not preset:
            messagebox.showinfo(
                "参数预设", "还没有可套用的预设。",
                parent=self.settings_win or self.root,
            )
            return
        if "mode" in preset:
            self.mode_var.set(preset["mode"])
        if "crf" in preset:
            self.crf_var.set(str(preset["crf"]))
        if "preset" in preset:
            self.preset_var.set(preset["preset"])
        if "trim_mode" in preset:
            self.trim_mode_var.set(preset["trim_mode"])
        if "unify_canvas" in preset:
            self.unify_canvas_var.set(bool(preset["unify_canvas"]))
        if "canvas_ratio" in preset:
            self.canvas_ratio = preset["canvas_ratio"]
            self.canvas_ratio_var.set(ratio_label(self.canvas_ratio))
        if "name_template" in preset:
            self.name_template_var.set(preset["name_template"])
        if "name_suffix" in preset:
            self.name_suffix_var.set(preset["name_suffix"])
        if "auto_delete_sources" in preset:
            self.auto_delete_var.set(bool(preset["auto_delete_sources"]))
        self.update_mode_state()
        messagebox.showinfo(
            "参数预设", f"已套用「{name}」。",
            parent=self.settings_win or self.root,
        )

    def _save_current_preset(self) -> None:
        """把当前出片参数存为命名预设；同名需确认覆盖。"""
        name = simpledialog.askstring(
            "参数预设", "预设名称：", parent=self.settings_win or self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in get_presets(self.config) and not messagebox.askyesno(
            "参数预设", f"已存在「{name}」，覆盖？",
            parent=self.settings_win or self.root,
        ):
            return
        save_preset(self.config, name, self._current_preset_snapshot())
        save_config(self.config)
        self._refresh_preset_combo()
        self.preset_combo.set(name)

    def _delete_selected_preset(self) -> None:
        """删除当前选中的预设。"""
        name = self._selected_preset_name()
        if not name:
            return
        if not messagebox.askyesno(
            "参数预设", f"删除预设「{name}」？",
            parent=self.settings_win or self.root,
        ):
            return
        delete_preset(self.config, name)
        save_config(self.config)
        self._refresh_preset_combo()

    def show_help(self) -> None:
        messagebox.showinfo(
            "使用说明",
            "1. 添加视频或文件夹，列表顺序就是拼接顺序。\n"
            "   · 新加入的素材会自动按文件名升序排好（1 → 2 → 10），不用手动排；\n"
            "   · 「添加文件夹」只扫一级目录，只收同名同剧的多个文件；孤立文件不进列表、不体检，"
            "需要时用「添加视频」或拖拽单独加；\n"
            "   · 按住行拖动就能调整顺序（多选可整块拖）；\n"
            "   · 双击任意一行 = 用系统默认播放器播放；F2 或右键「重命名」改名（硬盘上的文件一起改）。\n"
            "2. 删除素材：选中一个或多个，按 Delete 或右键「删除文件（移到回收站）」，"
            "单个、批量都行；只想从列表里拿掉、不删硬盘文件就用「移除（仅列表）」。\n"
            "3. 时间裁剪：选中一个素材，右键「设置裁剪区间…」填开始/结束时间"
            "（剪映风格时间码 时:分:秒:帧，例如 00:01:53:03；也支持 1:30、90），"
            "这段只取区间内的画面参与合并；"
            "每个素材单独设置；设过的素材文件名前会多一个 ✂ 标记，"
            "鼠标悬停就能看到具体区间，右键「清除裁剪」恢复整段。"
            "切割精度在设置里选：无损切割（快、画质零损失，切点对齐关键帧，"
            "切口可能差几十到几百毫秒）或精确到帧（重新编码这一段，切点严格按时间）。"
            "素材原文件不会被改动。\n"
            "4. 片段替换：菜单「文件 → 片段替换…」，选原视频、要插进去的片段、"
            "以及被替换掉的起止时间（时:分:秒:帧，可精确到帧），工具会自动拼成"
            "「原片前面 + 替换片段 + 原片后面」输出新视频，原片不动。"
            "切割精度默认「精确」（切口帧级准确，接缝处不会有多余重复帧、后面不会少一截）；"
            "选「快速」时切点对齐关键帧，接缝处可能多出几帧，日志和完成提示会写明偏了多少。\n"
            "5. 选择模式：零损失（画质优先）、H264 重编码（拖动更稳）、播放列表（秒级）。\n"
            "6. 输出文件名会自动取中文名，也可自行修改。\n"
            "7. 「开始合并」= 把当前列表打包成任务、直接入队并立刻开跑；"
            "任务在后台并行执行，界面不锁，可以接着添加下一批素材。"
            "每次合并默认输出到素材所在文件夹，也可以在任务右键「设置输出文件…」单独指定。\n"
            "8. 任务队列长期保存，关掉工具再打开还在。选中任务可以「暂停 / 继续 / 取消」，"
            "暂停是真的把 FFmpeg 挂起（不占 CPU、不写盘），继续后从原位置接着跑；"
            "双击任务 = 播放合并结果。已完成 / 失败 / 取消的任务会自动收进「历史记录」"
            "（工具栏按钮或「视图 → 历史记录」），不占首页列表；在那里可以播放结果、"
            "打开所在文件夹、重新执行、移除记录或清空历史。\n"
            "9. 设置里可以打开「合并自检通过后自动删除已合并的素材」："
            "只有自检确认输出没问题才删，删除走回收站，仍可还原；"
            "做过时间裁剪或片段替换的任务不自动删素材（素材里还有没用到的画面）。\n"
            "10. FFmpeg 路径、默认目录、并发数等一次性设置，在「设置」里调整。",
        )

    def toggle_task_queue(self) -> None:
        if self.queue_menu_var.get():
            self.right_panel.grid(row=0, column=1, sticky="nesw", padx=(10, 0))
            self.workspace.columnconfigure(1, weight=2, minsize=352)
        else:
            self.right_panel.grid_forget()
            self.workspace.columnconfigure(1, weight=0, minsize=0)
        self.root.update_idletasks()

    def _ensure_list_height(self) -> None:
        """展开面板后若列表被挤到 8 行以下，自动增高窗口保住可视区域。

        用户折叠面板是为了看设置，不该以牺牲列表可读性为代价。窗口增高
        后仍受屏幕限制，因此只在必要时追加高度，且不超过工作区高度。
        """
        self.root.update_idletasks()
        min_list = 8 * 22 + 30  # 8 行 + 表头余量
        deficit = min_list - self.tree.winfo_height()
        if deficit > 0:
            screen_h = self.root.winfo_screenheight()
            work_h = screen_h - 80  # 预留任务栏与标题栏
            target = min(self.root.winfo_height() + deficit + 16, work_h)
            if target > self.root.winfo_height():
                self.root.geometry(
                    f"{self.root.winfo_width()}x{target}"
                    f"+{self.root.winfo_x()}+{self.root.winfo_y()}"
                )
                self.root.update_idletasks()

    def toggle_log(self) -> None:
        """展开/收起运行日志区。"""
        self.log_visible = not self.log_visible
        self.log_menu_var.set(self.log_visible)
        if self.log_visible:
            self.log_body.grid(row=5, column=0, sticky="nsew", pady=(6, 0))
            self.log_btn.configure(text="日志 ▾")
            self._ensure_list_height()
        else:
            self.log_body.grid_forget()
            self.log_btn.configure(text="日志 ▸")

    def append_log(self, text: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, text.rstrip() + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def update_mode_state(self) -> None:
        mode = self.mode_var.get()
        is_reencode = mode in REENCODE_MODES
        is_playlist = mode == "playlist"
        busy = getattr(self, "busy", False) and not getattr(self, "queue_running", False)
        active = tk.DISABLED if busy else tk.NORMAL

        self.crf_combo.configure(state=tk.NORMAL if is_reencode and not busy else tk.DISABLED)
        self.preset_combo.configure(state=tk.NORMAL if is_reencode and not busy else tk.DISABLED)
        # 重编码参数在设置对话框的「编码」页内显隐，与其他页互不影响。
        if is_reencode:
            if not self.h264_box.winfo_manager():
                self.h264_box.pack(fill=tk.X)
        elif self.h264_box.winfo_manager():
            self.h264_box.pack_forget()
        ssd_state = active if not is_playlist else tk.DISABLED
        self.ssd_check.configure(state=ssd_state)
        self.ssd_entry.configure(state=ssd_state)
        self.browse_ssd_btn.configure(state=ssd_state)

        self.output_label_var.set("播放列表文件（.m3u）" if is_playlist else "输出文件（MP4）")
        self.merge_btn_var.set("生成播放列表" if is_playlist else "开始合并")
        echo_map = {
            "lossless": "当前：零损失 · 不重编码，最快",
            "h264": "当前：H264 · 兼容性好",
            "h265": "当前：H265 · 体积更小",
            "av1": "当前：AV1 · 更小但更慢",
            "playlist": "当前：播放列表 · 仅生成引用清单",
        }
        self.mode_echo_var.set(echo_map.get(mode, ""))
        if self.paths and not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())

        if is_playlist:
            self.hint_var.set(
                "播放列表：只写文本清单引用原视频，零复制、秒级完成。\n"
                "注意：它只是按顺序打开多个文件，不能在一个进度条上拖动。\n"
                "要得到可拖动进度的单个 MP4，请用「零损失拼接」或「H264 重编码」。"
            )
        else:
            self.hint_var.set(
                "零损失模式：按多数派编码为基准，合规片段原码流直接复制，\n"
                "不合规片段才单独重编码。输出是单个 MP4，可在进度条自由拖动。\n"
                "勾选 SSD 工作区可提速；把输出也放到 SSD 盘时最快。"
            )

    def on_ssd_toggle(self) -> None:
        # 勾选 SSD 工作区时，若输出仍是默认名，自动改到 SSD 盘符，
        # 这样合并结果直接留在高速盘，无需再搬回机械盘（真正的提速）。
        if self.ssd_var.get() and not getattr(self, "busy", False):
            ssd_dir = self.ssd_dir_var.get().strip()
            drive = Path(ssd_dir).drive if ssd_dir else ""
            current = self.output_var.get().strip()
            if drive and current and not self.output_path_is_custom():
                candidate = str(Path(drive + os.sep) / Path(current).name)
                if candidate != current:
                    self.set_output_path(candidate)
                    self.append_log(
                        f"已把默认输出切换到 {drive} 盘：合并结果直接留在 SSD，"
                        "无需搬回机械盘，速度最快。"
                    )
        self.update_mode_state()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        # 队列在后台跑的时候不禁用界面：用户要接着加素材、排下一批、改任务输出。
        # 只有「单任务独占」的情形才锁主界面（现在已不常用，留作兼容）。
        lock = busy and not self.queue_running
        for widget in self.busy_widgets:
            widget.configure(state=tk.DISABLED if lock else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        self.update_mode_state()

    def on_tree_right_click(self, event: tk.Event) -> None:
        """右键：点在已选中的行上保留整个多选，点在未选中的行上只选它一个。"""
        item = self.tree.identify_row(event.y)
        if item and item not in self.tree.selection():
            # ttk.Treeview 没有 selection_clear，selection_set 本身就是整体替换
            self.tree.selection_set(item)
        if self.tree.selection():
            self.context_menu.tk_popup(event.x_root, event.y_root)
        else:
            self.context_menu.grab_release()

    def open_selected_folder(self) -> None:
        """在资源管理器中定位选中的文件（多选时定位第一个）。"""
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        targets = [self.paths[i] for i in indices if 0 <= i < len(self.paths)]
        if not targets:
            return
        target = targets[0]
        if not Path(target).exists():
            # 文件已经不在了：直接调 explorer 会弹出「位置不可用」的模态框
            self.status_var.set(f"文件已不存在，无法定位：{Path(target).name}")
            self.append_log(f"无法定位：{target} 已不存在（可能被移动或删除）。")
            return
        if os.name == "nt":
            try:
                subprocess.run(["explorer", "/select,", str(target)], check=False)
            except OSError as exc:
                messagebox.showerror("无法打开", f"{target}\n{exc}")
                return
        else:
            os.startfile(str(Path(target).parent))  # noqa: S606 - explicit user action
        if len(targets) > 1:
            self.status_var.set(f"已定位 {Path(target).name}（共选中 {len(targets)} 个）")
        else:
            self.status_var.set(f"已定位 {Path(target).name}")

    def copy_selected_names(self) -> None:
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        names = [Path(self.paths[index]).name for index in indices if 0 <= index < len(self.paths)]
        if not names:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(names))
        self.status_var.set(f"已复制 {len(names)} 个文件名到剪贴板")

    # ---------- 用系统默认播放器打开视频 ----------
    def play_path(self, path: str) -> None:
        """用系统默认播放器打开一个视频文件（双击列表行 / 任务行都走这里）。"""
        target = Path(path)
        if not target.is_file():
            messagebox.showwarning("文件不存在", f"{target}\n\n文件可能已被移动、删除或改名。")
            return
        try:
            if os.name == "nt":
                os.startfile(str(target))  # noqa: S606 - 用户主动要求播放
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            messagebox.showerror("无法用默认播放器打开", f"{target.name}\n{exc}")
            return
        self.status_var.set(f"正在播放：{target.name}")

    def play_selected_videos(self) -> None:
        """播放素材列表里选中的第一个视频。"""
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        for index in indices:
            if 0 <= index < len(self.paths):
                self.play_path(self.paths[index])
                return
        self.status_var.set("请先在视频列表里选中一个视频")

    # ---------- 时间裁剪（截取片段，逐素材设置） ----------
    def _trim_pair(self, path: str) -> tuple[float, float]:
        pair = self.trims.get(path)
        if not pair:
            return (0.0, 0.0)
        try:
            return (float(pair[0] or 0.0), float(pair[1] or 0.0))
        except (TypeError, ValueError):
            return (0.0, 0.0)

    @staticmethod
    def _clamp_trims(pairs: list, infos: list[MediaInfo]) -> list[tuple[float, float]]:
        """按当前素材时长校正裁剪区间，越界/失效的直接归零（整段参与）。"""
        result: list[tuple[float, float]] = []
        for index, info in enumerate(infos):
            pair = pairs[index] if index < len(pairs) else None
            rng = trim_range(info, pair) if pair else None
            result.append((rng[0], rng[1]) if rng else (0.0, 0.0))
        return result

    def _trim_mode_label(self) -> str:
        return "无损切割" if self.trim_mode_var.get() == "copy" else "精确到帧（重编码）"

    @staticmethod
    def _trim_note(infos: list[MediaInfo], pairs: list[tuple[float, float]]) -> str:
        """有裁剪时给出一句汇总（同时用于预检对话框），没有裁剪返回空串。"""
        active = 0
        total = 0.0
        for info, pair in zip(infos, pairs):
            rng = trim_range(info, pair)
            if rng:
                active += 1
                total += rng[1] - rng[0]
            else:
                total += info.video_duration or info.duration
        if not active:
            return ""
        return f"裁剪：{active} 个素材按设定区间截取，剪后总长 {format_time(total)}。"

    def trim_selected_video(self) -> None:
        """右键「设置裁剪区间…」：给选中的第一个素材设开始/结束时间。"""
        if getattr(self, "busy", False) and not self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能修改裁剪区间。")
            return
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        if not indices:
            self.status_var.set("请先在视频列表里选中一个素材")
            return
        self.open_trim_dialog(indices[0])

    def clear_selected_trim(self) -> None:
        """右键「清除裁剪」：把选中素材的裁剪区间去掉，整段参与合并。"""
        if getattr(self, "busy", False) and not self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能修改裁剪区间。")
            return
        targets = self._selected_paths()
        if not targets:
            self.status_var.set("请先在视频列表里选中素材")
            return
        removed = 0
        for path in targets:
            if self.trims.pop(path, None) is not None:
                removed += 1
        if not removed:
            self.status_var.set("选中的素材没有设置裁剪区间")
            return
        self.refresh_list()
        self.append_log(f"已清除 {removed} 个素材的裁剪区间（恢复整段参与合并）。")
        self.status_var.set(f"已清除 {removed} 个素材的裁剪区间")

    def export_trim_csv(self) -> None:
        """把当前裁剪区间导出为片段清单 CSV（P2-3）。"""
        rows: list[tuple[str, float, float]] = []
        for p in self.paths:
            pair = self.trims.get(p)
            if pair:
                info = self.infos.get(p)
                fps = info.time_fps if info else 25.0
                rows.append((Path(p).name, pair[0], pair[1]))
        if not rows:
            messagebox.showinfo("没有裁剪区间", "当前列表没有设置裁剪区间的素材。")
            return
        path = filedialog.asksaveasfilename(
            title="导出片段清单", defaultextension=".csv",
            initialfile="片段清单.csv",
            filetypes=[("CSV 表格", "*.csv")])
        if not path:
            return
        try:
            Path(path).write_text(trims_to_csv(rows), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("导出失败", f"写入 CSV 失败：{exc}")
            return
        self.append_log(f"已导出 {len(rows)} 条片段清单：{Path(path).name}。")
        self.status_var.set(f"已导出 {len(rows)} 条片段清单")

    def import_trim_csv(self) -> None:
        """从片段清单 CSV 导入裁剪区间，按文件名匹配当前列表（P2-3）。"""
        if getattr(self, "busy", False) and not self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能修改裁剪区间。")
            return
        path = filedialog.askopenfilename(
            title="导入片段清单", filetypes=[("CSV 表格", "*.csv")])
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except OSError as exc:
            messagebox.showerror("读取失败", f"读取 CSV 失败：{exc}")
            return
        plan = parse_trims_csv(text)
        if not plan:
            messagebox.showwarning("清单为空", "CSV 里没有可识别的片段行。")
            return
        by_name = {Path(p).name: p for p in self.paths}
        matched, unmatched, invalid = 0, [], 0
        for item in plan:
            if item["status"] != "ok":
                invalid += 1
                continue
            target = by_name.get(item["name"])
            if not target:
                unmatched.append(item["name"])
                continue
            info = self.infos.get(target)
            total = (info.video_duration or info.duration) if info else 0.0
            if total > 0 and item["start"] > total - 0.05:
                invalid += 1
                continue
            end = min(item["end"], total) if total > 0 else item["end"]
            self.trims[target] = (round(item["start"], 3), round(end, 3))
            matched += 1
        self.refresh_list()
        summary = f"已导入 {matched} 条裁剪区间"
        if unmatched:
            summary += f"；未匹配 {len(unmatched)} 个：{', '.join(unmatched[:5])}"
        if invalid:
            summary += f"；无效 {invalid} 条"
        self.append_log(f"片段清单导入：{summary}。")
        self.status_var.set(summary)
        if not matched:
            messagebox.showwarning("未导入任何区间", summary)

    def apply_trim_inputs(self, path: str, start_text: str, end_text: str, parent=None) -> bool:
        """把输入框里的开始/结束时间写进裁剪表；非法输入弹框并返回 False。"""
        info = self.infos.get(path)
        total = (info.video_duration or info.duration) if info else 0.0
        if total <= 0:
            messagebox.showerror("无法裁剪", "读不到这个视频的有效时长。", parent=parent)
            return False
        start = parse_timecode(start_text, info.time_fps if info else 25.0)
        end = parse_timecode(end_text, info.time_fps if info else 25.0)
        if start is None or end is None:
            messagebox.showerror(
                "时间格式不对",
                "请按 时:分:秒:帧 填写开始/结束时间。\n"
                + timecode_hint(info.time_fps if info else 25.0),
                parent=parent,
            )
            return False
        if start >= total - 0.05:
            messagebox.showerror(
                "开始时间超出片长",
                f"原片只有 {format_timecode(total, info.time_fps if info else 25.0)}。",
                parent=parent,
            )
            return False
        if end > total:
            end = total
        min_gap = 0.5 / frames_per_second(info.time_fps if info else 25.0)
        if end - start < min_gap:
            messagebox.showerror(
                "区间太短", "结束时间至少要比开始时间晚 1 帧。", parent=parent,
            )
            return False
        if start <= 0.01 and end >= total - 0.05:
            self.trims.pop(path, None)
            self.append_log(f"裁剪区间等同于整段，已按整段处理：{Path(path).name}")
            return True
        fps = info.time_fps if info else 25.0
        self.trims[path] = (round(start, 3), round(end, 3))
        self.append_log(
            f"已设置裁剪：{Path(path).name} 取 {format_timecode(start, fps)} - "
            f"{format_timecode(end, fps)}（{format_time(end - start)}；"
            + ("无损切割" if self.trim_mode_var.get() == "copy" else "精确到帧重编码")
            + "）"
        )
        return True

    def open_trim_dialog(self, index: int) -> None:
        """裁剪区间编辑框：填开始/结束时间，可试听原片、可切换切割精度。"""
        if not (0 <= index < len(self.paths)):
            return
        path = self.paths[index]
        info = self.infos.get(path)
        if info is None:
            messagebox.showinfo(
                "请稍等",
                "这个素材还在体检（或体检失败），拿到真实时长后才能设置裁剪区间。",
            )
            return
        total = info.video_duration or info.duration or 0.0
        if total <= 0:
            messagebox.showinfo("无法裁剪", "读不到这个视频的有效时长，暂时不能设置裁剪区间。")
            return
        current = self.trims.get(path)
        start_now, end_now = self._trim_pair(path)
        if not current:
            start_now, end_now = 0.0, total

        win = tk.Toplevel(self.root)
        win.title("裁剪区间")
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(16, 14))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="设置裁剪区间", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body, text=Path(path).name, wraplength=420, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 2))
        ttk.Label(
            body,
            text=f"原片时长 {format_timecode(total, info.time_fps)} · {info.size_label}"
                 f" · {info.codec_label} · {frames_per_second(info.time_fps)}fps"
                 + ("（可变帧率）" if info.vfr else ""),
            style="Hint.TLabel",
        ).pack(anchor=tk.W)

        grid = ttk.Frame(body)
        grid.pack(fill=tk.X, pady=(12, 0))
        grid.columnconfigure(1, weight=1)
        start_var = tk.StringVar(value=format_timecode(start_now, info.time_fps))
        end_var = tk.StringVar(value=format_timecode(end_now, info.time_fps))
        ttk.Label(grid, text="开始时间：").grid(row=0, column=0, sticky="w", pady=3)
        start_entry = ttk.Entry(grid, textvariable=start_var, width=18)
        start_entry.grid(row=0, column=1, sticky="w", padx=6, pady=3)
        ttk.Label(grid, text="结束时间：").grid(row=1, column=0, sticky="w", pady=3)
        end_entry = ttk.Entry(grid, textvariable=end_var, width=18)
        end_entry.grid(row=1, column=1, sticky="w", padx=6, pady=3)
        ttk.Label(
            grid, text=timecode_hint(info.time_fps), style="Hint.TLabel", wraplength=430,
            justify=tk.LEFT,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
        range_label = ttk.Label(body, text="", style="Summary.TLabel")
        range_label.pack(anchor=tk.W, pady=(10, 0))

        def refresh_span(_event=None) -> None:
            start = parse_timecode(start_var.get(), info.time_fps)
            end = parse_timecode(end_var.get(), info.time_fps)
            if start is None or end is None:
                range_label.configure(text=timecode_hint(info.time_fps))
            elif end <= start:
                range_label.configure(text="结束时间要大于开始时间")
            else:
                range_label.configure(
                    text=f"截取片段：{format_timecode(start, info.time_fps)} → "
                         f"{format_timecode(end, info.time_fps)}"
                         f"（{format_time(end - start)}，占原片 {(end - start) / total * 100:.0f}%）"
                )

        start_var.trace_add("write", lambda *_: refresh_span())
        end_var.trace_add("write", lambda *_: refresh_span())
        refresh_span()

        mode_box = ttk.LabelFrame(body, text="切割精度", padding=(10, 6))
        mode_box.pack(fill=tk.X, pady=(12, 0))
        ttk.Radiobutton(
            mode_box, text="无损切割（快，画质零损失；切点对齐关键帧）",
            variable=self.trim_mode_var, value="copy",
        ).pack(anchor=tk.W)
        ttk.Radiobutton(
            mode_box, text="精确到帧（重新编码这一段，切点准确但会损失一次画质）",
            variable=self.trim_mode_var, value="exact",
        ).pack(anchor=tk.W)
        ttk.Label(
            mode_box,
            text="这个选项是全局默认，列表里所有设置了区间的素材都按它执行。",
            style="Hint.TLabel", wraplength=420, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 0))

        def use_whole() -> None:
            self.trims.pop(path, None)
            win.destroy()
            self.refresh_list()
            self.append_log(f"已清除裁剪：{Path(path).name}（整段参与合并）。")
            self.status_var.set(f"已清除裁剪：{Path(path).name}")

        def confirm() -> None:
            if not self.apply_trim_inputs(path, start_var.get(), end_var.get(), parent=win):
                return
            win.destroy()
            self.refresh_list()
            self.status_var.set(f"裁剪区间已更新：{Path(path).name}")

        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(btn_row, text="播放原片", command=lambda: self.play_path(path), width=10).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="取消", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="确定", command=confirm, style="Accent.TButton", width=9,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        ttk.Button(btn_row, text="清除裁剪", command=use_whole, width=10).pack(side=tk.RIGHT, padx=(0, 8))

        self._center_toplevel(win)
        start_entry.focus_set()
        try:
            win.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(win)

    # ---------- 片段替换：原片 + 替换片段 + 时间段 → 新视频 ----------
    def _replace_info(self, path: str, ffprobe: str):
        """取素材信息：优先用列表里体检好的结果，没有就现场 probe 一次。"""
        info = self.infos.get(path)
        if info is not None:
            return info
        try:
            return probe(path, ffprobe)
        except Exception:  # noqa: BLE001
            return None

    def build_replace_plan(
        self, orig: str, clip: str, start_text: str, end_text: str,
        output: str, mode: str = "copy",
    ) -> dict:
        """校验"原片+替换片段+时间段"，算出替换任务需要的全部参数。

        不合法时抛 ValueError，消息可以直接弹给用户看。
        """
        orig, clip = str(orig).strip().strip('"'), str(clip).strip().strip('"')
        if not orig or not Path(orig).is_file():
            raise ValueError("请选择要替换的原视频（文件不存在）。")
        if not clip or not Path(clip).is_file():
            raise ValueError("请选择用来替换的片段（文件不存在）。")
        if Path(orig).resolve() == Path(clip).resolve():
            raise ValueError("替换片段不能和原视频是同一个文件。")

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None
        )
        if not ffmpeg or not ffprobe:
            raise ValueError("找不到 FFmpeg / FFprobe，请先在设置里指定 ffmpeg.exe。")

        orig_info = self._replace_info(orig, ffprobe)
        clip_info = self._replace_info(clip, ffprobe)
        if orig_info is None:
            raise ValueError(f"读不出原视频信息：{Path(orig).name}")
        if clip_info is None:
            raise ValueError(f"读不出替换片段信息：{Path(clip).name}")
        total = orig_info.video_duration or orig_info.duration or 0.0
        if total <= 0:
            raise ValueError("原视频读不到有效时长，无法替换。")

        start = parse_timecode(start_text, orig_info.time_fps)
        end = parse_timecode(end_text, orig_info.time_fps) if str(end_text).strip() else total
        if start is None or end is None:
            raise ValueError(
                "时间格式不对，请按 时:分:秒:帧 填写。\n" + timecode_hint(orig_info.time_fps)
            )
        if start < 0:
            raise ValueError("开始时间不能是负数。")
        if start >= total - 0.05:
            raise ValueError(
                f"开始时间超出片长（原片只有 {format_timecode(total, orig_info.time_fps)}）。"
            )
        if end > total:
            end = total
        if end - start < 0.5 / frames_per_second(orig_info.time_fps):
            raise ValueError("结束时间至少要比开始时间晚 1 帧。")

        output = str(output).strip().strip('"')
        if not output:
            raise ValueError("请指定输出文件。")
        if not output.lower().endswith(".mp4"):
            output += ".mp4"
        out_path = Path(output)
        if out_path.resolve() in (Path(orig).resolve(), Path(clip).resolve()):
            raise ValueError("输出文件不能和原视频或替换片段同名。")

        # 三段拼装：原片[0,start) + 替换片段 + 原片[end,结尾]
        # 起点≈0 或终点≈结尾的那段直接不入列，避免空片段。
        paths: list[str] = []
        trims: list[tuple[float, float]] = []
        infos: list[MediaInfo] = []
        if start > 0.05:
            paths.append(orig)
            trims.append((0.0, round(start, 3)))
            infos.append(orig_info)
        paths.append(clip)
        trims.append((0.0, 0.0))
        infos.append(clip_info)
        if end < total - 0.05:
            paths.append(orig)
            trims.append((round(end, 3), 0.0))
            infos.append(orig_info)

        # 基准规格固定取原片：替换片段只能把自己对齐到原片，
        # 不能让片段的分辨率牵着原片走（否则原片两支都要重编码）。
        # 宽高必须显式写死：select_base_spec 只在素材之间分辨率不一致时才带
        # 宽高，单张原片的情况下不带，那样分辨率不同的片段会被误判为合规。
        base_spec = select_base_spec([orig_info])
        base_spec["width"] = orig_info.width
        base_spec["height"] = orig_info.height
        flags = [needs_reencode(info, base_spec) for info in infos]
        reencoded = [i for i, (need, _) in enumerate(flags) if need]

        expected_duration = 0.0
        expected_frames = 0
        for info, pair in zip(infos, trims):
            rng = trim_range(info, pair)
            dur = (rng[1] - rng[0]) if rng else (info.video_duration or info.duration or 0.0)
            expected_duration += dur
            expected_frames += int(round(dur * (info.time_fps or 25.0)))

        unique: list[str] = []
        for path in paths:
            if path not in unique:
                unique.append(path)
        source_size = sum(Path(p).stat().st_size for p in unique if Path(p).is_file())
        clip_length = clip_info.video_duration or clip_info.duration or 0.0

        return {
            "paths": paths, "trims": trims, "infos": infos,
            "names": [Path(p).name for p in paths],
            "output": str(out_path), "mode": "lossless",
            "base_spec": base_spec, "flags": flags, "reencoded": reencoded,
            "expected_duration": expected_duration,
            "expected_frames": expected_frames,
            "source_size": source_size,
            "trim_mode": "exact" if mode == "exact" else "copy",
            "orig": orig, "clip": clip, "start": round(start, 3), "end": round(end, 3),
            "orig_total": total, "clip_length": clip_length,
            "orig_fps": orig_info.time_fps,
            "ffmpeg": ffmpeg, "ffprobe": ffprobe,
        }

    def start_replace(self, plan: dict) -> MergeTask:
        """按替换方案建任务、入队并开始执行。"""
        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            crf = int(crf_text)
        except ValueError:
            crf = 16
        task = MergeTask(
            paths=list(plan["paths"]), names=list(plan["names"]),
            output=plan["output"], mode="lossless", crf=crf,
            preset=self.preset_var.get(),
            use_nvenc=crf != 0 and has_nvenc(plan["ffmpeg"]),
            base_spec=dict(plan["base_spec"]), reencoded=list(plan["reencoded"]),
            flags=list(plan["flags"]), infos=list(plan["infos"]),
            source_size=plan["source_size"],
            expected_duration=plan["expected_duration"],
            expected_frames=plan["expected_frames"],
            ssd_enabled=self.ssd_var.get(), ssd_dir=self.ssd_dir_var.get(),
            label=Path(plan["output"]).name,
            ffmpeg=plan["ffmpeg"], ffprobe=plan["ffprobe"],
            source_gaps=collect_source_gaps(plan["infos"]),
            trims=list(plan["trims"]), trim_mode=plan["trim_mode"],
            is_replace=True, scale_mode="canvas",
        )
        task.via_single = True
        task.status = "执行中"
        task.replace_note = (
            f"片段替换：{Path(plan['orig']).name} "
            f"[{format_timecode(plan['start'], plan.get('orig_fps', 25))} - "
            f"{format_timecode(plan['end'], plan.get('orig_fps', 25))}] "
            f"→ {Path(plan['clip']).name}"
            f"（{format_time(plan['clip_length'])}）"
        )
        self.tasks.append(task)
        self._refresh_task_rows()
        self._save_tasks()
        self.append_log(task.replace_note)
        self._launch_task(task)
        return task

    def open_replace_dialog(self) -> None:
        """替换一段画面：填原片、替换片段、时间段，自动生成新视频。"""
        if getattr(self, "busy", False) or self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能发起片段替换。")
            return
        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None
        )
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = sorted(int(i) - 1 for i in self.tree.selection())
        default_orig = ""
        if selected and 0 <= selected[0] < len(self.paths):
            default_orig = self.paths[selected[0]]
        elif self.paths:
            default_orig = self.paths[0]

        win = tk.Toplevel(self.root)
        win.title("片段替换")
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(16, 14))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="片段替换", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="用另一段视频顶掉原片中的某一段：原片前面 + 替换片段 + 原片后面。",
            style="Hint.TLabel", wraplength=470, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(4, 10))

        grid = ttk.Frame(body)
        grid.pack(fill=tk.X)
        grid.columnconfigure(1, weight=1)
        orig_var = tk.StringVar(value=default_orig)
        clip_var = tk.StringVar(value="")
        start_var = tk.StringVar(value="00:00:00:00")
        end_var = tk.StringVar(value="")
        out_var = tk.StringVar(value="")
        auto_out = {"value": ""}

        def row(index: int, text: str, var: tk.StringVar, button: str, cmd) -> ttk.Entry:
            ttk.Label(grid, text=text).grid(row=index, column=0, sticky="w", pady=3)
            entry = ttk.Entry(grid, textvariable=var, width=52)
            entry.grid(row=index, column=1, sticky="ew", padx=6, pady=3)
            ttk.Button(grid, text=button, command=cmd, width=7).grid(
                row=index, column=2, sticky="w", pady=3,
            )
            return entry

        def suggest_output() -> str:
            orig = orig_var.get().strip().strip('"')
            if not orig:
                return ""
            base = self.output_dir_var.get().strip() or str(Path(orig).parent)
            folder = Path(base)
            if not folder.is_dir():
                folder = Path(orig).parent
            stem = Path(orig).stem
            return str(folder / f"{stem}_替换.mp4")

        def pick_orig() -> None:
            path = filedialog.askopenfilename(
                title="选择要替换的原视频",
                initialdir=str(Path(default_orig).parent) if default_orig else None,
                filetypes=[("视频文件", "*.mp4 *.mkv *.mov *.avi *.ts *.flv *.webm"), ("所有文件", "*.*")],
            )
            if path:
                orig_var.set(path)
                auto_out["value"] = suggest_output()
                out_var.set(auto_out["value"])

        def pick_clip() -> None:
            path = filedialog.askopenfilename(
                title="选择用来替换的片段",
                initialdir=str(Path(orig_var.get()).parent) if orig_var.get() else None,
                filetypes=[("视频文件", "*.mp4 *.mkv *.mov *.avi *.ts *.flv *.webm"), ("所有文件", "*.*")],
            )
            if path:
                clip_var.set(path)

        def pick_out() -> None:
            path = filedialog.asksaveasfilename(
                title="输出文件（替换后的新视频）",
                defaultextension=".mp4",
                initialdir=str(Path(out_var.get()).parent) if out_var.get() else None,
                initialfile=Path(out_var.get()).name if out_var.get() else "替换结果.mp4",
                filetypes=[("MP4 视频", "*.mp4")],
            )
            if path:
                out_var.set(path)
                auto_out["value"] = path

        def row_plain(index: int, text: str, var: tk.StringVar) -> ttk.Entry:
            ttk.Label(grid, text=text).grid(row=index, column=0, sticky="w", pady=3)
            entry = ttk.Entry(grid, textvariable=var, width=18)
            entry.grid(row=index, column=1, sticky="w", padx=6, pady=3)
            return entry

        row(0, "原视频：", orig_var, "浏览…", pick_orig)
        row(1, "替换片段：", clip_var, "浏览…", pick_clip)
        row_plain(2, "替换开始：", start_var)
        row_plain(3, "替换结束：", end_var)
        row(4, "输出文件：", out_var, "另存为…", pick_out)
        tc_hint = ttk.Label(
            grid, text="格式：时:分:秒:帧，例如 00:01:53:03",
            style="Hint.TLabel", wraplength=430, justify=tk.LEFT,
        )
        tc_hint.grid(row=5, column=1, columnspan=2, sticky="w", padx=6)

        summary = ttk.Label(body, text="", style="Summary.TLabel", wraplength=470, justify=tk.LEFT)
        summary.pack(anchor=tk.W, pady=(10, 0))

        mode_var = tk.StringVar(value="exact")
        mode_box = ttk.LabelFrame(body, text="切割精度", padding=(10, 6))
        mode_box.pack(fill=tk.X, pady=(10, 0))
        ttk.Radiobutton(
            mode_box, text="精确：保留段重新编码，切口帧级准确，不会有多余重复帧（推荐）",
            variable=mode_var, value="exact",
        ).pack(anchor=tk.W)
        ttk.Radiobutton(
            mode_box, text="快速：保留段无损切割，切点对齐关键帧，接缝处可能有几帧重复/偏移",
            variable=mode_var, value="copy",
        ).pack(anchor=tk.W)

        cache: dict[str, object] = {}

        def info_of(path: str):
            if not path or not Path(path).is_file():
                return None
            if path not in cache:
                cache[path] = self._replace_info(path, ffprobe)
            return cache[path]

        def refresh_summary(*_args) -> None:
            orig = orig_var.get().strip().strip('"')
            clip = clip_var.get().strip().strip('"')
            if orig and not out_var.get().strip():
                auto_out["value"] = suggest_output()
                out_var.set(auto_out["value"])
            orig_info = info_of(orig)
            clip_info = info_of(clip)
            if orig_info is None:
                summary.configure(text="先选原视频。")
                return
            total = orig_info.video_duration or orig_info.duration or 0.0
            fps = orig_info.time_fps
            tc_hint.configure(
                text=timecode_hint(fps)
                + ("　（原片是可变帧率，时间码按平均帧率折算）" if orig_info.vfr else "")
            )
            if not end_var.get().strip():
                summary.configure(
                    text=f"原片 {format_timecode(total, fps)}；结束时间留空 = 替换到结尾。"
                )
            if clip_info is None:
                summary.configure(
                    text=f"原片 {format_timecode(total, fps)}；再选一个替换片段。"
                )
                return
            start = parse_timecode(start_var.get(), fps)
            end = parse_timecode(end_var.get(), fps) if end_var.get().strip() else total
            if start is None or end is None:
                summary.configure(text=timecode_hint(fps))
                return
            if end > total:
                end = total
            if end - start < 0.1:
                summary.configure(text="结束时间要比开始时间大。")
                return
            clip_len = clip_info.video_duration or clip_info.duration or 0.0
            result = start + clip_len + max(0.0, total - end)
            summary.configure(
                text=f"删除 {format_timecode(start, fps)} - {format_timecode(end, fps)}"
                     f"（{format_time(end - start)}），"
                     f"插入 {format_time(clip_len)} 的片段\n"
                     f"替换后时长 ≈ {format_timecode(result, fps)}"
                     f"（原片 {format_timecode(total, fps)}）"
            )

        for var in (orig_var, clip_var, start_var, end_var):
            var.trace_add("write", lambda *_: refresh_summary())
        refresh_summary()

        def confirm() -> None:
            output = out_var.get().strip()
            if not output:
                auto_out["value"] = suggest_output()
                out_var.set(auto_out["value"])
                output = out_var.get().strip()
            try:
                plan = self.build_replace_plan(
                    orig_var.get(), clip_var.get(), start_var.get(),
                    end_var.get(), output, mode=mode_var.get(),
                )
            except ValueError as exc:
                messagebox.showerror("片段替换", str(exc), parent=win)
                return
            if not plan_has_room(plan):
                return
            if Path(plan["output"]).exists() and not messagebox.askyesno(
                "覆盖文件", f"文件已存在，是否覆盖？\n{plan['output']}", parent=win,
            ):
                return
            Path(plan["output"]).parent.mkdir(parents=True, exist_ok=True)
            win.destroy()
            self.start_replace(plan)
            self.status_var.set(f"片段替换已开始：{Path(plan['output']).name}")

        def plan_has_room(plan: dict) -> bool:
            enough, space_msg = self.check_free_space(plan["output"], plan["source_size"])
            if not enough:
                messagebox.showerror("磁盘空间不足", space_msg, parent=win)
            return enough

        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(
            btn_row, text="播放原片", width=10,
            command=lambda: self.play_path(orig_var.get()) if orig_var.get() else None,
        ).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="取消", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="开始替换", command=confirm, style="Accent.TButton", width=11,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        self._center_toplevel(win)
        try:
            win.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(win)

    # ---------- P3-1：多源多段片段裁剪（模板命名 + 逐段微调，可回队列） ----------
    def open_segment_export(self) -> None:
        """菜单/右键兼容入口：切到裁剪页。"""
        self._show_page("crop")

    def _show_page(self, key: str) -> None:
        if key not in ("merge", "crop"):
            return
        self.current_page = key
        if key == "crop":
            if not self.crop_built:
                self._build_crop_page()
                self.crop_built = True
            self.merge_page.pack_forget()
            self.crop_page.pack(fill=tk.BOTH, expand=True)
        else:
            self.crop_page.pack_forget()
            self.merge_page.pack(fill=tk.BOTH, expand=True)
        for k, btn in self.nav_btns.items():
            btn.state(["pressed"] if k == key else [])

    def _build_crop_page(self) -> None:
        """裁剪页：独立素材列表 + 区间编辑器 + 命名清单，产物进统一队列。"""
        host = self.crop_page
        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        src_paths = self.crop_paths  # 别名：编辑器闭包沿用既有命名
        body = ttk.Frame(host, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="片段裁剪", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="一个或多个视频各裁多段；先用模板批量命名，再在清单里逐段微调；可独立导出，也可加回队列。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(value="")
        mode_var = tk.StringVar(value="copy")
        template_var = tk.StringVar(value="{name}_{seg}")
        add_back_var = tk.BooleanVar(value=False)
        plan_items: list[dict] = []
        overrides: dict[str, str] = {}
        info_map: dict[str, MediaInfo] = self.crop_infos

        def safe_stem(name: str) -> str:
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" _-.") or "片段"

        # 输出目录
        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="片段导出到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        # 素材工具条（裁剪页独立列表，与合并页互不影响）
        tool_row = ttk.Frame(body)
        tool_row.pack(fill=tk.X, pady=(0, 6))
        add_files_btn = ttk.Button(tool_row, text="添加视频")
        add_files_btn.pack(side=tk.LEFT)
        add_folder_btn = ttk.Button(tool_row, text="添加文件夹")
        add_folder_btn.pack(side=tk.LEFT, padx=6)
        clear_src_btn = ttk.Button(tool_row, text="清空")
        clear_src_btn.pack(side=tk.LEFT, padx=6)

        # 中部：左源列表，右区间编辑
        mid = ttk.Frame(body)
        mid.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        left = ttk.LabelFrame(mid, text="源视频（选中后在右侧编辑区间）", padding=(8, 6))
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        src_tree = ttk.Treeview(
            left, columns=("name", "duration", "size"),
            show="headings", height=10, selectmode="browse")
        for key, text, width, anchor in (
            ("name", "文件名", 200, tk.W), ("duration", "时长", 70, tk.CENTER),
            ("size", "大小", 76, tk.CENTER),
        ):
            src_tree.heading(key, text=text)
            src_tree.column(key, width=width, anchor=anchor)
        src_tree.pack(fill=tk.Y)

        def refresh_src_tree() -> None:
            for iid in src_tree.get_children():
                src_tree.delete(iid)
            for i, p in enumerate(src_paths):
                info = info_map.get(p)
                dur = format_time(info.real_duration) if info else "-"
                size = format_size(Path(p).stat().st_size) if Path(p).is_file() else "-"
                src_tree.insert("", tk.END, iid=str(i), values=(Path(p).name, dur, size))

        right = ttk.LabelFrame(mid, text="裁剪区间", padding=(8, 6))
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 缩略图时间线：选中源视频后后台均分抽帧，悬停看时刻，左键填起点、右键填终点。
        tl_box = ttk.Frame(right)
        tl_box.pack(fill=tk.X, pady=(0, 6))
        tl_canvas = tk.Canvas(tl_box, height=78, highlightthickness=1,
                              highlightbackground="#d0d0d0")
        tl_canvas.pack(fill=tk.X)
        tl_thumbs: dict[str, list[tk.PhotoImage]] = {}
        tl_marks: dict[str, list[float]] = {}
        tl_candidates: dict[str, dict] = {}
        tl_waveform: dict[str, list[float]] = {}
        TL_COUNT = 10
        TL_THUMB_W = 72
        TL_THUMB_H = 40
        TL_WAVE_H = 18
        TL_CANDIDATE_H = 10
        TL_COLOR_BLACK = "#2b2b2b"
        TL_COLOR_SILENCE = "#6C8EBF"
        TL_COLOR_SCENE = "#E08A3C"
        TL_COLOR_WAVE = "#9FB4CC"

        def _tl_duration(src: str) -> float:
            info = info_map.get(src)
            return (info.video_duration or info.duration) if info else 0.0

        def _tl_x_for(seek: float, duration: float) -> float:
            width = tl_canvas.winfo_width()
            if width < 10:
                width = TL_COUNT * (TL_THUMB_W + 2)
            if duration <= 0:
                return 0.0
            return max(0.0, min(float(width), seek / duration * width))

        def _tl_draw(src: str) -> None:
            tl_canvas.delete("all")
            imgs = tl_thumbs.get(src, [])
            x = 2
            for img in imgs:
                tl_canvas.create_image(x, 2, anchor=tk.NW, image=img)
                x += TL_THUMB_W + 2
            _tl_draw_waveform(src)
            _tl_draw_candidates(src)

        def _tl_wave_band_y() -> int:
            return TL_THUMB_H + 2

        def _tl_draw_waveform(src: str) -> None:
            wave = tl_waveform.get(src)
            duration = _tl_duration(src)
            band_y = _tl_wave_band_y()
            mid = band_y + TL_WAVE_H / 2
            width = tl_canvas.winfo_width()
            if width < 10:
                width = TL_COUNT * (TL_THUMB_W + 2)
            if not wave or duration <= 0:
                tl_canvas.create_line(0, mid, width, mid, fill="#d9d9d9", dash=(2, 3))
                return
            n = len(wave)
            slot = width / n
            for i, level in enumerate(wave):
                x0 = i * slot
                x1 = min(width, x0 + slot * 0.7)
                height = max(1.0, level * (TL_WAVE_H / 2))
                tl_canvas.create_rectangle(
                    x0, mid - height, x1, mid + height,
                    fill=TL_COLOR_WAVE, outline="")

        def _tl_draw_candidates(src: str) -> None:
            candidates = tl_candidates.get(src)
            duration = _tl_duration(src)
            if not candidates or duration <= 0:
                return
            band_y = TL_THUMB_H + 2 + TL_WAVE_H + 2
            for seg in candidates.get("black", []):
                x0 = _tl_x_for(seg["start"], duration)
                x1 = _tl_x_for(seg["end"], duration)
                tl_canvas.create_rectangle(
                    x0, band_y, x1, band_y + TL_CANDIDATE_H,
                    fill=TL_COLOR_BLACK, outline="")
            for seg in candidates.get("silence", []):
                x0 = _tl_x_for(seg["start"], duration)
                x1 = _tl_x_for(seg["end"], duration)
                tl_canvas.create_rectangle(
                    x0, band_y, x1, band_y + TL_CANDIDATE_H,
                    fill=TL_COLOR_SILENCE, outline="")
            for point in candidates.get("scenes", []):
                x = _tl_x_for(point, duration)
                tl_canvas.create_line(
                    x, band_y, x, band_y + TL_CANDIDATE_H,
                    fill=TL_COLOR_SCENE, width=2)

        def _tl_detect(src: str) -> None:
            ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
            if not ffmpeg:
                return
            detected = detect_candidate_cuts(src, ffmpeg)
            tl_candidates[src] = detected
            if current_src[0] == src:
                self.root.after(0, lambda: _tl_draw_candidates(src))

        def _tl_detect_wave(src: str) -> None:
            ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
            if not ffmpeg:
                return
            wave = extract_audio_waveform(src, ffmpeg)
            tl_waveform[src] = wave
            if current_src[0] == src:
                self.root.after(0, lambda: _tl_draw_waveform(src))

        def _tl_apply(src: str, paths: list[str]) -> None:
            loaded: list[tk.PhotoImage] = []
            for png in paths:
                try:
                    loaded.append(tk.PhotoImage(file=png))
                except tk.TclError:
                    continue
            tl_thumbs[src] = loaded
            if current_src[0] == src:
                _tl_draw(src)

        def _tl_extract(src: str, marks: list[float]) -> None:
            ffmpeg = find_binary(self.ffmpeg_var.get().strip() or None)
            if not ffmpeg:
                return
            paths: list[str] = []
            for i, seek in enumerate(marks):
                out = Path(self._thumb_cache_dir()) / f"tl_{abs(hash(src))}_{i}.png"
                cmd = [
                    ffmpeg, "-y", "-loglevel", "error", "-nostdin",
                    "-ss", f"{seek:.2f}", "-i", src, "-frames:v", "1",
                    "-vf", f"scale={TL_THUMB_W}:{TL_THUMB_H}:force_original_aspect_ratio=decrease",
                    "-f", "image2", str(out),
                ]
                rc, _ = run_ffmpeg_step(cmd)
                if rc == 0 and out.is_file():
                    paths.append(str(out))
            self.root.after(0, lambda: _tl_apply(src, paths))

        def refresh_timeline() -> None:
            tl_canvas.delete("all")
            src = current_src[0]
            if src is None:
                return
            info = info_map.get(src)
            duration = (info.video_duration or info.duration) if info else 0.0
            marks = plan_timeline_marks(duration, count=TL_COUNT)
            tl_marks[src] = marks
            if not marks:
                return
            if src in tl_thumbs:
                _tl_draw(src)
            else:
                threading.Thread(target=_tl_extract, args=(src, marks), daemon=True).start()
            if src not in tl_candidates:
                threading.Thread(target=_tl_detect, args=(src,), daemon=True).start()
            if src not in tl_waveform:
                threading.Thread(target=_tl_detect_wave, args=(src,), daemon=True).start()

        def _tl_candidate_seek(x: float) -> float | None:
            """点击落在候选标记附近时返回候选时刻；否则返回 None 走缩略图格映射。"""
            src = current_src[0]
            candidates = tl_candidates.get(src)
            duration = _tl_duration(src)
            if not candidates or duration <= 0:
                return None
            points: list[float] = list(candidates.get("scenes", []))
            for seg in candidates.get("black", []) + candidates.get("silence", []):
                points.extend((seg["start"], seg["end"]))
            best: tuple[float, float] | None = None
            for point in points:
                px = _tl_x_for(point, duration)
                dist = abs(px - x)
                if best is None or dist < best[1]:
                    best = (point, dist)
            if best and best[1] <= 10:
                return best[0]
            return None

        def _tl_seek_at(x: float) -> float | None:
            marks = tl_marks.get(current_src[0], [])
            if not marks:
                return None
            idx = min(len(marks) - 1, max(0, int(x // (TL_THUMB_W + 2))))
            return marks[idx]

        def _tl_on_motion(event: tk.Event) -> None:
            seek = _tl_seek_at(event.x)
            src = current_src[0]
            if seek is None or src is None:
                return
            info = info_map.get(src)
            fps = (info.time_fps or info.fps or 25.0) if info else 25.0
            status_var.set(f"时刻 {format_timecode(seek, fps)}")

        def _tl_on_click(event: tk.Event, as_end: bool) -> None:
            seek = _tl_candidate_seek(event.x)
            if seek is None:
                seek = _tl_seek_at(event.x)
            src = current_src[0]
            if seek is None or src is None or not rows_by_src.get(src):
                return
            info = info_map.get(src)
            fps = (info.time_fps or info.fps or 25.0) if info else 25.0
            target_var = rows_by_src[src][0][1] if as_end else rows_by_src[src][0][0]
            target_var.set(format_timecode(seek, fps))

        tl_canvas.bind("<Motion>", _tl_on_motion)
        tl_canvas.bind("<Button-1>", lambda e: _tl_on_click(e, False))
        tl_canvas.bind("<Button-3>", lambda e: _tl_on_click(e, True))

        editor = ttk.Frame(right)
        editor.pack(fill=tk.BOTH, expand=True)

        rows_by_src: dict[str, list[tuple[tk.StringVar, tk.StringVar]]] = {
            p: [(tk.StringVar(value="00:00:00:00"), tk.StringVar(value=""))] for p in src_paths
        }
        current_src: list[str | None] = [None]

        def clear_editor() -> None:
            for child in editor.winfo_children():
                child.destroy()

        def _new_interval_row() -> tuple[tk.StringVar, tk.StringVar]:
            return (tk.StringVar(value="00:00:00:00"), tk.StringVar(value=""))

        def add_files() -> None:
            chosen = filedialog.askopenfilenames(
                title="选择视频（可多选）",
                filetypes=[("视频文件", FILE_PATTERNS), ("所有文件", "*.*")])
            if not chosen:
                return
            for path in chosen:
                if Path(path).suffix.lower() not in VIDEO_EXTS:
                    continue
                if path not in src_paths:
                    src_paths.append(path)
                    rows_by_src.setdefault(path, [_new_interval_row()])
            for path in src_paths:
                if path not in info_map:
                    info_map[path] = self._replace_info(path, ffprobe)
            refresh_src_tree()

        def add_folder() -> None:
            folder = filedialog.askdirectory(title="选择文件夹（扫描一级目录）")
            if not folder:
                return
            for path in scan_folder_videos(folder):
                if Path(path).suffix.lower() in VIDEO_EXTS and path not in src_paths:
                    src_paths.append(path)
                    rows_by_src.setdefault(path, [_new_interval_row()])
            for path in src_paths:
                if path not in info_map:
                    info_map[path] = self._replace_info(path, ffprobe)
            refresh_src_tree()

        def clear_sources() -> None:
            src_paths.clear()
            info_map.clear()
            rows_by_src.clear()
            tl_thumbs.clear()
            tl_marks.clear()
            tl_candidates.clear()
            tl_waveform.clear()
            current_src[0] = None
            clear_editor()
            tl_canvas.delete("all")
            refresh_src_tree()

        add_files_btn.config(command=add_files)
        add_folder_btn.config(command=add_folder)
        clear_src_btn.config(command=clear_sources)

        def load_editor() -> None:
            clear_editor()
            src = current_src[0]
            if src is None:
                return
            for idx, (sv, ev) in enumerate(rows_by_src[src], start=1):
                row = ttk.Frame(editor)
                row.pack(fill=tk.X, pady=3)
                ttk.Label(row, text=f"段 {idx}", width=6).pack(side=tk.LEFT)
                ttk.Entry(row, textvariable=sv, width=16).pack(side=tk.LEFT)
                ttk.Label(row, text="→").pack(side=tk.LEFT, padx=6)
                ttk.Entry(row, textvariable=ev, width=16).pack(side=tk.LEFT)
                ttk.Button(row, text="移除", width=6,
                           command=lambda i=idx - 1: remove_interval(i)).pack(side=tk.LEFT, padx=(8, 0))
            ttk.Label(editor, text="开始留空 = 从开头；结束留空 = 到结尾；格式 时:分:秒:帧",
                      style="Hint.TLabel").pack(anchor=tk.W, pady=(4, 0))
            refresh_timeline()

        def add_interval() -> None:
            src = current_src[0]
            if src is None:
                return
            rows_by_src[src].append((tk.StringVar(value="00:00:00:00"), tk.StringVar(value="")))
            load_editor()

        def remove_interval(i: int) -> None:
            src = current_src[0]
            if src is None or len(rows_by_src[src]) <= 1:
                return
            rows_by_src[src].pop(i)
            load_editor()

        def on_src_select(_evt=None) -> None:
            sel = src_tree.selection()
            if not sel:
                return
            current_src[0] = src_paths[int(sel[0])]
            load_editor()

        src_tree.bind("<<TreeviewSelect>>", on_src_select)
        refresh_src_tree()
        if src_paths:
            src_tree.selection_set("0")
            current_src[0] = src_paths[0]
            load_editor()
        ttk.Button(right, text="添加区间", command=add_interval).pack(anchor=tk.W, pady=(6, 0))

        # 命名模板行
        name_row = ttk.Frame(body)
        name_row.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(name_row, text="命名模板：").pack(side=tk.LEFT)
        ttk.Entry(name_row, textvariable=template_var, width=28).pack(side=tk.LEFT, padx=6)
        ttk.Label(name_row, text="{name} 文件名 {seg} 段号 {index} 序号 {date} 日期",
                  style="Hint.TLabel").pack(side=tk.LEFT, padx=8)

        # 清单表
        plan_tree = ttk.Treeview(
            body, columns=("source", "interval", "stem", "status"), show="headings", height=7)
        for key, text, width, anchor in (
            ("source", "源视频", 190, tk.W), ("interval", "区间", 170, tk.W),
            ("stem", "输出文件名", 240, tk.W), ("status", "状态", 120, tk.CENTER),
        ):
            plan_tree.heading(key, text=text)
            plan_tree.column(key, width=width, anchor=anchor)
        plan_tree.tag_configure("bad", foreground="#C0453C")
        plan_tree.tag_configure("warn", foreground="#B98A2E")
        plan_tree.tag_configure("ok", foreground="#2C7A62")

        rename_row = ttk.Frame(body)
        rename_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(rename_row, text="改名：").pack(side=tk.LEFT)
        rename_var = tk.StringVar()
        ttk.Entry(rename_row, textvariable=rename_var, width=30).pack(side=tk.LEFT, padx=6)
        ttk.Button(rename_row, text="应用到选中行", command=lambda: apply_rename()).pack(side=tk.LEFT, padx=6)

        opt_row = ttk.Frame(body)
        opt_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Radiobutton(opt_row, text="精确到帧（重编码）", variable=mode_var, value="exact").pack(side=tk.LEFT)
        ttk.Radiobutton(opt_row, text="快速无损（对齐关键帧）", variable=mode_var, value="copy").pack(side=tk.LEFT, padx=(16, 0))
        ttk.Checkbutton(opt_row, text="导出后把片段加回队列", variable=add_back_var).pack(side=tk.RIGHT)

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def ensure_info(src: str) -> MediaInfo | None:
            if src not in info_map:
                info_map[src] = self._replace_info(src, ffprobe)
            return info_map[src]

        def build_plan() -> list[dict]:
            entries: list[dict] = []
            duration_map: dict[str, float] = {}
            for src in src_paths:
                info = ensure_info(src)
                if info is None:
                    raise ValueError(f"读不出视频信息：{Path(src).name}")
                total = info.video_duration or info.duration or 0.0
                duration_map[src] = total
                fps = info.time_fps
                intervals: list[tuple[float, float]] = []
                for sv, ev in rows_by_src[src]:
                    start_text = sv.get().strip()
                    start = parse_timecode(start_text, fps) if start_text else 0.0
                    end_text = ev.get().strip()
                    end = parse_timecode(end_text, fps) if end_text else total
                    if start is None or end is None:
                        raise ValueError(f"时间格式不对：{Path(src).name}")
                    intervals.append((start, end))
                customs = [overrides.get(f"{src}::{seg}")
                           for seg in range(1, len(intervals) + 1)]
                entries.append({"path": src, "intervals": intervals, "custom": customs})
            out_dir = out_dir_var.get().strip() or str(Path(src_paths[0]).parent)
            return plan_clip_exports(entries, out_dir, template_var.get().strip(), duration_map)

        def render_plan() -> None:
            for item in plan_tree.get_children():
                plan_tree.delete(item)
            for it in plan_items:
                info = info_map.get(it["path"])
                fps = info.time_fps if info else 25.0
                tag = {"ok": "ok", "invalid": "bad", "conflict": "warn"}[it["status"]]
                plan_tree.insert(
                    "", tk.END, iid=str(it["index"]),
                    values=(Path(it["path"]).name,
                            f"{format_timecode(it['start'], fps)} - "
                            f"{format_timecode(it['end'], fps)}",
                            f"{it['stem']}.mp4", it["reason"] or "待导出"),
                    tags=[tag])

        def generate() -> None:
            try:
                items = build_plan()
            except ValueError as exc:
                messagebox.showerror("片段裁剪", str(exc), parent=host)
                return
            plan_items.clear()
            plan_items.extend(items)
            render_plan()
            valid = [x for x in items if x["status"] == "ok"]
            status_var.set(f"共 {len(items)} 段，有效 {len(valid)} 段。")

        def on_plan_select(_evt=None) -> None:
            sel = plan_tree.selection()
            if not sel:
                return
            it = next((x for x in plan_items if str(x["index"]) == sel[0]), None)
            if it is not None:
                rename_var.set(it["stem"])

        plan_tree.bind("<<TreeviewSelect>>", on_plan_select)

        def apply_rename() -> None:
            sel = plan_tree.selection()
            if not sel:
                messagebox.showinfo("未选中", "请先在清单里选中要改名的片段。", parent=host)
                return
            it = next((x for x in plan_items if str(x["index"]) == sel[0]), None)
            if it is None:
                return
            name = rename_var.get().strip()
            key = f"{it['path']}::{it['seg']}"
            if not name:
                overrides.pop(key, None)
                # 回退到模板名：重算该项
                generate()
                return
            stem = safe_stem(name)
            overrides[key] = stem
            it["stem"] = stem
            it["out_path"] = str(Path(it["out_path"]).parent / f"{stem}.mp4")
            it["status"], it["reason"] = "ok", ""
            render_plan()
            plan_tree.selection_set(str(it["index"]))

        def reapply_template() -> None:
            overrides.clear()
            rename_var.set("")
            generate()

        def start_export() -> None:
            if not plan_items:
                messagebox.showwarning("先生成清单", "请先点击「生成清单」。", parent=host)
                return
            valid = [x for x in plan_items if x["status"] == "ok"]
            if not valid:
                messagebox.showwarning("没有有效区间", "请先填好至少一个有效的裁剪区间。", parent=host)
                return
            if any(Path(x["out_path"]).exists() for x in valid):
                if not messagebox.askyesno("覆盖文件", "部分输出文件已存在，是否覆盖？", parent=host):
                    return

            for src in src_paths:
                if ensure_info(src) is None:
                    messagebox.showerror("片段裁剪", f"读不出视频信息：{Path(src).name}", parent=host)
                    return

            crf_text = self.crf_var.get().split("（", 1)[0]
            try:
                crf = int(crf_text)
            except ValueError:
                crf = 16
            preset = self.preset_var.get()
            use_nvenc = crf != 0 and has_nvenc(ffmpeg)
            clip_mode = mode_var.get()
            clip_plan = []
            for it in valid:
                clip_plan.append({
                    "path": it["path"], "start": it["start"], "end": it["end"],
                    "out_path": it["out_path"], "stem": it["stem"], "seg": it["seg"],
                    "mode": clip_mode, "status": "ok",
                })
            src_unique = list(dict.fromkeys(c["path"] for c in clip_plan))
            infos = [info_map[p] for p in src_unique]
            label = f"［裁剪］{Path(clip_plan[0]['path']).stem} ×{len(clip_plan)}"
            task = MergeTask(
                paths=src_unique, names=[Path(p).name for p in src_unique],
                output=clip_plan[0]["out_path"], mode="lossless", crf=crf, preset=preset,
                use_nvenc=use_nvenc, base_spec={}, reencoded=[], flags=[], infos=infos,
                source_size=0, expected_duration=0.0, expected_frames=0,
                ssd_enabled=False, ssd_dir="", label=label,
                ffmpeg=ffmpeg, ffprobe=ffprobe,
                kind="crop", clip_plan=clip_plan, add_back=add_back_var.get(),
                trims=[], trim_mode=clip_mode,
            )
            task.status = "排队中"
            self.tasks.append(task)
            self._refresh_task_rows()
            self._save_tasks()
            self.append_log(f"裁剪已入队：{label}（{len(clip_plan)} 段）")
            self._ensure_queue()
            self._show_page("merge")

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="生成清单", command=generate).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="套用模板", command=reapply_template).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(
            btn_row, text="导出片段", command=start_export,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        plan_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))

    def open_screenshot_export(self) -> None:
        """P2-1：批量给选中素材抽取封面/截图为 JPG，不进合并队列、不动源文件。"""
        existing = getattr(self, "screenshot_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要抽取截图的视频。")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = self._selected_paths()
        ordered: list[str] = selected or list(self.paths)
        seen: set[str] = set()
        sources = [p for p in ordered if not (p in seen or seen.add(p))]

        durations: dict[str, float] = {}
        for p in sources:
            info = self.infos.get(p)
            if info is not None:
                durations[p] = info.video_duration or info.duration or 0.0

        win = tk.Toplevel(self.root)
        self.screenshot_win = win
        win.title("封面 / 截图抽取 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 700, 500)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="封面 / 截图抽取", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="批量给素材抽取单帧 JPG；不影响合并队列与源文件。未选中素材时处理整个列表。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(
            value=str(Path(sources[0]).parent) if sources else "")
        mode_var = tk.StringVar(value="auto")
        fixed_var = tk.StringVar(value="")
        suffix_var = tk.StringVar(value="cover")

        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="截图保存到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        mode_box = ttk.Frame(body)
        mode_box.pack(fill=tk.X, pady=(10, 0))
        ttk.Radiobutton(
            mode_box, text="按片长约 10% 处取帧", variable=mode_var, value="auto",
        ).pack(side=tk.LEFT)
        ttk.Radiobutton(
            mode_box, text="固定时刻：", variable=mode_var, value="fixed",
        ).pack(side=tk.LEFT, padx=(16, 0))
        ttk.Entry(mode_box, textvariable=fixed_var, width=14).pack(side=tk.LEFT)
        ttk.Label(mode_box, text="格式 时:分:秒:帧，留空取 0 秒",
                  style="Hint.TLabel").pack(side=tk.LEFT, padx=8)

        name_row = ttk.Frame(body)
        name_row.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(name_row, text="文件名后缀：").pack(side=tk.LEFT)
        ttk.Entry(name_row, textvariable=suffix_var, width=14).pack(side=tk.LEFT, padx=6)
        ttk.Label(name_row, text="输出为「素材名_后缀.jpg」", style="Hint.TLabel").pack(side=tk.LEFT, padx=8)

        ttk.Label(body, text=f"将处理 {len(sources)} 个素材：",
                  style="Hint.TLabel").pack(anchor=tk.W, pady=(10, 0))
        src_tree = ttk.Treeview(body, columns=("src",), show="headings", height=4)
        src_tree.heading("src", text="素材")
        src_tree.column("src", anchor=tk.W)
        for p in sources:
            src_tree.insert("", tk.END, values=(Path(p).name,))

        result_tree = ttk.Treeview(
            body, columns=("src", "output", "status"), show="headings", height=5)
        for key, text, width, anchor in (
            ("src", "素材", 260, tk.W), ("output", "输出图片", 240, tk.W),
            ("status", "状态", 110, tk.CENTER),
        ):
            result_tree.heading(key, text=text)
            result_tree.column(key, width=width, anchor=anchor)
        result_tree.tag_configure("bad", foreground="#C0453C")
        result_tree.tag_configure("ok", foreground="#2C7A62")

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def collect_plan() -> list[dict]:
            out_dir = out_dir_var.get().strip() or str(Path(sources[0]).parent)
            seek: float | None = None
            if mode_var.get() == "fixed":
                t = parse_timecode(fixed_var.get().strip(), 25.0)
                if t is None:
                    raise ValueError("固定时刻格式不对，请按 时:分:秒:帧 填写。")
                seek = t
            suffix = suffix_var.get().strip()
            return plan_screenshot_exports(
                sources, out_dir, seek=seek, durations=durations, suffix=suffix)

        def start_export() -> None:
            try:
                plan = collect_plan()
            except ValueError as exc:
                messagebox.showerror("截图抽取", str(exc), parent=win)
                return
            valid = [p for p in plan if p["status"] == "ok"]
            if not valid:
                messagebox.showwarning("没有有效素材", "请先填好有效的抽取设置。", parent=win)
                return
            if any(Path(p["out_path"]).exists() for p in valid):
                if not messagebox.askyesno(
                    "覆盖文件", "部分截图已存在，是否覆盖？", parent=win):
                    return

            cancel_event = threading.Event()
            for item in result_tree.get_children():
                result_tree.delete(item)
            for p in plan:
                result_tree.insert(
                    "", tk.END, iid=str(p["index"]),
                    values=(Path(p["path"]).name, Path(p["out_path"]).name,
                            p["reason"] or "待抽取"),
                    tags=["bad"] if p["status"] == "invalid" else [])
            status_var.set(f"开始抽取 {len(valid)} 张…")
            win.update_idletasks()

            def worker() -> None:
                done = 0
                failures: list[str] = []
                for p in plan:
                    if p["status"] != "ok":
                        continue
                    out = p["out_path"]
                    try:
                        Path(out).parent.mkdir(parents=True, exist_ok=True)
                        cmd = build_screenshot_cmd(
                            p["path"], out, p["seek"], ffmpeg)
                        rc, stderr = run_ffmpeg_step(cmd, cancel_event)
                        if rc == 0 and Path(out).is_file():
                            done += 1
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["ok"]))
                        else:
                            failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["bad"]))
                    except Exception as exc:  # noqa: BLE001
                        record_exception(exc, f"批量导出 {Path(out).name}")
                        failures.append(f"{Path(out).name}: {exc}")
                        win.after(0, lambda p=p: result_tree.item(
                            str(p["index"]), tags=["bad"]))
                win.after(0, lambda: finish(done, failures))

            def finish(done: int, failures: list[str]) -> None:
                status_var.set(f"完成 {done} 张" + (f"，失败 {len(failures)} 张" if failures else ""))
                self.append_log(f"截图抽取：完成 {done} 张"
                                + (f"，失败 {len(failures)} 张" if failures else ""))
                if failures:
                    messagebox.showerror("部分截图抽取失败", "\n".join(failures[:8]), parent=win)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="关闭", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="抽取截图", command=start_export,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        result_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        src_tree.pack(fill=tk.X, pady=(6, 0))

        def _on_close() -> None:
            self.screenshot_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_gif_export(self) -> None:
        """P3：批量把选中素材整段导出为 GIF，不进合并队列、不动源文件。"""
        existing = getattr(self, "gif_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要导出 GIF 的视频。")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        if not ffmpeg:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = self._selected_paths()
        ordered: list[str] = selected or list(self.paths)
        seen: set[str] = set()
        sources = [p for p in ordered if not (p in seen or seen.add(p))]

        durations: dict[str, float] = {}
        for p in sources:
            info = self.infos.get(p)
            if info is not None:
                durations[p] = info.video_duration or info.duration or 0.0

        win = tk.Toplevel(self.root)
        self.gif_win = win
        win.title("导出 GIF · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 700, 500)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="导出 GIF", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="批量把素材转成循环播放的 GIF；限帧限宽控制体积，不影响合并队列与源文件。未选中素材时处理整个列表。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(
            value=str(Path(sources[0]).parent) if sources else "")
        fps_var = tk.StringVar(value="12")
        width_var = tk.StringVar(value="480")
        suffix_var = tk.StringVar(value="gif")

        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="GIF 保存到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        opt_row = ttk.Frame(body)
        opt_row.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(opt_row, text="帧率：").pack(side=tk.LEFT)
        ttk.Entry(opt_row, textvariable=fps_var, width=6).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(opt_row, text="限宽：").pack(side=tk.LEFT)
        ttk.Entry(opt_row, textvariable=width_var, width=6).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(opt_row, text="后缀：").pack(side=tk.LEFT)
        ttk.Entry(opt_row, textvariable=suffix_var, width=10).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Label(opt_row, text="（高度按比例自适应）", style="Hint.TLabel").pack(side=tk.LEFT, padx=8)

        ttk.Label(body, text=f"将处理 {len(sources)} 个素材：",
                  style="Hint.TLabel").pack(anchor=tk.W, pady=(10, 0))
        src_tree = ttk.Treeview(body, columns=("src",), show="headings", height=4)
        src_tree.heading("src", text="素材")
        src_tree.column("src", anchor=tk.W)
        for p in sources:
            src_tree.insert("", tk.END, values=(Path(p).name,))

        result_tree = ttk.Treeview(
            body, columns=("src", "output", "status"), show="headings", height=5)
        for key, text, width, anchor in (
            ("src", "素材", 260, tk.W), ("output", "输出 GIF", 240, tk.W),
            ("status", "状态", 110, tk.CENTER),
        ):
            result_tree.heading(key, text=text)
            result_tree.column(key, width=width, anchor=anchor)
        result_tree.tag_configure("bad", foreground="#C0453C")
        result_tree.tag_configure("ok", foreground="#2C7A62")

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def collect_plan() -> list[dict]:
            out_dir = out_dir_var.get().strip() or str(Path(sources[0]).parent)
            try:
                fps = int(fps_var.get().strip() or "12")
                width = int(width_var.get().strip() or "480")
            except ValueError:
                raise ValueError("帧率和限宽必须是整数。")
            if not (1 <= fps <= 30):
                raise ValueError("帧率需在 1–30 之间。")
            if not (16 <= width <= 1024):
                raise ValueError("限宽需在 16–1024 之间。")
            suffix = suffix_var.get().strip()
            return plan_gif_exports(sources, out_dir, durations=durations, suffix=suffix), fps, width

        def start_export() -> None:
            try:
                plan, fps, width = collect_plan()
            except ValueError as exc:
                messagebox.showerror("导出 GIF", str(exc), parent=win)
                return
            valid = [p for p in plan if p["status"] == "ok"]
            if not valid:
                messagebox.showwarning("没有有效素材", "请先填好有效的导出设置。", parent=win)
                return
            if any(Path(p["out_path"]).exists() for p in valid):
                if not messagebox.askyesno(
                    "覆盖文件", "部分 GIF 已存在，是否覆盖？", parent=win):
                    return

            cancel_event = threading.Event()
            for item in result_tree.get_children():
                result_tree.delete(item)
            for p in plan:
                result_tree.insert(
                    "", tk.END, iid=str(p["index"]),
                    values=(Path(p["path"]).name, Path(p["out_path"]).name,
                            p["reason"] or "待导出"),
                    tags=["bad"] if p["status"] == "invalid" else [])
            status_var.set(f"开始导出 {len(valid)} 个 GIF…")
            win.update_idletasks()

            def worker() -> None:
                done = 0
                failures: list[str] = []
                for p in plan:
                    if p["status"] != "ok":
                        continue
                    out = p["out_path"]
                    try:
                        Path(out).parent.mkdir(parents=True, exist_ok=True)
                        cmd = build_gif_cmd(
                            p["path"], out, ffmpeg, fps=fps, width=width)
                        rc, stderr = run_ffmpeg_step(cmd, cancel_event)
                        if rc == 0 and Path(out).is_file():
                            done += 1
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["ok"]))
                        else:
                            failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["bad"]))
                    except Exception as exc:  # noqa: BLE001
                        record_exception(exc, f"导出 GIF {Path(out).name}")
                        failures.append(f"{Path(out).name}: {exc}")
                        win.after(0, lambda p=p: result_tree.item(
                            str(p["index"]), tags=["bad"]))
                win.after(0, lambda: finish(done, failures))

            def finish(done: int, failures: list[str]) -> None:
                status_var.set(f"完成 {done} 个" + (f"，失败 {len(failures)} 个" if failures else ""))
                self.append_log(f"GIF 导出：完成 {done} 个"
                                + (f"，失败 {len(failures)} 个" if failures else ""))
                if failures:
                    messagebox.showerror("部分 GIF 导出失败", "\n".join(failures[:8]), parent=win)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="关闭", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="导出 GIF", command=start_export,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        result_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        src_tree.pack(fill=tk.X, pady=(6, 0))

        def _on_close() -> None:
            self.gif_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_remux_export(self) -> None:
        """P2-2：批量转封装（流复制换容器），不重编码、不进合并队列、不动源文件。"""
        existing = getattr(self, "remux_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要转封装的视频。")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        if not ffmpeg:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = self._selected_paths()
        ordered: list[str] = selected or list(self.paths)
        seen: set[str] = set()
        sources = [p for p in ordered if not (p in seen or seen.add(p))]

        win = tk.Toplevel(self.root)
        self.remux_win = win
        win.title("容器转封装 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 700, 500)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="容器转封装", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="流复制换容器，不重编码画面与音频；不影响合并队列与源文件。编码与目标容器不兼容时会在结果里标注。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(
            value=str(Path(sources[0]).parent) if sources else "")
        target_var = tk.StringVar(value="mkv")

        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="转封装保存到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        target_row = ttk.Frame(body)
        target_row.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(target_row, text="目标容器：").pack(side=tk.LEFT)
        target_box = ttk.Combobox(
            target_row, textvariable=target_var, state="readonly",
            width=14, values=list(REMUX_TARGETS.values()))
        target_box.pack(side=tk.LEFT, padx=6)

        ttk.Label(body, text=f"将处理 {len(sources)} 个素材：",
                  style="Hint.TLabel").pack(anchor=tk.W, pady=(10, 0))
        src_tree = ttk.Treeview(body, columns=("src",), show="headings", height=4)
        src_tree.heading("src", text="素材")
        src_tree.column("src", anchor=tk.W)
        for p in sources:
            src_tree.insert("", tk.END, values=(Path(p).name,))

        result_tree = ttk.Treeview(
            body, columns=("src", "output", "status"), show="headings", height=5)
        for key, text, width, anchor in (
            ("src", "素材", 260, tk.W), ("output", "输出文件", 240, tk.W),
            ("status", "状态", 110, tk.CENTER),
        ):
            result_tree.heading(key, text=text)
            result_tree.column(key, width=width, anchor=anchor)
        result_tree.tag_configure("bad", foreground="#C0453C")
        result_tree.tag_configure("ok", foreground="#2C7A62")

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def start_export() -> None:
            target_ext = [k for k, v in REMUX_TARGETS.items() if v == target_var.get()]
            target = target_ext[0] if target_ext else target_var.get().strip().lower().lstrip(".")
            out_dir = out_dir_var.get().strip() or str(Path(sources[0]).parent)
            plan = plan_remux_exports(sources, out_dir, target)
            valid = [p for p in plan if p["status"] == "ok"]
            if not valid:
                messagebox.showwarning("没有可处理的素材", "目标容器与原容器相同或不受支持。", parent=win)
                return
            if any(Path(p["out_path"]).exists() for p in valid):
                if not messagebox.askyesno(
                    "覆盖文件", "部分输出文件已存在，是否覆盖？", parent=win):
                    return

            cancel_event = threading.Event()
            for item in result_tree.get_children():
                result_tree.delete(item)
            for p in plan:
                result_tree.insert(
                    "", tk.END, iid=str(p["index"]),
                    values=(Path(p["path"]).name, Path(p["out_path"]).name,
                            p["reason"] or "待转封装"),
                    tags=["bad"] if p["status"] == "invalid" else [])
            status_var.set(f"开始转封装 {len(valid)} 个…")
            win.update_idletasks()

            def worker() -> None:
                done = 0
                failures: list[str] = []
                for p in plan:
                    if p["status"] != "ok":
                        continue
                    out = p["out_path"]
                    try:
                        Path(out).parent.mkdir(parents=True, exist_ok=True)
                        cmd = build_remux_cmd(p["path"], out, ffmpeg)
                        rc, stderr = run_ffmpeg_step(cmd, cancel_event)
                        if rc == 0 and Path(out).is_file():
                            done += 1
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["ok"]))
                        else:
                            failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["bad"]))
                    except Exception as exc:  # noqa: BLE001
                        record_exception(exc, f"批量导出 {Path(out).name}")
                        failures.append(f"{Path(out).name}: {exc}")
                        win.after(0, lambda p=p: result_tree.item(
                            str(p["index"]), tags=["bad"]))
                win.after(0, lambda: finish(done, failures))

            def finish(done: int, failures: list[str]) -> None:
                status_var.set(f"完成 {done} 个" + (f"，失败 {len(failures)} 个" if failures else ""))
                self.append_log(f"容器转封装：完成 {done} 个"
                                + (f"，失败 {len(failures)} 个" if failures else ""))
                if failures:
                    messagebox.showerror("部分转封装失败", "\n".join(failures[:8]), parent=win)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="关闭", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="开始转封装", command=start_export,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        result_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        src_tree.pack(fill=tk.X, pady=(6, 0))

        def _on_close() -> None:
            self.remux_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_track_extract(self) -> None:
        """P2-4：抽取素材里的音轨/字幕轨为独立文件；不替换、不混流、不动源文件。"""
        existing = getattr(self, "track_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要抽取音轨/字幕的视频。")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = self._selected_paths()
        ordered: list[str] = selected or list(self.paths)
        seen: set[str] = set()
        sources = [p for p in ordered if not (p in seen or seen.add(p))]

        win = tk.Toplevel(self.root)
        self.track_win = win
        win.title("音轨 / 字幕抽取 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 720, 520)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="音轨 / 字幕抽取", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="把现有音轨/字幕轨抽成独立文件（流复制，不重编码）；不替换、不混流，也不改动源文件。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(
            value=str(Path(sources[0]).parent) if sources else "")
        kind_var = tk.StringVar(value="all")

        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="抽取轨保存到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        kind_box = ttk.Frame(body)
        kind_box.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(kind_box, text="抽取范围：").pack(side=tk.LEFT)
        ttk.Radiobutton(kind_box, text="全部轨", variable=kind_var, value="all").pack(side=tk.LEFT, padx=(8, 0))
        ttk.Radiobutton(kind_box, text="仅音轨", variable=kind_var, value="audio").pack(side=tk.LEFT, padx=(8, 0))
        ttk.Radiobutton(kind_box, text="仅字幕", variable=kind_var, value="subtitle").pack(side=tk.LEFT, padx=(8, 0))

        ttk.Label(body, text=f"将处理 {len(sources)} 个素材：",
                  style="Hint.TLabel").pack(anchor=tk.W, pady=(10, 0))
        src_tree = ttk.Treeview(body, columns=("src",), show="headings", height=4)
        src_tree.heading("src", text="素材")
        src_tree.column("src", anchor=tk.W)
        for p in sources:
            src_tree.insert("", tk.END, values=(Path(p).name,))

        result_tree = ttk.Treeview(
            body, columns=("src", "track", "output", "status"), show="headings", height=5)
        for key, text, width, anchor in (
            ("src", "素材", 230, tk.W), ("track", "轨", 110, tk.W),
            ("output", "输出文件", 220, tk.W), ("status", "状态", 110, tk.CENTER),
        ):
            result_tree.heading(key, text=text)
            result_tree.column(key, width=width, anchor=anchor)
        result_tree.tag_configure("bad", foreground="#C0453C")
        result_tree.tag_configure("ok", foreground="#2C7A62")

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def start_extract() -> None:
            out_dir = out_dir_var.get().strip() or str(Path(sources[0]).parent)
            kind = kind_var.get()
            plan: list[dict] = []
            for src in sources:
                src_path = Path(src)
                stem = re.sub(r'[<>:"/\\|?*]', "", src_path.stem).strip(" _-.") or "片段"
                for t in probe_track_streams(src, ffprobe):
                    if kind != "all" and t["kind"] != kind:
                        continue
                    ext = track_extract_extension(t["codec"], t["kind"])
                    label = "audio" if t["kind"] == "audio" else "sub"
                    item: dict[str, object] = {
                        "index": len(plan) + 1, "path": src,
                        "track_index": t["index"], "kind": t["kind"],
                        "track_label": f"{label}{t['index']} ({t['codec']})",
                        "out_path": "", "status": "ok", "reason": "",
                    }
                    if not ext:
                        item["status"], item["reason"] = "invalid", "图片型字幕不可抽取"
                    else:
                        item["out_path"] = str(Path(out_dir) / f"{stem}_{label}{t['index']}.{ext}")
                    plan.append(item)
            valid = [p for p in plan if p["status"] == "ok"]
            if not valid:
                messagebox.showwarning("没有可抽取的轨", "未发现符合范围的音轨/字幕轨，或全部为不可抽取类型。", parent=win)
                return
            if any(Path(p["out_path"]).exists() for p in valid):
                if not messagebox.askyesno(
                    "覆盖文件", "部分输出文件已存在，是否覆盖？", parent=win):
                    return

            cancel_event = threading.Event()
            for item in result_tree.get_children():
                result_tree.delete(item)
            for p in plan:
                result_tree.insert(
                    "", tk.END, iid=str(p["index"]),
                    values=(Path(p["path"]).name, p["track_label"],
                            Path(p["out_path"]).name if p["out_path"] else "-",
                            p["reason"] or "待抽取"),
                    tags=["bad"] if p["status"] == "invalid" else [])
            status_var.set(f"开始抽取 {len(valid)} 条轨…")
            win.update_idletasks()

            def worker() -> None:
                done = 0
                failures: list[str] = []
                for p in plan:
                    if p["status"] != "ok":
                        continue
                    out = p["out_path"]
                    try:
                        Path(out).parent.mkdir(parents=True, exist_ok=True)
                        cmd = build_track_extract_cmd(
                            p["path"], out, p["track_index"], p["kind"], ffmpeg)
                        rc, stderr = run_ffmpeg_step(cmd, cancel_event)
                        if rc == 0 and Path(out).is_file():
                            done += 1
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["ok"]))
                        else:
                            failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["bad"]))
                    except Exception as exc:  # noqa: BLE001
                        record_exception(exc, f"批量导出 {Path(out).name}")
                        failures.append(f"{Path(out).name}: {exc}")
                        win.after(0, lambda p=p: result_tree.item(
                            str(p["index"]), tags=["bad"]))
                win.after(0, lambda: finish(done, failures))

            def finish(done: int, failures: list[str]) -> None:
                status_var.set(f"完成 {done} 条" + (f"，失败 {len(failures)} 条" if failures else ""))
                self.append_log(f"音轨/字幕抽取：完成 {done} 条"
                                + (f"，失败 {len(failures)} 条" if failures else ""))
                if failures:
                    messagebox.showerror("部分抽取失败", "\n".join(failures[:8]), parent=win)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="关闭", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="抽取轨", command=start_extract,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        result_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        src_tree.pack(fill=tk.X, pady=(6, 0))

        def _on_close() -> None:
            self.track_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_track_mux(self) -> None:
        """P3：把外部音轨/字幕软封装进成片，保留原轨、不烧录画面；不动源文件。"""
        existing = getattr(self, "mux_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要混流的视频。")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        if not ffmpeg:
            messagebox.showerror("找不到 FFmpeg", "请先在偏好设置里指定 ffmpeg.exe。")
            return

        selected = self._selected_paths()
        ordered: list[str] = selected or list(self.paths)
        seen: set[str] = set()
        sources = [p for p in ordered if not (p in seen or seen.add(p))]

        audios: list[str] = []
        subs: list[str] = []

        win = tk.Toplevel(self.root)
        self.mux_win = win
        win.title("混流音轨 / 字幕 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 720, 540)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="混流音轨 / 字幕", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="把外部音轨/字幕追加进成片（流复制软封装，不重编码、不烧录画面）；保留原有视频与音轨，不改动源文件。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        out_dir_var = tk.StringVar(
            value=str(Path(sources[0]).parent) if sources else "")

        dir_row = ttk.Frame(body)
        dir_row.pack(fill=tk.X)
        ttk.Label(dir_row, text="输出目录：").pack(side=tk.LEFT)
        ttk.Entry(dir_row, textvariable=out_dir_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def pick_dir() -> None:
            path = filedialog.askdirectory(title="混流成片保存到哪个文件夹")
            if path:
                out_dir_var.set(path)
        ttk.Button(dir_row, text="浏览…", width=7, command=pick_dir).pack(side=tk.LEFT)

        list_box = ttk.Frame(body)
        list_box.pack(fill=tk.X, pady=(10, 0))

        def make_track_column(parent, title, store, filetypes):
            col = ttk.Frame(parent)
            ttk.Label(col, text=title, style="Hint.TLabel").pack(anchor=tk.W)
            box = tk.Listbox(col, height=5, selectmode=tk.EXTENDED)
            box.pack(fill=tk.X, pady=(4, 0))
            btn_row = ttk.Frame(col)
            btn_row.pack(fill=tk.X, pady=(6, 0))

            def add() -> None:
                chosen = filedialog.askopenfilenames(title=title, filetypes=filetypes)
                for path in chosen:
                    if path not in store:
                        store.append(path)
                        box.insert(tk.END, Path(path).name)

            def remove() -> None:
                for idx in reversed(box.curselection()):
                    box.delete(idx)
                    del store[idx]

            ttk.Button(btn_row, text="添加…", command=add, width=8).pack(side=tk.LEFT)
            ttk.Button(btn_row, text="移除", command=remove, width=8).pack(side=tk.LEFT, padx=(8, 0))
            return box

        audio_col = ttk.Frame(list_box)
        audio_col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 12))
        sub_col = ttk.Frame(list_box)
        sub_col.pack(side=tk.LEFT, fill=tk.X, expand=True)
        make_track_column(
            audio_col, "附加音轨", audios,
            [("音频", "*.aac *.mp3 *.flac *.opus *.ogg *.m4a *.ac3 *.wav"), ("所有文件", "*.*")])
        make_track_column(
            sub_col, "附加字幕", subs,
            [("字幕", "*.srt *.ass *.ssa *.vtt"), ("所有文件", "*.*")])

        ttk.Label(body, text=f"将处理 {len(sources)} 个视频：",
                  style="Hint.TLabel").pack(anchor=tk.W, pady=(10, 0))
        src_tree = ttk.Treeview(body, columns=("src",), show="headings", height=4)
        src_tree.heading("src", text="视频")
        src_tree.column("src", anchor=tk.W)
        for p in sources:
            src_tree.insert("", tk.END, values=(Path(p).name,))

        result_tree = ttk.Treeview(
            body, columns=("src", "output", "status"), show="headings", height=5)
        for key, text, width, anchor in (
            ("src", "视频", 260, tk.W), ("output", "输出成片", 240, tk.W),
            ("status", "状态", 110, tk.CENTER),
        ):
            result_tree.heading(key, text=text)
            result_tree.column(key, width=width, anchor=anchor)
        result_tree.tag_configure("bad", foreground="#C0453C")
        result_tree.tag_configure("ok", foreground="#2C7A62")

        status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=status_var, style="Hint.TLabel").pack(anchor=tk.W, pady=(8, 0))

        def start_mux() -> None:
            out_dir = out_dir_var.get().strip() or str(Path(sources[0]).parent)
            if not audios and not subs:
                messagebox.showwarning("缺少附加轨", "请先添加至少一条附加音轨或字幕。", parent=win)
                return
            plan: list[dict] = []
            for src in sources:
                src_path = Path(src)
                stem = re.sub(r'[<>:"/\\|?*]', "", src_path.stem).strip(" _-.") or "片段"
                out = str(Path(out_dir) / f"{stem}_mux{src_path.suffix}")
                plan.append({
                    "index": len(plan) + 1, "path": src,
                    "out_path": out, "status": "ok", "reason": "",
                })
            valid = [p for p in plan if p["status"] == "ok"]
            if any(Path(p["out_path"]).exists() for p in valid):
                if not messagebox.askyesno(
                    "覆盖文件", "部分成片已存在，是否覆盖？", parent=win):
                    return

            cancel_event = threading.Event()
            for item in result_tree.get_children():
                result_tree.delete(item)
            for p in plan:
                result_tree.insert(
                    "", tk.END, iid=str(p["index"]),
                    values=(Path(p["path"]).name, Path(p["out_path"]).name, "待混流"),
                    tags=[])
            status_var.set(f"开始混流 {len(valid)} 个成片…")
            win.update_idletasks()

            ffprobe = find_binary(
                "ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)

            def worker() -> None:
                done = 0
                failures: list[str] = []
                container_notes: list[str] = []
                for p in plan:
                    out = p["out_path"]
                    try:
                        Path(out).parent.mkdir(parents=True, exist_ok=True)
                        orig = probe_track_streams(p["path"], ffprobe) if ffprobe else []
                        tracks = orig + tracks_from_paths(audios, "audio") + tracks_from_paths(subs, "subtitle")
                        prefer = Path(out).suffix.lstrip(".") or "mp4"
                        suggestion = suggest_output_container(tracks, prefer)
                        if suggestion["container"] != prefer:
                            out = str(Path(out).with_suffix("." + suggestion["container"]))
                            p["out_path"] = out
                            for note in suggestion["issues"]:
                                container_notes.append(f"{Path(out).name}: {note}，改用 MKV 容器")
                        cmd = build_mux_tracks_cmd(
                            p["path"], out, ffmpeg,
                            audio_extras=list(audios), subtitle_extras=list(subs))
                        rc, stderr = run_ffmpeg_step(cmd, cancel_event)
                        if rc == 0 and Path(out).is_file():
                            missing: list[str] = []
                            after = probe_track_streams(out, ffprobe) if ffprobe else []
                            missing = missing_track_report(
                                orig, after, len(audios), len(subs))
                            if missing:
                                failures.append(
                                    f"{Path(out).name}: 附加轨未全部保留（{'，'.join(missing)}）")
                                win.after(0, lambda p=p: result_tree.item(
                                    str(p["index"]), tags=["bad"]))
                            else:
                                done += 1
                                win.after(0, lambda p=p: result_tree.item(
                                    str(p["index"]), tags=["ok"]))
                        else:
                            failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                            win.after(0, lambda p=p: result_tree.item(
                                str(p["index"]), tags=["bad"]))
                    except Exception as exc:  # noqa: BLE001
                        record_exception(exc, f"混流 {Path(out).name}")
                        failures.append(f"{Path(out).name}: {exc}")
                        win.after(0, lambda p=p: result_tree.item(
                            str(p["index"]), tags=["bad"]))
                win.after(0, lambda: finish(done, failures, container_notes))

            def finish(done: int, failures: list[str], notes: list[str]) -> None:
                status_var.set(f"完成 {done} 个" + (f"，失败 {len(failures)} 个" if failures else ""))
                self.append_log(f"音轨/字幕混流：完成 {done} 个"
                                + (f"，失败 {len(failures)} 个" if failures else ""))
                for note in notes:
                    self.append_log(note)
                if failures:
                    messagebox.showerror("部分混流失败", "\n".join(failures[:8]), parent=win)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = ttk.Frame(body)
        btn_row.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(btn_row, text="关闭", command=win.destroy, width=9).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="开始混流", command=start_mux,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))
        result_tree.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        src_tree.pack(fill=tk.X, pady=(6, 0))

        def _on_close() -> None:
            self.mux_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    # ---------- 删除素材（单个 / 批量，全部走回收站） ----------
    def delete_selected_files(self) -> None:
        """把选中的素材从硬盘删除（移到回收站），支持多选批量删。"""
        if getattr(self, "busy", False) and not self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能删除素材。")
            return
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        targets = [self.paths[i] for i in indices if 0 <= i < len(self.paths)]
        if not targets:
            self.status_var.set("请先在视频列表里选中要删除的素材")
            return
        names = "\n".join(f"· {Path(p).name}" for p in targets[:12])
        if len(targets) > 12:
            names += f"\n… 另有 {len(targets) - 12} 个"
        if not messagebox.askyesno(
            "删除素材",
            f"将从硬盘删除以下 {len(targets)} 个文件（移到回收站，可还原）：\n\n{names}",
            icon="warning", default="no",
        ):
            return
        deleted, failed = delete_files_to_recycle_bin(targets)
        if deleted:
            self._forget_paths(deleted)
            self.append_log(f"已删除 {len(deleted)} 个素材（已移到回收站）。")
            self.status_var.set(f"已删除 {len(deleted)} 个素材（回收站）")
        if failed:
            detail = "\n".join(Path(p).name for p in failed[:8])
            messagebox.showerror(
                "删除失败",
                f"以下 {len(failed)} 个文件没能删除（可能被播放器占用）：\n\n{detail}",
            )
            self.append_log(f"⚠ 删除失败 {len(failed)} 个：{detail}")

    def _forget_paths(self, paths: list[str]) -> None:
        """把已经不在硬盘上的文件从素材列表和体检缓存里摘掉。"""
        gone = {p for p in paths}
        remaining = [p for p in self.paths if p not in gone]
        if len(remaining) == len(self.paths):
            return
        self.paths[:] = remaining
        for path in gone:
            self.infos.pop(path, None)
            self.health.pop(path, None)
            self.probe_errors.pop(path, None)
            self.probe_signatures.pop(path, None)
            self.probe_pending.discard(path)
            self.trims.pop(path, None)
        self._deferred_action = ""
        self.refresh_list()

    def _sort_paths_by_name(self) -> None:
        """新加入的素材默认按文件名升序（自然序：1 → 2 → 10），不用手动排。"""
        if len(self.paths) < 2:
            return
        self.paths.sort(key=functools.cmp_to_key(natural_cmp_paths))
        self.append_log(f"已按文件名升序排列（{len(self.paths)} 个视频）。")

    # ---------- 列表内直接重命名（同步到硬盘） ----------
    def rename_selected(self) -> None:
        """编辑(E)菜单 / F2：在列表里给选中项改名。"""
        indices = sorted(int(i) - 1 for i in self.tree.selection())
        if not indices:
            return
        self.begin_rename(indices[0])

    def on_tree_double_click(self, event: tk.Event) -> None:
        """双击素材行 → 用系统默认播放器打开这个视频；改名改用 F2 / 右键菜单。"""
        if self._rename_entry is not None:
            return
        row = self.tree.identify_row(event.y)
        if not row:
            return
        index = int(row) - 1
        if not (0 <= index < len(self.paths)):
            return
        self.play_path(self.paths[index])

    def begin_rename(self, index: int) -> None:
        """在文件名单元格上叠一个输入框，Enter 提交，Esc 取消。"""
        if getattr(self, "busy", False) and not self.queue_running:
            messagebox.showinfo("正在处理", "合并进行中，暂时不能改名。")
            return
        if self._rename_entry is not None:
            self.cancel_rename()
        if not (0 <= index < len(self.paths)):
            return
        row = str(index + 1)
        bbox = self.tree.bbox(row, "name")
        if not bbox:
            return
        old = Path(self.paths[index])
        entry = ttk.Entry(self.tree_frame)
        entry.insert(0, old.stem)
        entry.select_range(0, tk.END)
        # bbox 是相对 Treeview 的坐标，Treeview 在 frame 里的偏移要加上
        offset_x = self.tree.winfo_rootx() - self.tree_frame.winfo_rootx()
        offset_y = self.tree.winfo_rooty() - self.tree_frame.winfo_rooty()
        entry.place(
            x=bbox[0] + offset_x, y=bbox[1] + offset_y,
            width=max(bbox[2], 140), height=max(bbox[3], 20),
        )
        self._rename_entry = entry
        self._rename_index = index
        # 必须抢到焦点，否则键盘打不进去
        entry.focus_force()
        entry.bind("<Return>", lambda _e: self.commit_rename())
        entry.bind("<Escape>", lambda _e: self.cancel_rename())
        # 点到别处就当改完了：输入过就提交（没改内容时提交是空操作）
        entry.bind("<FocusOut>", lambda _e: self.commit_rename())

    def cancel_rename(self) -> None:
        entry = self._rename_entry
        if entry is None:
            return
        self._rename_entry = None
        self._rename_index = -1
        try:
            entry.destroy()
        except tk.TclError:
            pass

    def commit_rename(self) -> None:
        """把新名字写到硬盘上的真实文件，并同步列表与体检缓存。"""
        entry = self._rename_entry
        if entry is None:
            return
        index = self._rename_index
        new_stem = entry.get().strip()
        self.cancel_rename()
        if not (0 <= index < len(self.paths)):
            return
        old = Path(self.paths[index])
        if not new_stem:
            self.status_var.set("重命名已取消（名称为空）。")
            return
        if new_stem == old.stem:
            return
        if re.search(r'[<>:"/\\|?*\x00-\x1f]', new_stem):
            messagebox.showerror("名称无效", "文件名不能包含 \\ / : * ? \" < > | 等字符。")
            return
        target = old.with_name(new_stem + old.suffix)
        if target.exists() and target.resolve() != old.resolve():
            messagebox.showerror("重命名失败", f"目标文件已存在：\n{target.name}")
            return
        try:
            old.rename(target)
        except OSError as exc:
            messagebox.showerror("重命名失败", f"{old.name} → {target.name}\n{exc}")
            return
        old_path, new_path = str(old), str(target)
        self.paths[index] = new_path
        if old_path in self.trims:
            self.trims[new_path] = self.trims.pop(old_path)
        self._rekey_probe_cache(old_path, new_path)
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.refresh_list()
        # 改名后这一行仍然是「当前这一行」，把它保持选中
        try:
            self.tree.selection_add(str(index + 1))
        except tk.TclError:
            pass
        self.append_log(f"已重命名：{old.name} → {target.name}")
        self.status_var.set(f"已重命名为 {target.name}")

    def _rekey_probe_cache(self, old_path: str, new_path: str) -> None:
        """改名后迁移体检缓存：内容没变，不用重新体检。"""
        for cache in (self.infos, self.health, self.probe_errors, self.probe_signatures):
            if old_path in cache:
                cache[new_path] = cache.pop(old_path)
        if old_path in self.probe_pending:
            # 这个文件正在体检中：结论回来时按映射转到新路径
            self._probe_renames[old_path] = new_path

    def default_output_dir(self) -> str:
        """默认输出目录：不勾「统一输出」时就跟素材放同一个文件夹。

        每个任务的输出去哪最终记在任务自己的 output 字段上，
        这里只决定新任务的默认位置：素材在哪，结果就放哪，省得来回搬文件。
        """
        explicit = self.output_dir_var.get().strip()
        if explicit and self.unify_output_var.get():
            return explicit
        if self.paths:
            return str(Path(self.paths[0]).parent)
        return explicit or str(BASE_DIR)

    def archive_folder(self) -> str:
        """归档开启时返回本次批次专属子目录，否则返回默认输出目录。"""
        base = self.default_output_dir()
        if not self.archive_var.get():
            return base
        stamp = time.strftime("%Y-%m-%d_%H%M%S")
        folder = str(Path(base) / stamp)
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("无法创建归档目录", f"{folder}\n{exc}")
            return base
        return folder

    @staticmethod
    def check_free_space(target: str, needed_bytes: int) -> tuple[bool, str]:
        return check_free_space(target, needed_bytes)

    def choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(
            title="选择默认存储目录（取消 = 跟素材放在同一个文件夹）",
            initialdir=self.output_dir_var.get() or self.default_output_dir(),
        )
        if folder:
            self.output_dir_var.set(folder)
            self.unify_output_var.set(True)
            self.config["output_dir"] = folder
            self.config["unify_output"] = True
            save_config(self.config)
            self.append_log(f"默认存储目录：{folder}（已开启统一输出）")
            # 只有「工具自动生成的名字」才跟着新目录走；用户手改过的保持原样
            if not self.output_path_is_custom():
                self.set_output_path(self.default_output_path())

    def follow_sources_dir(self) -> None:
        """输出跟素材放在同一个文件夹（不集中存放到固定目录）。"""
        self.unify_output_var.set(False)
        self.config["unify_output"] = False
        save_config(self.config)
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.append_log("输出位置：跟随素材所在文件夹。")

    def choose_ffmpeg(self) -> None:
        path = filedialog.askopenfilename(title="选择 ffmpeg.exe", filetypes=[("FFmpeg", "ffmpeg.exe"), ("所有文件", "*.*")])
        if path:
            self.ffmpeg_var.set(path)
            self.append_log(f"FFmpeg 已设置: {path}")

    def _choose_video(self, var: tk.StringVar, title: str) -> None:
        path = filedialog.askopenfilename(
            title=title, filetypes=[("视频文件", FILE_PATTERNS), ("所有文件", "*.*")])
        if path:
            var.set(path)

    def choose_intro(self) -> None:
        self._choose_video(self.intro_var, "选择片头视频")

    def choose_outro(self) -> None:
        self._choose_video(self.outro_var, "选择片尾视频")

    def _collect_opening_closing(self, ffprobe: str) -> dict:
        """解析可选片头/片尾模板并 probe；返回首尾插入信息（未配置/缺失则为空）。

        返回 ``intro_paths/intro_infos/outro_paths/outro_infos/protected``：
        主素材排在片头与片尾之间；模板段纳入合并，但不参与自动删除。
        """
        intro_paths: list[str] = []
        intro_infos: list = []
        outro_paths: list[str] = []
        outro_infos: list = []
        protected: list[str] = []
        for slot, raw, paths, infos in (
            ("片头", self.intro_var.get().strip(), intro_paths, intro_infos),
            ("片尾", self.outro_var.get().strip(), outro_paths, outro_infos),
        ):
            if not raw:
                continue
            if not Path(raw).is_file():
                self.append_log(f"{slot}文件不存在，已跳过：{Path(raw).name}")
                continue
            try:
                info = probe(raw, ffprobe)
            except Exception as exc:  # noqa: BLE001
                self.append_log(f"{slot}读不出信息，已跳过：{Path(raw).name}（{exc}）")
                continue
            paths.append(raw)
            infos.append(info)
            protected.append(raw)
        return {
            "intro_paths": intro_paths, "intro_infos": intro_infos,
            "outro_paths": outro_paths, "outro_infos": outro_infos,
            "protected": protected,
        }

    def choose_ssd_dir(self) -> None:
        folder = filedialog.askdirectory(
            title="选择 SSD 工作区目录（建议 NVMe 盘）",
            initialdir=self.ssd_dir_var.get() or "D:/",
        )
        if folder:
            self.ssd_dir_var.set(folder)
            self.append_log(f"SSD 工作区已设置：{folder}")

    def _on_output_edited(self, event: tk.Event | None = None) -> None:
        """用户在输出框里动手改名字：重新判断当前内容是不是用户自定义。"""
        self._sync_auto_named()

    def _on_output_var_changed(self, *args) -> None:
        """输出框内容变化（打字 / 粘贴 / 剪切 / 程序写入）时同步自定义标记。"""
        self._sync_auto_named()

    def _sync_auto_named(self) -> None:
        """按「内容是否仍等于最近一次自动生成值」刷新标记。

        只看内容、不看编辑动作：
        - 用户敲了方向键但没改内容 → 仍是自动名；
        - 用户改完又改回自动名 → 又算回自动名；
        - 用户改成别的名字 → 记为自定义，之后任何刷新都不覆盖。
        """
        current = self.output_var.get().strip()
        self.auto_named = bool(current) and current == self._auto_output_value

    def set_output_path(self, path: str) -> None:
        """写入输出路径（工具自动生成时用）。

        自动生成的值会记下来；只要用户随后手动改过，后续任何自动刷新都不会再覆盖它。
        """
        self._auto_output_value = path
        self.output_var.set(path)
        self.auto_named = True

    def output_path_is_custom(self) -> bool:
        """当前输出名是否已被用户手动改过。"""
        current = self.output_var.get().strip()
        if not current:
            return False  # 还没有内容，没什么可保护的
        return current != self._auto_output_value

    def reset_output_name(self) -> None:
        """恢复成工具自动生成的默认名（用户手改后想反悔时用）。"""
        self.auto_named = True
        self.set_output_path(self.default_output_path())
        self.append_log(f"已恢复默认输出名：{Path(self.output_var.get()).name}")

    def on_output_right_click(self, event: tk.Event) -> None:
        try:
            self.output_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.output_menu.grab_release()

    def default_output_path(self) -> str:
        """生成默认输出路径：素材所在的文件夹 + 「剧名1-20」这种带序号范围的系列名。"""
        folder = self.default_output_dir()
        is_playlist = self.mode_var.get() == "playlist"
        suffix = ".m3u" if is_playlist else ".mp4"
        # 识别文件名里的集号：一部剧 20 集 → 剧名1-20
        series = build_series_name(self.paths, self.folder_source)
        parts_name, parts_range = build_series_parts(self.paths, self.folder_source)
        chinese = extract_chinese_name(self.paths, self.folder_source)
        # 配置了命名模板且能渲染出非空文件名时优先用模板；渲染为空再回退既有规则
        template = self.name_template_var.get()
        if template:
            ctx = {
                "name": parts_name or chinese or "",
                "range": parts_range,
                "index": str(len(self.tasks) + 1),
                "date": time.strftime("%Y%m%d"),
                "suffix": self.name_suffix_var.get().strip(),
            }
            stem = render_name_template(template, ctx)
            if stem:
                return str(Path(folder) / f"{stem}{suffix}")
        if series:
            return str(Path(folder) / f"{series}{suffix}")
        if chinese:
            return str(Path(folder) / f"{chinese}{suffix}")
        prefix = "播放列表" if is_playlist else "合并"
        return str(Path(folder) / f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}{suffix}")

    def add_files(self) -> None:
        chosen = filedialog.askopenfilenames(title="选择视频（可多选）", filetypes=[("视频文件", FILE_PATTERNS), ("所有文件", "*.*")])
        if not chosen:
            return
        already = self._queue_path_set()
        added = 0
        skipped = 0
        for path in chosen:
            if Path(path).suffix.lower() not in VIDEO_EXTS:
                continue
            if self._norm_path(path) in already:
                skipped += 1
                continue
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        if not added:
            if skipped:
                self.append_log(f"{skipped} 个素材已在合并队列中，未重复添加。")
            return
        # 新加的素材默认按文件名升序，省掉手动排序
        self._sort_paths_by_name()
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.refresh_list()
        self.start_probe()

    def add_folder(self) -> None:
        """添加文件夹：只扫一级目录，且只收真正需要拼接的素材。

        孤立文件（没有同组伙伴）不进列表，也就不会占用体检时间；
        需要的话用「添加视频」或拖拽把它单独加进来。
        """
        folder = filedialog.askdirectory(title="选择文件夹（只扫描一级目录，自动挑出需要合并的视频）")
        if not folder:
            return
        found = scan_folder_videos(folder)
        kept, skipped = select_mergeable_paths(found, self.paths)
        already = self._queue_path_set()
        queued = [p for p in kept if self._norm_path(p) in already]
        kept = [p for p in kept if self._norm_path(p) not in already]
        added = 0
        for path in kept:
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        tail = ""
        if skipped:
            tail += f"；跳过不需要合并的单文件 {len(skipped)} 个（{skipped_names_text(skipped)}）"
        if queued:
            tail += f"；{len(queued)} 个已在合并队列中，未重复添加"
        subdirs = count_subfolders(folder)
        if subdirs:
            tail += f"；{subdirs} 个子文件夹未扫描，需要的话请手动添加"
        if not added:
            self.append_log(
                f"文件夹中未添加新视频（一级目录扫描 {len(found)} 个，需合并 {len(kept)} 个）{tail}。"
            )
            return
        self.folder_source = Path(folder).name
        self._sort_paths_by_name()
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.refresh_list()
        self.start_probe()
        self.append_log(
            f"已从文件夹添加 {added} 个需要合并的视频（一级目录扫描 {len(found)} 个）{tail}。"
        )

    def on_files_dropped(self, event) -> None:
        """拖入文件总是加入；拖入文件夹则只扫一级目录、只收需合并的素材。"""
        if getattr(self, "busy", False):
            messagebox.showinfo("正在处理", "合并进行中，请稍后再添加素材。")
            return
        try:
            dropped = self.root.tk.splitlist(event.data)
        except tk.TclError:
            dropped = [event.data]
        manual: list[str] = []
        from_folders: list[str] = []
        folder_hits = 0
        for raw in dropped:
            path = str(raw).strip().strip("{}")
            if Path(path).is_dir():
                folder_hits += 1
                from_folders.extend(scan_folder_videos(path))
            elif Path(path).is_file() and Path(path).suffix.lower() in VIDEO_EXTS:
                manual.append(path)
        kept, skipped = select_mergeable_paths(from_folders, self.paths + manual)
        candidates = manual + kept
        already = self._queue_path_set()
        candidates = [p for p in candidates if self._norm_path(p) not in already]
        candidates.sort(key=functools.cmp_to_key(natural_cmp_paths))
        added = 0
        for path in candidates:
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        if not added:
            self.append_log("拖入的内容中没有新的视频文件（未添加）。")
            return
        if folder_hits:
            self.folder_source = Path(str(dropped[0]).strip().strip("{}")).name
        self._sort_paths_by_name()
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.refresh_list()
        self.start_probe()
        tail = ""
        if folder_hits:
            tail = f"（文件夹只扫一级目录：{len(from_folders)} 个视频，跳过单文件 {len(skipped)} 个"
            if skipped:
                tail += f"：{skipped_names_text(skipped)}"
            tail += "）"
        self.append_log(f"拖入添加 {added} 个视频{tail}。")

    def skip_bad_files(self) -> None:
        """把体检不通过的文件移出列表（未写完 / 已截断 / 无法解析）。"""
        if getattr(self, "busy", False) and not self.queue_running:
            return
        bad = [
            path for path in self.paths
            if path in self.probe_errors
            or (self.health.get(path) is not None and not self.health[path].ok)
        ]
        if not bad:
            messagebox.showinfo("没有坏文件", "当前列表中的素材都通过了完整性体检。")
            return
        names = "\n".join(f"· {Path(p).name}" for p in bad[:12])
        if len(bad) > 12:
            names += f"\n… 另有 {len(bad) - 12} 个"
        if not messagebox.askyesno(
            "跳过坏文件",
            f"以下 {len(bad)} 个文件未通过体检，将从列表移除：\n\n{names}",
        ):
            return
        keep = [p for p in self.paths if p not in set(bad)]
        for path in bad:
            self.infos.pop(path, None)
            self.health.pop(path, None)
            self.probe_errors.pop(path, None)
            self.probe_signatures.pop(path, None)
        self.paths[:] = keep
        self._deferred_action = ""
        self.refresh_list()
        self.append_log(f"已跳过 {len(bad)} 个未通过体检的文件，剩余 {len(keep)} 个。")

    def remove_selected(self) -> None:
        indices = sorted((int(i) - 1 for i in self.tree.selection()), reverse=True)
        for index in indices:
            if 0 <= index < len(self.paths):
                path = self.paths[index]
                self.infos.pop(path, None)
                self.health.pop(path, None)
                self.probe_errors.pop(path, None)
                self.probe_signatures.pop(path, None)
                self.probe_pending.discard(path)
                self.paths.pop(index)
        self._deferred_action = ""
        self.refresh_list()

    def clear_files(self) -> None:
        self.paths.clear()
        self.trims.clear()
        self.infos.clear()
        self.health.clear()
        self.probe_errors.clear()
        self.probe_signatures.clear()
        self.probe_pending.clear()
        self._deferred_action = ""
        self.folder_source = ""
        self.refresh_list()

    def _load_history_to_list(self, task: MergeTask) -> int:
        """把历史任务的素材清单带回主列表，便于用当前设置重新合并。

        源文件已被删/移走的跳过；裁剪区间随素材一并带回。返回载入数量，
        全缺失时返回 0。
        """
        loaded: list[str] = []
        trims: dict[str, tuple[float, float]] = {}
        for idx, path in enumerate(task.paths):
            if not Path(path).exists():
                continue
            loaded.append(path)
            if idx < len(task.trims):
                pair = task.trims[idx]
                if pair and (pair[0] or pair[1]):
                    trims[path] = (float(pair[0] or 0.0), float(pair[1] or 0.0))
        if not loaded:
            return 0
        self.clear_files()
        self.paths = loaded
        self.trims = trims
        self.folder_source = Path(loaded[0]).parent.name
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        self.refresh_list()
        self.start_probe()
        return len(loaded)

    def move_selected(self, delta: int) -> None:
        indices = sorted((int(i) - 1 for i in self.tree.selection()))
        if not indices:
            return
        if delta < 0:
            order = indices
        else:
            order = list(reversed(indices))
        for index in order:
            target = index + delta
            if 0 <= target < len(self.paths):
                self.paths[index], self.paths[target] = self.paths[target], self.paths[index]
        self.refresh_list()
        for index in indices:
            target = max(0, min(len(self.paths) - 1, index + delta))
            self.tree.selection_add(str(target + 1))

    # ---------- 拖动行调整顺序 ----------
    @staticmethod
    def _range_iids(tree: ttk.Treeview, start_iid: str, end_iid: str) -> tuple[str, ...]:
        """按下行到当前行之间的整段 iid（含两端），用于拖拽拉框多选。"""
        children = tree.get_children()
        try:
            a = children.index(start_iid)
            b = children.index(end_iid)
        except ValueError:
            return ()
        lo, hi = sorted((a, b))
        return tuple(children[lo:hi + 1])

    def _select_range(self, tree: ttk.Treeview, start_iid: str, end_iid: str) -> None:
        """选中起点到终点之间的整段行。"""
        rng = self._range_iids(tree, start_iid, end_iid)
        if rng:
            tree.selection_set(rng)

    # ---------- 资源管理器式拉框圈选 ----------
    # 覆盖层是一块只跟随拉框矩形大小的浅色画布（不是铺满整树的不透明面板），
    # 框内浅色填充 + 蓝色虚线边，和文件管理器的拉框观感一致；框外列表行完全不受影响。
    def _ensure_band(self, tree: ttk.Treeview) -> tk.Canvas:
        """为一棵树准备拉框覆盖层画布（拖拽时才放置，平时隐藏）。"""
        band = getattr(tree, "_band", None)
        if band is None:
            band = tk.Canvas(
                tree.master, highlightthickness=0, bd=0, takefocus=0,
                bg=self._band_fill,
            )
            band.create_rectangle(
                0, 0, 0, 0, outline=self._band_edge, dash=(3, 2), width=1)
            band.place_forget()
            tree._band = band
        return band

    @staticmethod
    def _band_hit_rows(tree: ttk.Treeview, x0: int, y0: int, x1: int, y1: int) -> list[str]:
        """和矩形框相交的所有行（含仅擦到边的）。"""
        rx0, ry0 = min(x0, x1), min(y0, y1)
        rx1, ry1 = max(x0, x1), max(y0, y1)
        hits: list[str] = []
        for iid in tree.get_children():
            box = tree.bbox(iid)
            if not box:
                continue
            bx, by, bw, bh = box
            if bx < rx1 and bx + bw > rx0 and by < ry1 and by + bh > ry0:
                hits.append(iid)
        return hits

    def _band_show(self, tree: ttk.Treeview, x0: int, y0: int, x1: int, y1: int) -> None:
        band = self._ensure_band(tree)
        rx0, ry0 = min(x0, x1), min(y0, y1)
        rx1, ry1 = max(x0, x1), max(y0, y1)
        w, h = max(1, rx1 - rx0), max(1, ry1 - ry0)
        band.configure(bg=self._band_fill, width=w, height=h)
        band.place(x=rx0, y=ry0, width=w, height=h)
        band.coords(band.find_all()[0], 0, 0, w, h)

    def _band_hide(self, tree: ttk.Treeview) -> None:
        band = getattr(tree, "_band", None)
        if band is not None:
            band.place_forget()

    def on_tree_press(self, event: tk.Event) -> None:
        """记下按下位置，拖动与否等 mouse motion 时再判断。"""
        self._drag_press_item = self.tree.identify_row(event.y)
        self._drag_press_y = event.y
        self._drag_press_x = event.x
        self._drag_active = False
        self._drag_indices = []
        self._drag_order = []
        # 按下的这一行本来就在选中区里 → 拖动是「整块换顺序」；
        # 不在选中区 → 拖动是「拉框多选」，两条手势不能混。
        self._drag_press_selected = bool(
            self._drag_press_item in self.tree.selection())
        self._range_active = False
        # 点在空白处：清掉现有选择（和资源管理器一致）
        if not self._drag_press_item:
            self.tree.selection_set()

    def on_tree_motion(self, event: tk.Event) -> None:
        """按住行拖动：在已选行上拖动 → 实时预览新顺序；在未选行/空白处拖动 → 拉框多选。"""
        # 按下时这一行不在选中区：拖拽是拉框圈选，不动素材顺序
        if not self._drag_press_selected:
            x0, y0 = self._drag_press_x, self._drag_press_y
            if abs(event.y - y0) < 4 and abs(event.x - x0) < 4:
                return
            hits = self._band_hit_rows(self.tree, x0, y0, event.x, event.y)
            self._band_show(self.tree, x0, y0, event.x, event.y)
            self.tree.selection_set(hits)
            self._range_active = True
            return
        # 队列在跑时也允许拖动：左侧列表是下一批素材，排序不影响正在执行的任务
        if getattr(self, "busy", False) and not self.queue_running:
            return
        if not self._drag_active:
            if abs(event.y - self._drag_press_y) < 6 and abs(event.x - self._drag_press_x) < 6:
                return
            selected = sorted(int(i) - 1 for i in self.tree.selection())
            selected = [i for i in selected if 0 <= i < len(self.paths)]
            if not selected:
                pressed = int(self._drag_press_item) - 1
                selected = [pressed] if 0 <= pressed < len(self.paths) else []
            if not selected:
                return
            self._drag_indices = selected
            self._drag_active = True
            self.tree.configure(cursor="hand2")
        visual_pos = self._drop_position(event.y)
        if visual_pos is None:
            return
        order = self._compute_drag_order(visual_pos)
        if order == self._drag_order:
            return
        self._drag_order = order
        self._apply_drag_preview(order)

    def on_tree_release(self, event: tk.Event) -> None:
        """松手：把预览出来的顺序写回素材列表。"""
        was_active = self._drag_active
        dragged = list(self._drag_indices)
        self._drag_active = False
        self._range_active = False
        self._band_hide(self.tree)
        self._drag_press_item = ""
        self._drag_indices = []
        self._drag_order = []
        try:
            self.tree.configure(cursor="")
        except tk.TclError:
            pass
        if not was_active:
            return
        order = [int(i) - 1 for i in self.tree.get_children()]
        if not order or order == list(range(len(self.paths))):
            self.refresh_list()
            return
        picked = [i for i in order if i in set(dragged)]
        self.paths = [self.paths[i] for i in order]
        self.refresh_list()
        for original in picked:
            if original in order:
                self.tree.selection_add(str(order.index(original) + 1))
        self.append_log("已按拖动调整素材顺序。")

    def _drop_position(self, y: int) -> int | None:
        """光标所在位置对应的视觉插入点（0 = 最前，末尾 = len）。"""
        row = self.tree.identify_row(y)
        if not row:
            return len(self.paths)
        bbox = self.tree.bbox(row)
        if not bbox:
            return None
        _x, top, _w, height = bbox
        visual = [int(i) - 1 for i in self.tree.get_children()]
        try:
            position = visual.index(int(row) - 1)
        except ValueError:
            return None
        # 落在行的下半部分 → 插到这一行后面
        if y > top + height / 2:
            position += 1
        return position

    def _compute_drag_order(self, visual_pos: int) -> list[int]:
        """算出拖动后的新顺序（元素是原始下标）。"""
        visual = [int(i) - 1 for i in self.tree.get_children()]
        if not visual:
            return list(range(len(self.paths)))
        dragged = set(self._drag_indices)
        rest = [i for i in visual if i not in dragged]
        block = [i for i in visual if i in dragged]
        position = sum(1 for i in visual[:visual_pos] if i not in dragged)
        return rest[:position] + block + rest[position:]

    def _apply_drag_preview(self, order: list[int]) -> None:
        """把新顺序实时反映到列表上（只动显示，松手才写回数据）。"""
        for position, original in enumerate(order):
            try:
                self.tree.move(str(original + 1), "", position)
            except tk.TclError:
                return
        for position, original in enumerate(order):
            try:
                self.tree.set(str(original + 1), "index", position + 1)
            except tk.TclError:
                pass

    def sort_by_name(self) -> None:
        """按文件名升序：与 Windows 资源管理器一致的自然序（1 → 2 → 10）。"""
        self.paths.sort(key=functools.cmp_to_key(natural_cmp_paths))
        self.refresh_list()
        self.append_log(f"已按文件名升序排列（{len(self.paths)} 个视频）。")

    def sort_by_mtime(self) -> None:
        """按修改时间排序：新的在前（近 → 远），同一时刻按文件名升序。"""
        def mtime(path: str) -> float:
            try:
                return Path(path).stat().st_mtime
            except OSError:
                return 0.0

        # 先按名称升序，再按时间降序稳定排序，时间相同的保持名称顺序
        self.paths.sort(key=functools.cmp_to_key(natural_cmp_paths))
        self.paths.sort(key=mtime, reverse=True)
        self.refresh_list()
        self.append_log(f"已按修改时间排序，最新的排在前面（{len(self.paths)} 个视频）。")

    def _on_tree_hover(self, event) -> None:
        """鼠标停在某个素材上时，若它设了裁剪区间就提示出来。"""
        try:
            iid = self.tree.identify_row(event.y)
            index = int(iid) - 1 if iid else -1
        except (tk.TclError, ValueError):
            index = -1
        text = ""
        if 0 <= index < len(self.paths):
            path = self.paths[index]
            if self.trims.get(path):
                text = "裁剪：" + self._trim_text(path, self.infos.get(path))
        if text:
            self._show_trim_tip(text, event.x_root, event.y_root)
        else:
            self._hide_trim_tip()

    def _attach_tip(self, widget: tk.Widget, text: str) -> None:
        """给按钮/开关挂轻量悬停气泡：进入延迟片刻显示，离开或按下即隐藏。"""
        if not text:
            return
        widget.bind("<Enter>", lambda _e: self._schedule_btn_tip(text))
        widget.bind("<Leave>", lambda _e: self._hide_btn_tip())
        widget.bind("<ButtonPress>", lambda _e: self._hide_btn_tip())

    def _schedule_btn_tip(self, text: str) -> None:
        self._cancel_btn_tip_after()
        self._btn_tip_after = self.root.after(350, lambda: self._show_btn_tip(text))

    def _cancel_btn_tip_after(self) -> None:
        if self._btn_tip_after is not None:
            try:
                self.root.after_cancel(self._btn_tip_after)
            except tk.TclError:
                pass
        self._btn_tip_after = None

    def _show_btn_tip(self, text: str) -> None:
        self._cancel_btn_tip_after()
        tip = self._btn_tip
        try:
            alive = tip is not None and tip.winfo_exists()
        except tk.TclError:
            alive = False
        if not alive:
            var = tk.StringVar()
            tip = tk.Toplevel(self.root)
            tip.wm_overrideredirect(True)
            try:
                tip.attributes("-topmost", True)
            except tk.TclError:
                pass
            tk.Label(
                tip, textvariable=var, justify=tk.LEFT, background="#ffffe1",
                relief=tk.SOLID, borderwidth=1, padding=(6, 4),
            ).pack()
            self._btn_tip_var = var
            self._btn_tip = tip
        if self._btn_tip_var is not None:
            self._btn_tip_var.set(text)
        try:
            x = self.root.winfo_pointerx()
            y = self.root.winfo_pointery()
            self._btn_tip.geometry(f"+{x + 14}+{y + 20}")
        except tk.TclError:
            pass

    def _hide_btn_tip(self) -> None:
        self._cancel_btn_tip_after()
        tip = self._btn_tip
        if tip is None:
            return
        try:
            tip.destroy()
        except tk.TclError:
            pass
        self._btn_tip = None
        self._btn_tip_var = None

    def _show_trim_tip(self, text: str, x: int, y: int) -> None:
        tip = getattr(self, "_trim_tip", None)
        try:
            alive = tip is not None and tip.winfo_exists()
        except tk.TclError:
            alive = False
        if not alive:
            var = tk.StringVar()
            tip = tk.Toplevel(self.root)
            tip.wm_overrideredirect(True)
            try:
                tip.attributes("-topmost", True)
            except tk.TclError:
                pass
            tk.Label(
                tip, textvariable=var, justify=tk.LEFT, background="#ffffe1",
                relief=tk.SOLID, borderwidth=1,
            ).pack()
            self._trim_tip_var = var
            self._trim_tip = tip
        if self._trim_tip_var is not None:
            self._trim_tip_var.set(text)
        try:
            self._trim_tip.geometry(f"+{x + 14}+{y + 18}")
        except tk.TclError:
            pass

    def _hide_trim_tip(self) -> None:
        tip = getattr(self, "_trim_tip", None)
        if tip is None:
            return
        try:
            tip.destroy()
        except tk.TclError:
            pass
        self._trim_tip = None

    def _row_values(self, path: str, index: int) -> tuple:
        """一行的显示内容：序号、文件名、时长、大小(容器/实际)、编码。"""
        info = self.infos.get(path)
        report = self.health.get(path)
        try:
            size_text = format_size(Path(path).stat().st_size)
        except OSError:
            size_text = "-"
        if report is not None and not report.ok:
            # 体检发现的问题优先显示，避免用户按容器声称的时长做判断
            duration_text = f"⚠ {report.label}"
        elif info:
            # 截断/损坏的文件只标真实可读时长，避免用户按容器声称的时长做判断
            duration_text = format_time(info.real_duration)
            if info.truncated:
                duration_text = "⚠" + duration_text
        elif path in self.probe_errors:
            duration_text = "⚠ 探测失败"
        else:
            duration_text = "探测中"
        if report is not None and not report.ok:
            codec_text = report.detail or report.label
        elif info:
            codec_text = info.codec_label
        else:
            codec_text = "文件未写完/损坏" if path in self.probe_errors else "-"
        # 裁剪区间不再单独占一列（太占地方），改成文件名前的剪刀标记；
        # 具体区间右键「设置裁剪区间…」里看，鼠标悬停也有提示。
        name_text = Path(path).name
        if self.trims.get(path):
            name_text = "✂ " + name_text
        return (
            "",
            index,
            name_text,
            duration_text,
            info.size_label if info else "-",
            size_text,
            codec_text,
        )

    def _trim_text(self, path: str, info) -> str:
        """裁剪区间的可读文本：00:01:53:03-00:02:05:10；没设置返回空串。

        不再单独占一列，改成悬停提示和状态栏用。
        """
        pair = self.trims.get(path)
        if not pair:
            return ""
        start = max(0.0, float(pair[0] or 0.0))
        end = float(pair[1] or 0.0)
        total = (info.video_duration or info.duration) if info else 0.0
        fps = info.time_fps if info else 25.0
        if end <= 0 or (total and end > total):
            end = total or end
        if not end:
            return f"{format_timecode(start, fps)}-到尾"
        return f"{format_timecode(start, fps)}-{format_timecode(end, fps)}"

    def _selected_paths(self) -> list[str]:
        """当前选中的行对应的素材路径。"""
        result: list[str] = []
        for iid in self.tree.selection():
            try:
                index = int(iid) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(self.paths):
                result.append(self.paths[index])
        return result

    def _restore_selection(self, paths: list[str]) -> None:
        """按路径恢复选中行：增删/排序之后仍然选中同一个文件。"""
        if not paths:
            return
        wanted = set(paths)
        targets = [str(i) for i, p in enumerate(self.paths, start=1) if p in wanted]
        if not targets:
            return
        try:
            self.tree.selection_set(targets)
        except tk.TclError:
            pass

    # ---------- P1-1 缩略图懒加载 ----------
    def _thumb_cache_dir(self) -> str:
        if not self._thumb_dir:
            self._thumb_dir = tempfile.mkdtemp(prefix="vm_thumb_")
        return self._thumb_dir

    def toggle_thumbs(self) -> None:
        if self.thumbs_enabled.get():
            self._ensure_thumb_worker()
            self._enqueue_thumbs()
        else:
            with self._thumb_lock:
                self._thumb_queue.clear()
                self._thumb_pending.clear()
            self._thumbs.clear()
            for iid in self.tree.get_children():
                self.tree.item(iid, image="")
            self.refresh_list()

    def _ensure_thumb_worker(self) -> None:
        if self._thumb_worker_started:
            return
        self._thumb_worker_started = True
        threading.Thread(target=self._thumb_worker, daemon=True).start()

    def _enqueue_thumbs(self) -> None:
        if not self.thumbs_enabled.get():
            return
        with self._thumb_lock:
            for path in self.paths:
                if path in self._thumbs or path in self._thumb_pending:
                    continue
                self._thumb_pending.add(path)
                self._thumb_queue.append(path)

    def _thumb_worker(self) -> None:
        while True:
            with self._thumb_lock:
                path = self._thumb_queue.popleft() if self._thumb_queue else None
            if path is None:
                time.sleep(0.2)
                continue
            if path not in self.paths:
                with self._thumb_lock:
                    self._thumb_pending.discard(path)
                continue
            png = self._extract_thumb(path)
            self.root.after(0, lambda p=path, img=png: self._apply_thumb(p, img))

    def _extract_thumb(self, src: str) -> str | None:
        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        if not ffmpeg:
            return None
        info = self.infos.get(src)
        total = (info.video_duration or info.duration) if info else 0.0
        seek = max(0.5, total * 0.1) if total > 1 else 0.0
        out = Path(self._thumb_cache_dir()) / (str(abs(hash(src))) + ".png")
        cmd = [
            ffmpeg, "-y", "-loglevel", "error", "-nostdin",
            "-ss", f"{seek:.2f}", "-i", src, "-frames:v", "1",
            "-vf", "scale=176:99:force_original_aspect_ratio=decrease",
            "-f", "image2", str(out),
        ]
        try:
            rc, _ = run_ffmpeg_step(cmd)
            if rc == 0 and out.is_file():
                return str(out)
        except Exception as exc:  # noqa: BLE001
            record_exception(exc, f"缩略图 {Path(src).name}")
            return None
        return None

    def _apply_thumb(self, path: str, png: str | None) -> None:
        with self._thumb_lock:
            self._thumb_pending.discard(path)
        if not self.thumbs_enabled.get() or path not in self.paths:
            return
        if not png:
            return
        try:
            img = tk.PhotoImage(file=png)
        except tk.TclError:
            return
        self._thumbs[path] = img
        iid = str(self.paths.index(path) + 1)
        try:
            self.tree.item(iid, image=img)
        except tk.TclError:
            pass

    def _apply_cached_thumbs(self) -> None:
        if not self.thumbs_enabled.get():
            return
        for index, path in enumerate(self.paths, start=1):
            img = self._thumbs.get(path)
            if img is None:
                continue
            try:
                self.tree.item(str(index), image=img)
            except tk.TclError:
                pass

    def refresh_list(self) -> None:
        """重绘素材列表。

        体检期间每出一个结果就会重绘一次（节流到 120ms 一次）。
        早先这里是「删光全部行再逐行插入」，每 120ms 冲一次选中状态，
        用户在体检过程中根本选不中、也移除不了素材。
        现在顺序没变时只更新变化的单元格（选中状态天然保留），
        顺序变了才重建行，并按路径把选中行恢复回来。
        """
        paths = self.paths
        rows = [self._row_values(path, index) for index, path in enumerate(paths, start=1)]
        existing = list(self.tree.get_children())
        expected_ids = [str(i) for i in range(1, len(paths) + 1)]

        if self._row_paths == paths and existing == expected_ids:
            # 行序没变：只改单元格，不动行本身，选中状态自然保留
            for index, values in enumerate(rows, start=1):
                iid = str(index)
                try:
                    current = tuple(str(v) for v in self.tree.item(iid, "values"))
                except tk.TclError:
                    break
                if current != tuple(str(v) for v in values):
                    self.tree.item(iid, values=values)
        else:
            selected = self._selected_paths()
            for item in existing:
                self.tree.delete(item)
            for index, values in enumerate(rows, start=1):
                self.tree.insert("", "end", iid=str(index), values=values)
            self._row_paths = list(paths)
            self._restore_selection(selected)
            self._apply_cached_thumbs()

        self.list_count_label.configure(text=f"{len(paths)} 个视频")
        self.refresh_summary()
        self.update_probe_state()
        self._enqueue_thumbs()

    def refresh_summary(self) -> None:
        count = len(self.paths)
        if count == 0:
            self.summary_var.set("素材汇总：0 个视频 · 总时长 - · 总大小 -")
            self.compare_var.set("合并后对比：尚未合并")
            self.list_signature = ()
            return
        sizes = total_source_size(self.paths)
        known = [self.infos[p] for p in self.paths if self.infos.get(p) is not None]
        duration = sum(info.real_duration for info in known)
        declared = sum(info.video_duration or info.duration for info in known)
        broken = [i for i in known if i.truncated]
        failed = [p for p in self.paths if p in self.probe_errors]
        unhealthy = [
            p for p in self.paths
            if self.health.get(p) is not None and not self.health[p].ok
        ]
        pending = f"（已探测 {len(known)}/{count}）" if len(known) < count else ""
        bad = list({p: None for p in failed + unhealthy})  # 去重并集
        if bad:
            summary = (
                f"素材汇总：{count} 个视频 · 总大小 {format_size(sizes)}"
                f" · ⚠ {len(bad)} 个未通过体检（{Path(bad[0]).name}）"
            )
        elif broken:
            summary = (
                f"素材汇总：{count} 个视频 · 总时长 {format_time(duration)}"
                f"（声称 {format_time(declared)}）· 总大小 {format_size(sizes)}"
                f" · ⚠ {len(broken)} 个源文件不完整"
            )
        else:
            summary = (
                f"素材汇总：{count} 个视频 · 总时长 {format_time(duration)}{pending}"
                f" · 总大小 {format_size(sizes)}"
            )
        self.summary_var.set(summary)
        signature = tuple(self.paths)
        if signature != self.list_signature:
            self.compare_var.set("合并后对比：列表已变更，请重新合并")
            self.list_signature = signature

    def confirm_truncated_sources(self, gaps: list[tuple[str, int, float]]) -> bool:
        """合并前提示：部分源文件内容不完整（下载未完成或已损坏）。"""
        total_frames = sum(item[1] for item in gaps)
        total_seconds = sum(item[2] for item in gaps)
        lines = [
            "检测到以下源文件内容不完整（下载未完成或文件已损坏）：",
            "",
        ]
        for name, frames, seconds in gaps:
            lines.append(f"  • {name}：缺少 {frames} 帧（约 {seconds:.1f} 秒）")
        lines += [
            "",
            f"合计缺少 {total_frames} 帧 / {total_seconds:.1f} 秒内容。",
            "合并结果会在对应位置留下空白，且无法恢复缺失的画面。",
            "",
            "建议先重新下载这些文件再合并。",
        ]
        self.append_log(
            f"⚠ 源文件不完整：{len(gaps)} 个文件共缺少 {total_frames} 帧 / {total_seconds:.1f} 秒"
        )
        for name, frames, seconds in gaps:
            self.append_log(f"  {name}：缺少 {frames} 帧（约 {seconds:.1f} 秒）")
        return bool(messagebox.askyesno(
            "源文件不完整",
            "\n".join(lines),
            icon="warning",
        ))

    def _show_precheck(
        self,
        infos: list[MediaInfo],
        mode: str,
        reencoded: list[int],
        flags: list[tuple[bool, str]],
        crf: int,
        use_nvenc: bool,
        source_size: int,
        expected_duration: float,
        trim_note: str = "",
    ) -> bool:
        """合并前一次性确认：片段、预计大小/耗时、重编码清单。"""
        est_bytes, est_seconds, notes = estimate_output(
            infos, mode, reencoded, crf, use_nvenc, self.ssd_var.get()
        )
        win = tk.Toplevel(self.root)
        win.title("合并前预检")
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(16, 14))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="合并前预检", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body, text="请确认片段与设置，再开始长时间任务。", style="Hint.TLabel"
        ).pack(anchor=tk.W, pady=(2, 10))

        grid = ttk.Frame(body)
        grid.pack(fill=tk.X)
        grid.columnconfigure(1, weight=1)
        if mode in REENCODE_MODES:
            encode_text = f"全部 {len(infos)} 段重编码为 {MODE_CODEC_LABEL[mode]}（CRF {crf}）"
        else:
            encode_text = f"{len(infos) - len(reencoded)} 段零损失 / {len(reencoded)} 段重编码"
        if self.auto_delete_var.get():
            source_action = "合并自检通过后，源素材将移入回收站（可从回收站恢复）"
        else:
            source_action = "保留源素材，不移入回收站"
        rows = [
            ("素材", f"{len(infos)} 段 · {format_time(expected_duration)} · {format_size(source_size)}"),
            ("预计输出", f"约 {format_size(est_bytes)}"),
            ("预计耗时", f"约 {format_time(est_seconds)}（粗略）"),
            ("编码处理", encode_text),
            ("章节", f"{len(infos)} 个，跳到每段起点"),
            ("源素材", source_action),
        ]
        if trim_note:
            rows.insert(1, ("裁剪", f"{trim_note}（{self._trim_mode_label()}）"))
        source_review = review_sources(infos)["summary"]
        if source_review:
            rows.append(("素材体检", source_review))
        for row, (key, value) in enumerate(rows):
            ttk.Label(grid, text=key, style="Hint.TLabel").grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(grid, text=value).grid(row=row, column=1, sticky="w", padx=(12, 0), pady=2)

        if reencoded:
            detail = "；".join(
                f"第 {i + 1} 段：{flags[i][1]}" for i in reencoded[:8] if i < len(flags)
            )
            if len(reencoded) > 8:
                detail += f" 等 {len(reencoded)} 段"
            ttk.Label(body, text="需要重编码的片段", style="Hint.TLabel").pack(anchor=tk.W, pady=(12, 0))
            ttk.Label(body, text=detail, wraplength=460, justify=tk.LEFT).pack(anchor=tk.W)

        ttk.Label(
            body,
            text="\n".join("• " + note for note in notes),
            style="Hint.TLabel", wraplength=460, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(10, 0))

        result = {"ok": False}

        def confirm() -> None:
            result["ok"] = True
            win.destroy()

        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(btn_row, text="取消", command=win.destroy, width=10).pack(side=tk.RIGHT)
        ttk.Button(
            btn_row, text="开始合并", command=confirm,
            style="Accent.TButton", width=12,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        self._center_toplevel(win)
        win.grab_set()
        self.root.wait_window(win)
        return result["ok"]

    def start_probe(self, force: bool = False) -> None:
        """并行体检所有素材：等下载完成 → 探测信息 → 判定完整性。

        force=True 时忽略缓存，对所有文件重新体检（"重新体检"按钮）。
        """
        ffprobe = find_binary("ffprobe", str(Path(self.ffmpeg_var.get()).with_name("ffprobe.exe")) if self.ffmpeg_var.get() else None)
        if not ffprobe:
            self.append_log("未找到 ffprobe，无法读取视频信息。")
            # 标记为已体检失败：否则素材会永远卡在「未体检」，把合并入口堵死
            for path in list(self.paths):
                self.probe_errors[path] = "未找到 ffprobe，请先在设置里指定 FFmpeg 路径"
                self.probe_pending.discard(path)
            self.probe_running = False
            self.refresh_list()
            return
        self.probe_generation += 1
        generation = self.probe_generation
        paths = list(self.paths)
        # 重新体检时清除旧记录，避免已修复的文件仍显示异常。
        for stale in list(self.probe_errors):
            if stale not in paths:
                self.probe_errors.pop(stale, None)
        for stale in list(self.health):
            if stale not in paths:
                self.health.pop(stale, None)
        wait_download = self.wait_download_var.get()
        deep = self.deep_probe_var.get()

        # 内容没变过的文件沿用上次结果：连续添加多个文件夹时不必反复探测。
        pending: list[str] = []
        reused = 0
        for path in paths:
            signature = file_signature(path)
            cached = (
                not force
                and signature is not None
                and self.probe_signatures.get(path) == signature
                and (path in self.infos or path in self.probe_errors)
            )
            if cached:
                reused += 1
                continue
            pending.append(path)
        if reused:
            self.append_log(f"沿用上次结果：{reused} 个文件内容未变化，跳过重复探测。")
        if not pending:
            self.probe_running = False
            self.probe_pending.clear()
            self.refresh_list()
            self.update_probe_state()
            return

        def probe_one(path: str):
            """返回 (路径, 信息, 错误文本, 体检报告)。"""
            if wait_download:
                # 文件可能还在下载：等它写完再体检，避免把半成品当成坏文件。
                try:
                    report = wait_for_file_ready(
                        path, ffprobe, timeout=300.0, interval=2.0, deep=deep,
                        on_wait=lambda left: events.put(
                            ("log", f"等待下载完成：{Path(path).name}（剩余约 {left:.0f} 秒）")
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    record_exception(exc, f"等待就绪 {Path(path).name}")
                    return path, None, str(exc), None
                if not report.ok:
                    return path, None, report.detail, report
            try:
                info = probe(path, ffprobe)
            except Exception as exc:  # noqa: BLE001
                record_exception(exc, f"探测 {Path(path).name}")
                text = str(exc)
                lowered = text.lower()
                detail = ""
                if "moov atom not found" in lowered or "invalid data" in lowered:
                    detail = "缺少 moov 索引，文件未写完"
                elif text.strip():
                    detail = text.strip().splitlines()[-1][:120]
                else:
                    detail = "探测失败"
                return path, None, detail, HealthReport(path, HealthStatus.INCOMPLETE, detail)
            # 体检：完好的文件走尾部快速预检，可疑的才做逐包全量统计。
            report = check_file_health(path, ffprobe, deep=deep, info=info)
            if not report.ok:
                return path, info, report.detail, report
            return path, info, "", report

        # 工作线程只往队列里塞消息，界面更新一律回到主线程做：
        # 从子线程直接调 root.after 会碰到 "main thread is not in main loop"。
        events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        # 本轮还有哪些素材没体检完：没出结果之前禁止合并/分组
        self.probe_running = True
        self.probe_pending = set(pending)
        self.update_probe_state()

        def worker() -> None:
            # 并行探测：多段素材同时 ffprobe，列表大时明显快于串行。
            workers = max(1, min(8, (os.cpu_count() or 4)))
            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for path, info, exc, report in pool.map(probe_one, pending):
                        if generation != self.probe_generation:
                            return
                        events.put(("probe", (path, info, exc or "", report)))
            finally:
                events.put(("stop", None))

        def pump() -> None:
            """主线程里的消息泵：取出探测结果并刷新界面。"""
            finished = False
            while True:
                try:
                    kind, payload = events.get_nowait()
                except queue.Empty:
                    break
                if kind == "stop":
                    finished = True
                    break
                if kind == "log":
                    self.append_log(str(payload))
                    continue
                path, info, exc, report = payload  # type: ignore[misc]
                if generation != self.probe_generation:
                    continue
                if path not in self.paths:
                    renamed_to = self._probe_renames.pop(path, "")
                    if renamed_to and renamed_to in self.paths:
                        # 文件刚被改过名：结论转到新路径上继续用
                        path = renamed_to
                    else:
                        # 文件已被移出列表：结论不再需要，但要从待完成集合里清掉
                        self.probe_pending.discard(path)
                        continue
                if exc:
                    self.append_log(f"探测失败：{Path(path).name} — {exc}")
                self.on_probed(generation, path, info, exc, report)
            self.schedule_refresh()
            if finished and generation == self.probe_generation:
                # 本轮体检结束：清掉未完成标记，恢复合并/分组的可用状态
                self.probe_running = False
                self.probe_pending.clear()
                self.update_probe_state()
                # 体检完了就自动续跑用户之前登记的操作
                if not self.unprobed_paths():
                    self.root.after(120, self._run_deferred_action)
            elif not finished and generation == self.probe_generation:
                self.root.after(60, pump)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(60, pump)

    def schedule_refresh(self) -> None:
        """节流刷新列表：探测期间每 120ms 最多重绘一次。

        探测每完成一个文件就整表重建一次的话，N 个文件会重绘 N 次，
        列表越长越慢（O(N²)）。
        """
        if self._refresh_pending:
            return
        self._refresh_pending = True
        self.root.after(120, self._flush_refresh)

    def _flush_refresh(self) -> None:
        self._refresh_pending = False
        self.refresh_list()

    # ---------- 探测状态守卫 ----------
    def unprobed_paths(self) -> list[str]:
        """还没体检出结论的素材。

        两种算没完成：
        - 正在体检（含「重新体检」重跑中的文件，旧结果不算数）
        - 既没有探测信息、也没有错误结论（从没体检过）
        """
        result = []
        for path in self.paths:
            if path in self.probe_pending:
                result.append(path)
                continue
            if path in self.infos or path in self.probe_errors:
                continue
            result.append(path)
        return result

    def ensure_probe_ready(self, action: str) -> bool:
        """合并 / 自动分组前的前置检查：素材没体检完就不放行。

        没有体检结果时合并可能拿到错误的时长、帧数和编码参数，
        结果就是成品缺帧或黑屏。这里给出明确提示，而不是让用户干等。

        体检正在进行时，用户可以选「等待完成」——体检结束后自动继续
        刚才的操作，不用再点一次。
        """
        pending = self.unprobed_paths()
        if not pending:
            return True

        names = "\n".join(f"· {Path(p).name}" for p in pending[:8])
        if len(pending) > 8:
            names += f"\n… 另有 {len(pending) - 8} 个"

        if self.probe_running:
            detail = (
                f"还有 {len(pending)} 个素材正在体检中。\n\n{names}\n\n"
                "可以等体检完成后自动继续，也可以稍后手动操作。"
            )
            wait = messagebox.askyesno(
                "素材尚未体检完成",
                f"无法{action}。\n\n{detail}\n\n是否等待体检完成后自动继续{action}？",
                icon="info",
            )
            self.append_log(f"⛔ {action}已暂缓：{len(pending)} 个素材尚未体检完成。")
            if wait:
                self._resume_after_probe(action)
            return False

        detail = (
            f"还有 {len(pending)} 个素材没有体检结果。\n\n{names}\n\n"
            "请先点「重新体检」完成体检，再执行该操作。"
        )
        messagebox.showwarning("素材尚未体检完成", f"无法{action}。\n\n{detail}")
        self.append_log(f"⛔ {action}已阻止：{len(pending)} 个素材尚未体检完成。")
        return False

    def _resume_after_probe(self, action: str) -> None:
        """登记待续操作：体检全部完成后自动执行。"""
        self._deferred_action = action
        self.append_log(f"已登记：体检完成后自动继续{action}。")

    def _run_deferred_action(self) -> None:
        """体检全部完成后的续跑。"""
        action = self._deferred_action
        self._deferred_action = ""
        if not action:
            return
        # 排队期间用户可能改了列表，这里重新确认一次
        if self.unprobed_paths():
            self.append_log(f"⚠ 体检已完成，但仍有素材未出结果，未自动继续{action}。")
            self.update_probe_state()
            return
        self.append_log(f"体检完成，自动继续{action}。")
        if action == "合并":
            self.start_merge()
        elif action == "加入队列":
            self.enqueue_task()
        elif action == "自动分组合并":
            self.auto_group_merge()

    def update_probe_state(self) -> None:
        """按体检状态刷新提示文案。"""
        pending = self.unprobed_paths()
        if not pending:
            self.probe_hint_var.set("")
            return
        if self.probe_running:
            done = len(self.paths) - len(pending)
            self.probe_hint_var.set(f"⏳ 体检中 {done}/{len(self.paths)}，完成后才能合并")
        else:
            self.probe_hint_var.set(f"⚠ {len(pending)} 个素材未体检，暂不可合并")

    def on_probed(
        self, generation: int, path: str, info: MediaInfo | None,
        error: str = "", report: HealthReport | None = None,
    ) -> None:
        if generation != self.probe_generation or path not in self.paths:
            return
        self.infos[path] = info
        signature = file_signature(path)
        if signature is not None:
            self.probe_signatures[path] = signature
        if error:
            self.probe_errors[path] = error
        else:
            self.probe_errors.pop(path, None)
        if report is not None:
            self.health[path] = report
        # 这个文件的体检有结论了（成功或失败），不再算「未完成」
        self.probe_pending.discard(path)
        self.schedule_refresh()
        self.update_probe_state()

    def choose_output(self) -> None:
        is_playlist = self.mode_var.get() == "playlist"
        suffix = ".m3u" if is_playlist else ".mp4"
        default_name = "播放列表.m3u" if is_playlist else "合并视频.mp4"
        path = filedialog.asksaveasfilename(
            title="播放列表文件" if is_playlist else "输出 MP4 文件",
            defaultextension=suffix,
            filetypes=[("播放列表", "*.m3u;*.m3u8")] if is_playlist else [("MP4 视频", "*.mp4")],
            initialfile=Path(self.output_var.get()).name or default_name,
            initialdir=str(Path(self.output_var.get()).parent) if self.output_var.get() else str(BASE_DIR),
        )
        if path:
            # 用户自己选的文件名：内容一改，trace 自动把它记为自定义名
            self.output_var.set(path if path.lower().endswith(suffix) else path + suffix)

    def open_output_folder(self) -> None:
        output = self.output_var.get().strip()
        if not output:
            return
        output_path = Path(output)
        folder = output_path.parent
        if not folder.is_dir():
            return
        if os.name == "nt" and output_path.is_file():
            try:
                # 打开资源管理器并选中输出文件，而不是只打开目录
                subprocess.run(["explorer", "/select,", str(output_path)], check=False)
                return
            except OSError:
                pass
        os.startfile(str(folder))  # noqa: S606 - explicit user action in desktop GUI

    def start_playlist(self, infos: list[MediaInfo]) -> None:
        output = self.output_var.get().strip()
        if not output:
            messagebox.showwarning("缺少输出路径", "请指定播放列表文件（.m3u）。")
            return
        if not output.lower().endswith((".m3u", ".m3u8")):
            output += ".m3u"
            self.output_var.set(output)
        if Path(output).exists() and not messagebox.askyesno(
            "覆盖文件", f"文件已存在，是否覆盖？\n{output}"
        ):
            return
        try:
            count = write_playlist(self.paths, infos, output)
        except OSError as exc:
            messagebox.showerror("生成失败", str(exc))
            return
        size = Path(output).stat().st_size
        summary = (
            f"播放列表：{output}\n"
            f"{count} 段 · {format_size(size)} · 零复制秒级生成\n"
            "画质即原片本身（完全无损）。用 PotPlayer / VLC / mpv 打开即可连续播放。"
        )
        self.status_var.set(f"播放列表已生成（{count} 段）")
        self.compare_var.set(summary)
        self.append_log(summary)
        self.config.update({
            "ffmpeg": self.ffmpeg_var.get(), "mode": "playlist",
            "open_folder": self.open_folder_var.get(),
        })
        save_config(self.config)
        if self.open_folder_var.get():
            self.open_output_folder()
        messagebox.showinfo("播放列表已生成", summary)

    def collect_infos(self, ffprobe: str) -> list[MediaInfo] | None:
        """拿到所有素材的 MediaInfo（优先复用探测缓存）。

        缓存里没有的（比如用户赶在体检完成前就点了合并）会并行补探测。
        返回 None 表示有文件探测失败（此时已弹出提示）。
        """
        deep = self.deep_probe_var.get()  # tk 变量只能在主线程读
        missing = [p for p in self.paths if self.infos.get(p) is None]
        if missing:
            workers = max(1, min(8, (os.cpu_count() or 4)))
            results: dict[str, tuple[MediaInfo | None, str, HealthReport | None]] = {}

            def one(path: str) -> None:
                try:
                    info = probe(path, ffprobe)
                except Exception as exc:  # noqa: BLE001
                    results[path] = (None, str(exc), None)
                    return
                report = check_file_health(path, ffprobe, deep=deep, info=info)
                results[path] = (info, "", report)

            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(one, missing))
            for path in missing:
                info, error, report = results.get(path, (None, "探测失败", None))
                if info is None:
                    messagebox.showerror("探测失败", f"{Path(path).name}\n{error}")
                    return None
                self.infos[path] = info
                if report is not None:
                    self.health[path] = report
                signature = file_signature(path)
                if signature is not None:
                    self.probe_signatures[path] = signature
        result: list[MediaInfo] = []
        for path in self.paths:
            info = self.infos.get(path)
            if info is None:
                return None
            result.append(info)
        return result

    def start_merge(self) -> None:
        if not self.paths:
            messagebox.showwarning("没有素材", "请先添加视频。")
            return
        if len(self.paths) < 2:
            # 单个视频没有可合并的内容，静默跳过，不弹窗打断
            self.append_log("只有 1 个视频，无需合并。")
            return
        # 体检没完成就拦住：没有真实时长/帧数，合并结果会缺帧或对不上
        if not self.ensure_probe_ready("合并"):
            return
        # 合并前按最终列表重算自动名：新增「剧名1-13 + 剧名14」这类素材后，
        # 输出名要反映它实际覆盖的集数（剧名1-14），而不是添加时的旧范围。
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        missing = [p for p in self.paths if not Path(p).is_file()]
        if missing:
            messagebox.showerror("文件不存在", f"以下文件已不存在：\n{missing[0]}")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary("ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请手动选择 ffmpeg.exe（同目录需要 ffprobe.exe）。")
            return
        self.ffmpeg_var.set(ffmpeg)

        infos = self.collect_infos(ffprobe)
        if infos is None:
            return

        # 可选片头/片尾：probe 后插到批次首尾，模板段纳入合并但不参与自动删除
        oc = self._collect_opening_closing(ffprobe)
        ordered_paths = oc["intro_paths"] + list(self.paths) + oc["outro_paths"]
        ordered_infos = oc["intro_infos"] + infos + oc["outro_infos"]
        if oc["protected"]:
            self.append_log(f"已加入片头/片尾模板 {len(oc['protected'])} 段，排在合集首尾。")

        # 源文件完整性检查：下载不全/损坏的文件，容器声称的帧数是假的，
        # 必须按"实际可读帧数"算预期结果，否则自检会误报成合并出错。
        source_gaps = collect_source_gaps(ordered_infos)
        if source_gaps and not self.confirm_truncated_sources(source_gaps):
            return

        mode = self.mode_var.get()
        if mode == "playlist":
            if any(self.trims.get(p) for p in self.paths):
                self.append_log(
                    "播放列表模式只生成文本清单，不执行裁剪；"
                    "需要截取片段请用「零损失」或「H264 重编码」模式。"
                )
            self.start_playlist(infos)
            return
        base_spec: dict = {}
        reencoded: list[int] = []
        flags: list[tuple[bool, str]] = []
        if mode == "lossless":
            unify = bool(self.unify_canvas_var.get())
            base_spec = select_base_spec(
                ordered_infos, unify_canvas=unify, canvas_ratio=self.canvas_ratio,
            )
            flags = [needs_reencode(info, base_spec) for info in ordered_infos]
            reencoded = [i for i, (need, _) in enumerate(flags) if need]
            hevc_risk, hevc_risk_reason = hevc_mixed_paramset_risk(
                ordered_infos, base_spec, reencoded,
            )
            self.append_log(
                f"逐段判定：基准编码 {base_spec['codec'].upper()}"
                f"（{len(ordered_infos)} 段中 {len(ordered_infos) - len(reencoded)} 段合规）。"
            )
            if base_spec.get("canvas"):
                ratio_note = ""
                if base_spec.get("canvas_ratio") and base_spec["canvas_ratio"] != "auto":
                    ratio_note = f"（按比例 {ratio_label(base_spec['canvas_ratio'])} 定）"
                self.append_log(
                    f"统一画面：{base_spec['width']}x{base_spec['height']}{ratio_note}，"
                    "尺寸/比例不同的片段等比缩放并补黑边（只重编码这些片段），"
                    "其余片段仍零损失直拼。"
                )
            if reencoded:
                details = "；".join(f"第 {i + 1} 段 {flags[i][1]}" for i in reencoded[:5])
                if len(reencoded) > 5:
                    details += f" 等 {len(reencoded)} 段"
                if hevc_risk:
                    self.append_log(
                        "  " + details + "。" + hevc_risk_reason
                        + " 本批将整片统一重编码为同一套参数集，不再保留外部原始段直拼，"
                        "以避免接缝处参考帧错乱导致的花屏/定格。"
                    )
                else:
                    self.append_log(
                        "  " + details + "。将只重编码这些片段，"
                        f"其余 {len(ordered_infos) - len(reencoded)} 个片段保持原始码流零损失。"
                    )
            else:
                self.append_log("  全部片段参数合规，直接流复制，画质零损失。")
            trailing = [i for i in ordered_infos if i.format_duration > i.video_duration + 0.5]
            if trailing:
                extra = sum(i.format_duration - i.video_duration for i in trailing)
                self.append_log(
                    f"检测到 {len(trailing)} 个视频的容器时长长于画面时长（累计 {extra:.1f} 秒），"
                    "已按画面时长定位拼接点，避免多出空白和拖动卡顿。"
                )
        elif mode in REENCODE_MODES:
            codec = MODE_CODEC[mode]
            base_spec = select_encode_spec(ordered_infos, codec=codec, canvas_ratio=self.canvas_ratio)
            codec_label = MODE_CODEC_LABEL[mode]
            self.append_log(
                f"{codec_label} 模式：{len(ordered_infos)} 个片段统一重编码为 "
                f"{base_spec['width']}x{base_spec['height']} {codec_label}，"
                "并完整保留每一帧的原始时间轴（不做帧率转换，不会丢帧）。"
            )

        output = self.output_var.get().strip()
        if not output:
            messagebox.showwarning("缺少输出路径", "请指定输出 MP4 文件。")
            return
        if not output.lower().endswith(".mp4"):
            output += ".mp4"
            self.output_var.set(output)
        # 归档开启：把输出放进本次批次的独立子目录
        if self.archive_var.get():
            folder = self.archive_folder()
            output = str(Path(folder) / Path(output).name)
            self.output_var.set(output)
        # 队列里已有任务占用同名输出时自动加后缀：两个任务不能同时写一个文件
        if self._output_taken(output):
            output = self._unique_output_path(output)
            self.output_var.set(output)
            self.append_log(f"输出名与队列中的其他任务重名，改用：{Path(output).name}")
        if any(Path(output).resolve() == Path(p).resolve() for p in ordered_paths):
            messagebox.showerror("路径冲突", "输出文件不能与任一输入视频相同。")
            return
        if Path(output).exists() and not messagebox.askyesno("覆盖文件", f"文件已存在，是否覆盖？\n{output}"):
            return
        Path(output).parent.mkdir(parents=True, exist_ok=True)

        # 空间预检：目标盘放不下就别开始，避免合并到一半失败
        source_size = total_source_size(ordered_paths)
        enough, space_msg = self.check_free_space(output, source_size)
        if not enough:
            messagebox.showerror("磁盘空间不足", build_error_text(ERR_DISK_FULL, space_msg))
            return

        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            crf = int(crf_text)
        except ValueError:
            crf = 16
        self.config.update({
            "ffmpeg": ffmpeg, "mode": self.mode_var.get(), "crf": crf,
            "preset": self.preset_var.get(), "open_folder": self.open_folder_var.get(),
            "ssd_workspace": self.ssd_var.get(), "ssd_dir": self.ssd_dir_var.get(),
        })
        save_config(self.config)

        expected_duration = expected_output_duration(ordered_infos)
        expected_frames = sum(info.real_frames for info in ordered_infos)
        nvenc = crf != 0 and has_nvenc(ffmpeg)

        # 裁剪：每个素材单独设的区间打包进任务，一路带到 worker 与队列文件；
        # 片头/片尾模板不裁，首尾补空区间。
        head_trims = [(0.0, 0.0)] * len(oc["intro_paths"])
        tail_trims = [(0.0, 0.0)] * len(oc["outro_paths"])
        trim_pairs = head_trims + [self._trim_pair(p) for p in self.paths] + tail_trims
        trim_note = self._trim_note(ordered_infos, trim_pairs)
        if trim_note:
            self.append_log(trim_note)

        if not self._show_precheck(
            ordered_infos, mode, reencoded, flags, crf, nvenc, source_size, expected_duration,
            trim_note=trim_note,
        ):
            return

        task = MergeTask(
            paths=ordered_paths, names=[Path(p).name for p in ordered_paths],
            output=output, mode=mode, crf=crf, preset=self.preset_var.get(),
            use_nvenc=nvenc, base_spec=base_spec, reencoded=reencoded,
            flags=flags, infos=list(ordered_infos),
            source_size=source_size, expected_duration=expected_duration,
            expected_frames=expected_frames, ssd_enabled=self.ssd_var.get(),
            ssd_dir=self.ssd_dir_var.get(), label=Path(output).name,
            ffmpeg=ffmpeg, ffprobe=ffprobe,
            source_gaps=source_gaps,
            trims=trim_pairs, trim_mode=self.trim_mode_var.get(),
            scale_mode="canvas" if base_spec.get("canvas") else "plain",
            unify_canvas=bool(self.unify_canvas_var.get()) if mode == "lossless" else False,
            canvas_ratio=self.canvas_ratio if mode == "lossless" else "auto",
            protected_paths=oc["protected"],
        )
        # 「开始合并」= 打包成一个任务直接进队列并立刻开跑：
        # 队列是长期台账，成功失败都能回看、重试、播放结果；
        # 跑的过程不锁界面，可以接着准备下一批。
        task.via_single = False
        task.status = "排队中"
        self.tasks.append(task)
        self._refresh_task_rows()
        self._save_tasks()
        self.append_log(
            f"已入队并开始：{task.label}（{len(task.paths)} 段）→ {task.output}"
        )
        # 任务已经把素材整份拷进自己身上，左侧列表交给下一批用
        self._clear_after_enqueue()
        self._ensure_queue()

    def _ensure_queue(self) -> None:
        """队列没在跑就拉起来（入队即执行，不需要再点「开始队列」）。"""
        if self.queue_running:
            # 已经在跑：调度器每 0.2 秒扫一次，新入队的任务会被自动接走
            self.status_var.set(f"队列运行中（{len(self._active_tasks())} 个在执行）")
            return
        if not any(t.status == "排队中" for t in self.tasks):
            return
        if getattr(self, "busy", False):
            # 有单任务（片段替换 / 播放列表）在独占，等它结束再拉起队列，
            # 不弹窗打断，用户也不用再点任何按钮。
            if not getattr(self, "_queue_retry_scheduled", False):
                self._queue_retry_scheduled = True
                self.status_var.set("已入队，等当前任务结束后自动开始")
                self.root.after(2000, self._retry_queue_later)
            return
        self.suppress_queue_dialog = True
        self.start_queue()

    def _retry_queue_later(self) -> None:
        self._queue_retry_scheduled = False
        self._ensure_queue()

    @staticmethod
    def _norm_path(path: str) -> str:
        return normalize_path(path)

    # 仍在队列里跑动的任务状态：这些素材不该再进左侧待合并清单；
    # 已完成 / 失败 / 已取消的属于历史记录，素材允许重新加入下一批。
    _ACTIVE_STATUSES = ("排队中", "执行中", "暂停中", "已暂停", "取消中")

    def _queue_path_set(self) -> set[str]:
        """队列里跑动中任务占用的素材，避免再次进左侧清单。"""
        result: set[str] = set()
        for task in self.tasks:
            if task.status not in self._ACTIVE_STATUSES:
                continue
            for path in task.paths:
                result.add(self._norm_path(path))
        return result

    def _drop_paths(self, drop: set[str]) -> int:
        """把指定素材从左侧待合并清单及其状态缓存里移除，返回移除个数。"""
        kept: list[str] = []
        removed = 0
        for path in self.paths:
            if self._norm_path(path) in drop:
                for cache in (self.infos, self.health, self.probe_errors, self.probe_signatures):
                    cache.pop(path, None)
                self.trims.pop(path, None)
                self.probe_pending.discard(path)
                removed += 1
            else:
                kept.append(path)
        self.paths[:] = kept
        return removed

    def _clear_after_enqueue(self) -> None:
        """入队后把左侧素材列表清空，免得占着位置挡住下一批操作。"""
        self.trims.clear()
        self.paths.clear()
        self.infos.clear()
        self.health.clear()
        self.probe_errors.clear()
        self.probe_signatures.clear()
        self.probe_pending.clear()
        self._deferred_action = ""
        self.folder_source = ""
        self.auto_named = True
        self._auto_output_value = ""
        self.output_var.set("")
        self.refresh_list()
        self.status_var.set("已入队，可继续添加下一批素材")

    def _output_taken(self, output: str, skip: MergeTask | None = None) -> bool:
        """输出路径是否已被别的任务占用（同一个文件不能两个任务同时写）。

        只算还没收工的任务：历史记录里的任务早跑完了，再合并到同一个文件名
        属于用户自己的选择（会走「覆盖文件」确认），不该被自动改名。
        """
        target = str(Path(output).resolve()).lower()
        for task in self.tasks:
            if task is skip or self._is_history(task):
                continue
            if not task.output:
                continue
            if str(Path(task.output).resolve()).lower() == target:
                return True
        return False

    def _unique_output_path(self, output: str) -> str:
        """给重复的输出名加 _2、_3 后缀，避免两个任务写到同一个文件。"""
        if not self._output_taken(output):
            return output
        path = Path(output)
        stem, suffix = path.stem, path.suffix or ".mp4"
        for n in range(2, 1000):
            candidate = str(path.with_name(f"{stem}_{n}{suffix}"))
            if not self._output_taken(candidate) and not Path(candidate).exists():
                return candidate
        return str(path.with_name(f"{stem}_{time.strftime('%H%M%S')}{suffix}"))

    def set_task_output(self) -> None:
        """给选中的任务单独指定输出文件（排队中的任务才会生效）。"""
        targets = self._selected_tasks()
        if not targets:
            self.status_var.set("请先在任务列表里选中一个任务")
            return
        task = targets[0]
        if task.status in ("执行中", "暂停中", "取消中"):
            messagebox.showinfo("任务正在执行", "正在执行的任务不能改输出路径，请先取消它。")
            return
        current = Path(task.output) if task.output else Path(self.default_output_path())
        picked = filedialog.asksaveasfilename(
            title="设置这个任务的输出文件",
            initialdir=str(current.parent),
            initialfile=current.name,
            defaultextension=".mp4",
            filetypes=[("MP4 视频", "*.mp4"), ("所有文件", "*.*")],
        )
        if not picked:
            return
        picked = str(Path(picked))
        if self._output_taken(picked, skip=task):
            messagebox.showwarning("输出路径重复", "这个输出文件已被队列里的另一个任务占用，请换一个。")
            return
        task.output = picked
        task.label = Path(picked).name
        self._refresh_task_rows()
        self._save_tasks()
        self.append_log(f"任务输出改为：{picked}")

    def _launch_task(self, task: MergeTask, single: bool = True, background: bool = True) -> None:
        """Run one prepared task (single: own thread; queue: caller's worker thread)."""
        if task.kind == "crop":
            self._launch_crop_task(task, single, background)
            return
        output = task.output
        infos = task.infos
        mode = task.mode
        crf = task.crf
        reencoded = task.reencoded
        base_spec = task.base_spec
        source_size = task.source_size
        expected_duration = task.expected_duration
        expected_frames = task.expected_frames
        log_path = make_temp_path(".log")
        cancel_event = task.cancel_event
        pause_event = task.pause_event
        task.started = True
        task.via_single = bool(single)
        ffmpeg = task.ffmpeg
        ffprobe = task.ffprobe

        def on_pause_state(paused: bool, _suspended: bool = True) -> None:
            """FFmpeg 被真正挂起 / 恢复时回到主线程更新任务状态。"""
            self.root.after(0, lambda p=paused, t=task: self._task_pause_state(t, p))

        if single:
            self.cancel_event = cancel_event

        if single:
            self.status_var.set("准备中...")
            self.set_busy(True)

        def on_progress(fraction: float, text: str) -> None:
            self.root.after(0, lambda f=fraction, s=text, t=task, sg=single: self._task_progress(t, f, s, sg))

        def on_log(text: str) -> None:
            self.root.after(0, lambda x=text, t=task: self._task_log(t, x))

        def worker() -> None:
            temps: list[str] = [log_path]
            try:
                current_paths = list(task.paths)
                current_infos = list(infos)
                final_frames = expected_frames
                merge_duration = expected_duration
                copy_weight = 0.0
                move_weight = 0.0
                need_copy = False
                need_move = False
                active_output = output

                if task.ssd_enabled:
                    ssd_root = Path(task.ssd_dir.strip())
                    drive = ssd_root.drive.upper()
                    if not drive or not ssd_root.is_absolute():
                        raise RuntimeError("SSD 工作区需要带盘符的绝对路径（例如 D 盘的 vmerge_work 目录）。")
                    volume_root = Path(drive + os.sep)
                    try:
                        free = shutil.disk_usage(str(volume_root)).free
                    except OSError:
                        free = shutil.disk_usage(str(ssd_root)).free
                    need_copy = any(Path(p).drive.upper() != drive for p in task.paths)
                    need_move = Path(output).drive.upper() != drive
                    if need_copy or need_move:
                        required = int(source_size * (2 if need_copy and need_move else 1.1))
                        if free < required:
                            raise RuntimeError(
                                f"SSD 工作区空间不足：约需 {format_size(required)}，"
                                f"{drive} 盘可用 {format_size(free)}。"
                            )
                        workspace = ssd_root / f"vmerge_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
                        workspace.mkdir(parents=True, exist_ok=True)
                        temps.append(str(workspace))
                        on_log(f"SSD 工作区：{workspace}（{drive} 盘可用 {format_size(free)}）")
                    if need_copy:
                        copy_weight = 0.3
                        on_log(
                            f"正在把 {len(task.paths)} 个素材复制到 SSD，"
                            f"共 {format_size(source_size)}..."
                        )
                        copied: list[str] = []
                        copied_bytes = 0
                        copied_map: dict[str, str] = {}
                        for index, src in enumerate(task.paths):
                            if cancel_event.is_set():
                                raise InterruptedError("已取消合并")
                            key = str(Path(src))
                            if key in copied_map:
                                # 片段替换任务会把同一个原片放两遍，只复制一次、后面复用
                                copied.append(copied_map[key])
                                continue
                            destination = str(workspace / f"{index:03d}_{Path(src).name}")

                            def on_copy(frac, done, total, offset=copied_bytes):
                                progressed = offset + done
                                ratio = progressed / source_size if source_size else 1.0
                                on_progress(
                                    min(ratio, 1.0) * copy_weight,
                                    f"复制到 SSD：{format_size(progressed)} / {format_size(source_size)}",
                                )

                            transfer_file_with_progress(
                                src, destination, on_copy, cancel_event,
                                pause_event=pause_event,
                            )
                            copied_bytes += Path(src).stat().st_size
                            copied_map[key] = destination
                            copied.append(destination)
                        current_paths = copied
                        current_infos = [replace(info, path=path) for info, path in zip(infos, copied)]
                        on_log("素材已复制到 SSD，逐段处理与拼接全部在 NVMe 上进行。")
                    else:
                        on_log("素材已在 SSD 所在磁盘，跳过复制步骤。")
                    if need_move:
                        move_weight = 0.02
                        active_output = str(workspace / "merged.mp4")
                    else:
                        on_log("输出目标也在 SSD，合并结果直接写到目标位置。")
                else:
                    on_log("未启用 SSD 工作区，直接处理原文件。")

                merge_weight = 1.0 - copy_weight - move_weight

                def merge_progress(fraction: float, text: str) -> None:
                    on_progress(copy_weight + fraction * merge_weight, text)

                # ---- 时间裁剪：按每个素材设定的区间先截出片段 ----
                trims = list(task.trims or [])
                # 普通合并的用户裁剪按闭区间处理（终点帧保留）；片段替换的内部
                # 切片仍是半开区间，否则接缝处会多出一帧重复画面。
                closed_trim = not getattr(task, "is_replace", False)
                trim_mode = task.trim_mode or "copy"
                has_trim = any(
                    trim_range(info, trims[i] if i < len(trims) else None)
                    for i, info in enumerate(current_infos)
                )
                if has_trim and trim_mode == "copy":
                    on_log("按裁剪区间无损切割素材（-c copy，画质零损失，切点对齐关键帧）...")
                    pre_infos = list(current_infos)
                    current_paths, current_infos, trim_dir, _, note = trim_segments(
                        current_paths, current_infos, trims, ffmpeg, ffprobe,
                        on_log=on_log, cancel_event=cancel_event,
                        pause_event=pause_event, on_pause_state=on_pause_state,
                        closed_interval=closed_trim,
                    )
                    if trim_dir:
                        temps.append(trim_dir)
                    if note:
                        on_log(note)
                    # 无损切割只能切在关键帧上，实际切口会和设定值有偏差：
                    # 多出来的那几帧就是接缝处的重复画面，必须明说，别让它悄悄留在成片里。
                    worst = 0.0
                    for index, pair in enumerate(trims):
                        if index >= len(pre_infos) or index >= len(current_infos):
                            continue
                        rng = trim_range(pre_infos[index], pair)
                        if not rng:
                            continue
                        drift = current_infos[index].video_duration - (rng[1] - rng[0])
                        if abs(drift) > abs(worst):
                            worst = drift
                    if abs(worst) >= 0.12:
                        drift_text = (
                            f"⚠ 无损切割对齐了关键帧：实际切口和设定时间差 {worst:+.2f} 秒，"
                            "接缝处会多出/少掉这几帧画面；要严格按设定时间切，"
                            "请把切割精度改成「精确到帧（重编码）」。"
                        )
                        on_log(drift_text)
                        task.trim_drift = drift_text
                elif has_trim:
                    on_log("按裁剪区间精确截取素材（逐段重编码，切点精确到帧）...")
                exact_trims = trims if (has_trim and trim_mode == "exact") else None

                if mode == "lossless":
                    hevc_risk, hevc_risk_reason = hevc_mixed_paramset_risk(
                        current_infos, base_spec, reencoded,
                    )
                    if reencoded or exact_trims:
                        if hevc_risk:
                            on_log("检测到 " + hevc_risk_reason)
                            on_log("本批放弃选择性流复制，整片统一重编码为同一套参数集，避免接缝花屏/定格。")
                        elif reencoded:
                            on_log(f"正在单独重编码 {len(reencoded)} 个不合规片段，合规片段不参与编码...")
                        current_paths, current_infos, sel_dir, sel_indices, note = prepare_selective(
                            current_paths, current_infos, ffmpeg, ffprobe, base_spec,
                            crf=crf, preset=task.preset, use_nvenc=task.use_nvenc,
                            on_log=on_log, cancel_event=cancel_event,
                            pause_event=pause_event, on_pause_state=on_pause_state,
                            scale_mode=task.scale_mode or "plain",
                            force_all=hevc_risk,
                            trims=exact_trims,
                            closed_interval=closed_trim,
                        )
                        if sel_dir:
                            temps.append(sel_dir)
                        on_log(note)
                        if sel_indices:
                            task.reencoded = list(sel_indices)
                        final_frames = sum(i.real_frames for i in current_infos)
                    if cancel_event.is_set():
                        self._cleanup_temps(temps)
                        self.root.after(0, lambda t=temps, ef=final_frames: self.on_task_done(
                            task, False, "已取消合并", t, ef, 0.0,
                        ))
                        return
                    current_paths, current_infos, tb_dir, changed = normalize_timescales(
                        current_paths, current_infos, ffmpeg, ffprobe,
                        cancel_event=cancel_event,
                        pause_event=pause_event, on_pause_state=on_pause_state,
                    )
                    if tb_dir:
                        temps.append(tb_dir)
                        on_log(f"已无损统一 {changed} 个视频的时间基（仅改容器时间戳，画面零损失）。")
                    list_path = make_temp_path(".txt")
                    temps.append(list_path)
                    video_durations = [i.video_duration or i.duration for i in current_infos]
                    write_concat_list(current_paths, list_path, video_durations, current_infos)
                    if audio_params_match(current_infos):
                        cmd = build_copy_cmd(active_output, ffmpeg, list_path)
                        on_log("音频参数一致：视频和音频全部流复制，无重编码（最快路径，画质零损失）。")
                    else:
                        cmd = build_lossless_cmd(
                            current_paths, active_output, ffmpeg, list_path, current_infos
                        )
                        on_log(
                            "视频：原始码流逐帧复制，画质零损失；"
                            "音频：参数不一致，统一重编码为 48kHz 立体声。"
                        )
                else:
                    # H264 模式：先把每个片段单独重编码成统一规格，再用 concat
                    # 解复用器按顺序流复制拼接。
                    #
                    # 关键点：视频链与音频链绝不能放进同一张滤镜图。滤镜图的
                    # 多链调度会丢掉时间戳异常的帧（实测 65 分钟素材只剩 27 分钟，
                    # 音频还会出现 Non-monotonic DTS）。拆成"逐段重编码（只有视频
                    # 链）+ 拼接时视频流复制 + 独立音频滤镜链"后帧数与时长都精确。
                    current_paths, current_infos, sel_dir, _, note = prepare_selective(
                        current_paths, current_infos, ffmpeg, ffprobe, base_spec,
                        crf=crf, preset=task.preset, use_nvenc=task.use_nvenc,
                        on_log=on_log, force_all=True, scale_mode="canvas",
                        cancel_event=cancel_event,
                        pause_event=pause_event, on_pause_state=on_pause_state,
                        trims=trims if has_trim else None,
                        closed_interval=closed_trim,
                    )
                    if sel_dir:
                        temps.append(sel_dir)
                    on_log(note)
                    final_frames = sum(i.frame_count for i in current_infos)
                    current_paths, current_infos, tb_dir, changed = normalize_timescales(
                        current_paths, current_infos, ffmpeg, ffprobe,
                        cancel_event=cancel_event,
                        pause_event=pause_event, on_pause_state=on_pause_state,
                    )
                    if tb_dir:
                        temps.append(tb_dir)
                        on_log(f"已无损统一 {changed} 个视频的时间基（仅改容器时间戳，画面零损失）。")
                    list_path = make_temp_path(".txt")
                    temps.append(list_path)
                    video_durations = [i.video_duration or i.duration for i in current_infos]
                    write_concat_list(current_paths, list_path, video_durations, current_infos)
                    cmd = build_lossless_cmd(
                        current_paths, active_output, ffmpeg, list_path, current_infos
                    )
                    codec_label = MODE_CODEC_LABEL.get(mode, "H264")
                    on_log(
                        f"{codec_label} 模式：片段已统一重编码，视频流复制拼接，"
                        "音频统一为 48kHz 立体声。"
                    )
                    encoder_desc = (
                        "NVIDIA NVENC 硬件编码（约为 CPU 的 3-4 倍速度）。"
                        if task.use_nvenc and mode == "h264"
                        else f"CPU {codec_label} 编码（CRF 控制质量）。"
                    )
                    on_log("  编码器：" + encoder_desc)

                chapters = []
                if has_trim:
                    # 裁剪后重新算预期：自检必须拿"剪完的长度/帧数"去比，
                    # 否则流复制的关键帧对齐会把它误报成丢帧。
                    final_frames = sum(i.real_frames for i in current_infos)
                    merge_duration = expected_output_duration(current_infos)
                    task.effective_duration = merge_duration
                    task.effective_frames = final_frames
                    on_log(
                        f"裁剪完成：预计输出 {format_time(merge_duration)}"
                        f" / {final_frames} 帧（按裁剪后的片段计算）。"
                    )
                if (mode == "lossless" or mode in REENCODE_MODES) and len(current_infos) >= 2:
                    chapters = build_chapter_list(current_infos, task.paths)
                    on_log(f"已为 {len(current_infos)} 个片段准备章节，播放时可直接跳到每段起点。")

                if not task.metadata:
                    task.metadata = {
                        "title": Path(task.output).stem,
                        "comment": f"合并 {len(task.paths)} 段 · VideoMerger",
                    }
                cmd = apply_metadata(cmd, task.metadata)

                on_log("=" * 60)
                on_log("开始合并：" + " | ".join(Path(p).name for p in task.paths))
                mode_label = "无损流复制" if mode == "lossless" else MODE_CODEC_LABEL.get(mode, "重编码")
                on_log("模式：" + mode_label)
                if task.reencoded and mode == "lossless":
                    total_segments = len(infos)
                    if len(task.reencoded) >= total_segments:
                        on_log(f"逐段处理：全部 {total_segments} 段统一重编码为基准规格。")
                    else:
                        on_log(
                            f"逐段处理：{len(task.reencoded)} 段单独重编码，"
                            f"{total_segments - len(task.reencoded)} 段保持原始码流。"
                        )
                on_log("命令：" + " ".join(f'"{part}"' if " " in part else part for part in cmd))
                ok, message = run_merge(
                    cmd, merge_duration, log_path, merge_progress, cancel_event,
                    pause_event=pause_event, on_pause_state=on_pause_state,
                )
                if ok and need_move:
                    def on_move(frac, done, total):
                        text = "正在把结果移回目标位置..."
                        if total:
                            text += f" {format_size(done)} / {format_size(total)}"
                        on_progress(copy_weight + merge_weight + frac * move_weight, text)

                    transfer_file_with_progress(
                        active_output, output, on_move, cancel_event, remove_source=True,
                        pause_event=pause_event,
                    )
                    on_log(f"结果已保存到目标位置：{output}")
                expected_audio = (
                    expected_output_duration(current_infos, audio=True)
                    if all(i.audio_codec for i in current_infos) else 0.0
                )
                if ok and chapters:
                    # 章节直接写进 MP4 的 moov（chpl 盒）。用 ffmetadata 输入的
                    # 做法会被 FFmpeg 当成第三条数据流写进文件，章节反而丢失。
                    if write_mp4_chapters(output, chapters):
                        found = probe_chapters(output, ffprobe)
                        if len(found) == len(chapters):
                            on_log(f"章节自检通过：{len(found)} 个章节。")
                        else:
                            on_log(f"⚠ 章节数不符：预期 {len(chapters)}，实际 {len(found)}。")
                    else:
                        on_log("⚠ 章节写入失败（输出文件结构不受支持），不影响画面与声音。")
                self.root.after(0, lambda: self.on_task_done(
                    task, ok, message, temps, final_frames, expected_audio,
                ))
            except (MergeCancelled, InterruptedError):
                # 用户取消：这不是错误，走正常的「已取消」收尾，
                # 半成品输出与所有临时文件都会被清掉。
                # InterruptedError 来自传输中断（SSD 复制/回移）。
                # temps 在 worker 线程内同步删除：收尾回调经 after(0) 回主线程，
                # 事件循环排队有窗口，等回调再删会在取消瞬间短暂残留临时日志。
                self._cleanup_temps(temps)
                self.root.after(0, lambda t=temps, k=task: self.on_task_done(
                    k, False, "已取消合并", t, 0, 0.0,
                ))
            except Exception as exc:  # noqa: BLE001 - surfaced in GUI
                self._cleanup_temps(temps)
                self.root.after(0, lambda e=exc, t=temps, k=task: self.on_prepare_error(e, t, k))

        if background:
            threading.Thread(target=worker, daemon=True).start()
        else:
            worker()

    # ---------------- 片段裁剪任务（独立成片，进统一队列/历史） ----------------
    def _launch_crop_task(self, task: MergeTask, single: bool, background: bool) -> None:
        """执行一个裁剪任务：逐段导出 clip_plan，进度与取消/暂停复用合并链路。"""
        cancel_event = task.cancel_event
        pause_event = task.pause_event
        task.started = True
        task.via_single = bool(single)
        ffmpeg = task.ffmpeg
        info_by_path = {getattr(i, "path", None): i for i in task.infos}

        def on_pause_state(paused: bool, _suspended: bool = True) -> None:
            self.root.after(0, lambda p=paused, t=task: self._task_pause_state(t, p))

        def on_progress(fraction: float, text: str) -> None:
            self.root.after(0, lambda f=fraction, s=text, t=task, sg=single:
                            self._task_progress(t, f, s, sg))

        def on_log(text: str) -> None:
            self.root.after(0, lambda x=text, t=task: self._task_log(t, x))

        def worker() -> None:
            clips = [c for c in task.clip_plan if c.get("status") == "ok"]
            total = len(clips)
            done = 0
            failures: list[str] = []
            for pos, clip in enumerate(clips, start=1):
                if cancel_event.is_set():
                    raise InterruptedError("已取消裁剪")
                src = clip["path"]
                info = info_by_path.get(src)
                out = clip["out_path"]
                try:
                    if info is None:
                        raise RuntimeError(f"读不出视频信息：{Path(src).name}")
                    Path(out).parent.mkdir(parents=True, exist_ok=True)
                    mode = clip.get("mode", "copy")
                    if mode == "exact":
                        base_spec = select_base_spec([info])
                        cmd = build_single_reencode_cmd(
                            src, out, ffmpeg, base_spec, crf=task.crf, preset=task.preset,
                            use_nvenc=task.use_nvenc, src_fps=info.time_fps or info.fps,
                            scale_mode="plain", trim_start=clip["start"],
                            trim_duration=clip["end"] - clip["start"],
                            has_audio=bool(info.audio_codec),
                            closed_interval=True)
                    else:
                        to_end = clip["end"] >= (info.video_duration or info.duration or 0.0) - 0.05
                        cmd = build_copy_trim_cmd(
                            src, out, clip["start"], clip["end"], ffmpeg,
                            to_end=to_end, has_audio=bool(info.audio_codec),
                            fps=info.time_fps, closed_interval=True)
                    rc, stderr = run_ffmpeg_step(
                        cmd, cancel_event, pause_event, on_pause_state)
                    if rc == 0 and Path(out).is_file():
                        done += 1
                        clip["status"] = "done"
                        on_log(f"已导出：{Path(out).name}")
                    else:
                        clip["status"] = "failed"
                        failures.append(f"{Path(out).name}: {(stderr or '')[-200:]}")
                except Exception as exc:  # noqa: BLE001 - 回到主线程统一收尾
                    clip["status"] = "failed"
                    failures.append(f"{Path(out).name}: {exc}")
                on_progress((done + len(failures)) / max(total, 1), f"{done}/{total} 段")
            self.root.after(0, lambda: self._finish_crop_task(task, done, failures))

        if background:
            threading.Thread(target=worker, daemon=True).start()
        else:
            worker()

    def _finish_crop_task(self, task: MergeTask, done: int, failures: list[str]) -> None:
        """裁剪任务收尾：不做合并时长/帧数自检，也不删除源素材。"""
        task.started = False
        task.paused = False
        task.pause_event.clear()
        produced = [c["out_path"] for c in task.clip_plan if c.get("status") == "done"]
        if task.cancel_event.is_set():
            task.status = "已取消"
            task.error = "已取消"
            for out in produced:
                self._delete_partial_output(out)
        elif failures:
            task.status = "失败"
            task.error = "；".join(failures[:5])
            task.progress = done / max(len(task.clip_plan), 1)
        else:
            task.status = "完成"
            task.progress = 1.0
            task.error = ""
        # 历史定位产物：取第一个已导出片段（打开文件夹时定位到所在目录）
        if produced:
            task.output = produced[0]
        task.verified = True
        if task.add_back and task.status == "完成" and produced:
            already = self._queue_path_set()
            added = 0
            for p in produced:
                if self._norm_path(p) not in already:
                    self.paths.append(p)
                    added += 1
            if added:
                self._sort_paths_by_name()
                self.refresh_list()
                self.start_probe()
                self.append_log(f"已把 {added} 个片段加回合并队列。")
        self._update_task_row(task)
        self._task_log(task, "裁剪完成" if task.status == "完成" else f"裁剪结束：{task.error}")
        self._save_tasks()
        self._maybe_finish_queue()

    # ---------------- 任务队列与进度 ----------------
    # 队列长期保存：tasks.json 记下每个任务的素材、目标路径、模式和状态，
    # 关掉工具再打开队列还在，没跑完的标成「已中断」等用户继续。
    def _task_to_dict(self, task: MergeTask) -> dict:
        return task_to_dict(task)

    def _task_from_dict(self, record: dict) -> MergeTask | None:
        return task_from_dict(record)

    def _load_tasks(self) -> None:
        path = self.tasks_path
        try:
            if not path.is_file():
                return
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.append_log(f"⚠ 读取队列文件失败，已忽略：{path}")
            return
        records = raw.get("tasks") if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            return
        restored: list[MergeTask] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            task = self._task_from_dict(record)
            if task is not None:
                restored.append(task)
        if not restored:
            return
        self.tasks = restored[-MAX_SAVED_TASKS:]
        interrupted = 0
        for task in self.tasks:
            if task.status in ("执行中", "暂停中", "已暂停", "取消中"):
                # 上次是关工具/断电中断的：不算失败，标「已中断」等用户决定
                task.status = "已中断"
                task.error = "上次关闭工具时任务未完成，点「继续」可重新执行"
                task.progress = 0.0
                task.started = False
                task.paused = False
                task.pause_event.clear()
                # 中断时成品大概率只写了一半：把半成品清掉，避免被当成有效产物，
                # 也避免下次同名任务被重名检测改名成 xxx_2.mp4。
                self._delete_partial_output(task.output)
                interrupted += 1
        self._refresh_task_rows()
        if interrupted:
            self.append_log(
                f"已恢复 {len(self.tasks)} 个队列任务，其中 {interrupted} 个上次没跑完，"
                "状态为「已中断」，选中后点「继续」可重新执行。"
            )
        else:
            self.append_log(f"已恢复 {len(self.tasks)} 个队列任务（队列长期保存）。")

    def _save_tasks(self) -> None:
        """Write the queue to disk atomically; failures never break a merge."""
        try:
            tasks = self.tasks[-MAX_SAVED_TASKS:]
            path = self.tasks_path
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "tasks": [self._task_to_dict(task) for task in tasks],
            }
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temp, path)
        except (OSError, TypeError, ValueError):
            pass

    def enqueue_task(self) -> None:
        """把当前列表 + 当前设置打包成一个任务加入队列（不立即执行）。"""
        if getattr(self, "busy", False) or self.queue_running:
            return
        if not self.paths:
            messagebox.showwarning("没有素材", "请先添加视频。")
            return
        if len(self.paths) < 2:
            # 单个视频没有可合并的内容，静默跳过，不弹窗打断
            self.append_log("只有 1 个视频，无需加入队列。")
            return
        if not self.ensure_probe_ready("加入队列"):
            return
        if not self.output_path_is_custom():
            self.set_output_path(self.default_output_path())
        missing = [p for p in self.paths if not Path(p).is_file()]
        if missing:
            messagebox.showerror("文件不存在", f"以下文件已不存在：\n{missing[0]}")
            return
        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary("ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请手动选择 ffmpeg.exe。")
            return
        self.ffmpeg_var.set(ffmpeg)
        infos = self.collect_infos(ffprobe)
        if infos is None:
            return

        # 可选片头/片尾：probe 后插到批次首尾，模板段纳入合并但不参与自动删除
        oc = self._collect_opening_closing(ffprobe)
        ordered_paths = oc["intro_paths"] + list(self.paths) + oc["outro_paths"]
        ordered_infos = oc["intro_infos"] + infos + oc["outro_infos"]
        if oc["protected"]:
            self.append_log(f"已加入片头/片尾模板 {len(oc['protected'])} 段，排在合集首尾。")

        # 源文件完整性检查：下载不全/损坏的文件，容器声称的帧数是假的，
        # 必须按"实际可读帧数"算预期结果，否则自检会误报成合并出错。
        source_gaps = collect_source_gaps(ordered_infos)
        if source_gaps and not self.confirm_truncated_sources(source_gaps):
            return

        mode = self.mode_var.get()
        if mode == "playlist":
            messagebox.showinfo("无需队列", "播放列表是秒级文本生成，直接点「生成播放列表」即可。")
            return
        base_spec: dict = {}
        reencoded: list[int] = []
        flags: list[tuple[bool, str]] = []
        if mode == "lossless":
            base_spec = select_base_spec(
                ordered_infos, unify_canvas=bool(self.unify_canvas_var.get()),
                canvas_ratio=self.canvas_ratio,
            )
            flags = [needs_reencode(info, base_spec) for info in ordered_infos]
            reencoded = [i for i, (need, _) in enumerate(flags) if need]
        elif mode in REENCODE_MODES:
            base_spec = select_encode_spec(
                ordered_infos, codec=MODE_CODEC[mode], canvas_ratio=self.canvas_ratio,
            )

        output = self.output_var.get().strip() or self.default_output_path()
        if not output.lower().endswith(".mp4"):
            output += ".mp4"
        # 归档开启：每个任务放进独立的批次子目录，避免同名互相覆盖
        if self.archive_var.get():
            output = str(Path(self.archive_folder()) / Path(output).name)
        if any(Path(output).resolve() == Path(p).resolve() for p in ordered_paths):
            messagebox.showerror("路径冲突", "输出文件不能与任一输入视频相同。")
            return
        conflicts = [t for t in self.tasks if t.output.lower() == output.lower()]
        if conflicts:
            messagebox.showwarning("重复任务", f"队列中已有相同输出文件：\n{output}")
            return
        Path(output).parent.mkdir(parents=True, exist_ok=True)

        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            crf = int(crf_text)
        except ValueError:
            crf = 16
        source_size = total_source_size(ordered_paths)
        # 空间预检：目标盘放不下就先提示，别等合并到一半失败
        enough, space_msg = self.check_free_space(output, source_size)
        if not enough:
            messagebox.showerror("磁盘空间不足", build_error_text(ERR_DISK_FULL, space_msg))
            return
        head_trims = [(0.0, 0.0)] * len(oc["intro_paths"])
        tail_trims = [(0.0, 0.0)] * len(oc["outro_paths"])
        trim_pairs = head_trims + [self._trim_pair(p) for p in self.paths] + tail_trims
        task = MergeTask(
            paths=ordered_paths, names=[Path(p).name for p in ordered_paths],
            output=output, mode=mode, crf=crf, preset=self.preset_var.get(),
            use_nvenc=crf != 0 and has_nvenc(ffmpeg),
            base_spec=base_spec, reencoded=reencoded, flags=flags, infos=list(ordered_infos),
            source_size=source_size,
            expected_duration=expected_output_duration(ordered_infos),
            expected_frames=sum(i.real_frames for i in ordered_infos),
            ssd_enabled=self.ssd_var.get(), ssd_dir=self.ssd_dir_var.get(),
            label=Path(output).stem,
            ffmpeg=ffmpeg, ffprobe=ffprobe,
            source_gaps=source_gaps,
            trims=trim_pairs,
            trim_mode=self.trim_mode_var.get(),
            scale_mode="canvas" if base_spec.get("canvas") else "plain",
            unify_canvas=bool(self.unify_canvas_var.get()) if mode == "lossless" else False,
            canvas_ratio=self.canvas_ratio if mode == "lossless" else "auto",
            protected_paths=oc["protected"],
        )
        self.tasks.append(task)
        if not self.output_path_is_custom():
            # 下一批次换默认名，避免多个任务互相覆盖
            self.set_output_path(self.default_output_path())
        self._refresh_task_rows()
        self._save_tasks()
        self.append_log(f"已加入队列：{task.label}（{len(task.paths)} 段，{format_time(task.expected_duration)}）")

    def auto_group_merge(self) -> None:
        """按文件名（去掉尾部序号）自动分组，每组一个任务，全部加入并行队列并立即执行。

        全自动：不弹预检/覆盖确认；只有 1 个视频的组直接跳过；截断源只写日志不拦截。
        """
        if getattr(self, "busy", False) or self.queue_running:
            return
        if not self.paths:
            messagebox.showwarning("没有素材", "请先添加视频。")
            return
        # 分组要靠真实时长和编码信息判断，必须先体检完
        if not self.ensure_probe_ready("自动分组合并"):
            return
        missing = [p for p in self.paths if not Path(p).is_file()]
        if missing:
            messagebox.showerror("文件不存在", f"以下文件已不存在：\n{missing[0]}")
            return

        ffmpeg = find_binary("ffmpeg", self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary("ffprobe", str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None)
        if not ffmpeg or not ffprobe:
            messagebox.showerror("找不到 FFmpeg", "请手动选择 ffmpeg.exe（同目录需要 ffprobe.exe）。")
            return
        self.ffmpeg_var.set(ffmpeg)

        mode = self.mode_var.get()
        if mode == "playlist":
            messagebox.showinfo("模式不适用", "播放列表模式无需分组，请切换到「零损失」或「H264 重编码」。")
            return

        # 探测所有文件（复用已有缓存），分组前先拿到每段的真实信息。
        collected = self.collect_infos(ffprobe)
        if collected is None:
            return
        infos_map: dict[str, MediaInfo] = {p: i for p, i in zip(self.paths, collected)}

        groups = group_paths_by_name(list(infos_map.keys()))
        if len(groups) < 1:
            messagebox.showwarning("没有素材", "没有可分组的视频。")
            return

        # 只有 1 个视频的组没有可合并的内容，直接跳过
        skipped_groups = [key for key, members in groups if len(members) < 2]
        groups = [(key, members) for key, members in groups if len(members) >= 2]
        if skipped_groups:
            self.append_log(
                f"跳过 {len(skipped_groups)} 个只有 1 个视频的分组："
                f"{'、'.join(skipped_groups[:5])}"
                f"{' 等' if len(skipped_groups) > 5 else ''}（单个视频无需合并）。"
            )
        if not groups:
            self.append_log("没有包含 2 个以上视频的分组，本次不执行。")
            return

        # 截断源：全自动模式只记日志，不弹窗拦截（用户已选择全自动）。
        all_infos = [infos_map[p] for p in infos_map]
        gaps = collect_source_gaps(all_infos)
        if gaps:
            self.append_log(f"⚠ 检测到 {len(gaps)} 个源文件帧数不完整，已按实际可读帧数计算预期结果。")

        # 归档开启：整批放进同一个时间戳子目录，各组并列存放
        folder = self.archive_folder() if self.archive_var.get() else self.default_output_dir()
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("输出目录不可用", f"{folder}\n{exc}")
            return

        # 空间预检：只按真正要合成的那些素材算，被跳过的单文件分组不占位置
        merge_members = [p for _, members in groups for p in members]
        total_needed = total_source_size(merge_members)
        all_size = total_source_size(self.paths)
        self.append_log(
            f"本次实际合成 {len(groups)} 组、{len(merge_members)} 个视频，"
            f"源体积约 {format_size(total_needed)}"
            + (
                f"（列表共 {len(self.paths)} 个 / {format_size(all_size)}，"
                f"已排除 {len(self.paths) - len(merge_members)} 个不需要合并的文件）。"
                if len(merge_members) < len(self.paths) else "。"
            )
        )
        enough, space_msg = self.check_free_space(folder, total_needed)
        if not enough:
            messagebox.showerror("磁盘空间不足", build_error_text(ERR_DISK_FULL, space_msg))
            return

        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            crf = int(crf_text)
        except ValueError:
            crf = 16
        nvenc = crf != 0 and has_nvenc(ffmpeg)

        used_outputs = {t.output.lower() for t in self.tasks}
        tasks: list[MergeTask] = []
        for key, members in groups:
            infos = [infos_map[p] for p in members]
            # 同一组若带集号，输出名带区间：视频01..视频20 → 视频1-20
            base = build_series_name(members, key) or key
            base = re.sub(r'[<>:"/\\|?*]', "_", base).strip() or "分组"
            output = str(Path(folder) / f"{base}.mp4")
            suffix = 2
            while (output.lower() in used_outputs
                   or any(Path(output).resolve() == Path(p).resolve() for p in members)
                   or Path(output).exists()):
                output = str(Path(folder) / f"{base}_{suffix}.mp4")
                suffix += 1
            used_outputs.add(output.lower())

            base_spec: dict = {}
            reencoded: list[int] = []
            flags: list[tuple[bool, str]] = []
            if mode == "lossless" and len(infos) >= 2:
                base_spec = select_base_spec(
                    infos, unify_canvas=bool(self.unify_canvas_var.get()),
                    canvas_ratio=self.canvas_ratio,
                )
                flags = [needs_reencode(info, base_spec) for info in infos]
                reencoded = [i for i, (need, _) in enumerate(flags) if need]
            elif mode in REENCODE_MODES:
                base_spec = select_encode_spec(
                    infos, codec=MODE_CODEC[mode], canvas_ratio=self.canvas_ratio,
                )

            tasks.append(MergeTask(
                paths=list(members), names=[Path(p).name for p in members],
                output=output, mode=mode, crf=crf, preset=self.preset_var.get(),
                use_nvenc=nvenc, base_spec=base_spec, reencoded=reencoded, flags=flags,
                infos=list(infos), source_size=total_source_size(members),
                expected_duration=expected_output_duration(infos),
                expected_frames=sum(i.real_frames for i in infos),
                ssd_enabled=self.ssd_var.get(), ssd_dir=self.ssd_dir_var.get(),
                label=Path(output).stem,
                ffmpeg=ffmpeg, ffprobe=ffprobe,
                source_gaps=collect_source_gaps(infos),
                trims=[self._trim_pair(p) for p in members],
                trim_mode=self.trim_mode_var.get(),
                scale_mode="canvas" if base_spec.get("canvas") else "plain",
                unify_canvas=bool(self.unify_canvas_var.get()) if mode == "lossless" else False,
                canvas_ratio=self.canvas_ratio if mode == "lossless" else "auto",
            ))

        self.tasks.extend(tasks)
        self._refresh_task_rows()
        # 已入队的素材从左侧清单移除，孤立文件（未被合成）留在列表里
        merged_members = {self._norm_path(p) for t in tasks for p in t.paths}
        self._drop_paths(merged_members)
        self.refresh_list()
        self.append_log(
            f"自动分组：共 {len(tasks)} 组，"
            f"按文件名排序后并行合并，输出到 {folder}。"
        )
        for task in tasks:
            self.append_log(f"  · {task.label}：{len(task.paths)} 段 · {format_time(task.expected_duration)}")
        # 全自动：直接开始队列（复用现有并行链路与自检），过程不弹模态框
        self.suppress_queue_dialog = True
        self.start_queue()

    def toggle_queue(self) -> None:
        if self.queue_running:
            self.stop_queue()
        else:
            self.start_queue()

    def _concurrency(self) -> int:
        try:
            value = int(self.concurrency_var.get())
        except (TypeError, ValueError):
            value = 2
        return value if value in (1, 2, 3, 4) else 2

    def start_queue(self) -> None:
        """按并发数逐个派发「排队中」的任务（暂停的任务留在队列里等继续）。"""
        if self.queue_running:
            return
        if getattr(self, "busy", False):
            messagebox.showinfo(
                "正在合并",
                "当前有单独任务在跑（片段替换等），等它结束后再继续排队任务。",
            )
            return
        pending = [t for t in self.tasks if t.status == "排队中"]
        if not pending:
            self.append_log("没有排队中的任务。点「开始合并」会自动入队并执行。")
            return
        self.queue_running = True
        self.queue_generation += 1
        generation = self.queue_generation
        self.run_queue_var.set("停止队列")
        self.set_busy(True)
        self.status_var.set(f"队列运行中（{len(pending)} 个任务）")
        self.append_log(
            f"开始并行队列：{len(pending)} 个任务，同时最多 {self._concurrency()} 个。"
        )
        self.task_executor = ThreadPoolExecutor(max_workers=self._concurrency())
        self._save_tasks()
        threading.Thread(target=self._queue_scheduler, args=(generation,), daemon=True).start()

    def _queue_scheduler(self, generation: int) -> None:
        """调度循环：谁空出来就派下一个，暂停中的任务不占新名额。

        以前是一次性把所有任务丢进线程池，排队中的任务没法「暂停」——
        现在自己控节奏，暂停的就一直留在「已暂停」状态，点继续才重新进队。
        """
        while True:
            if generation != self.queue_generation:
                return
            executor = self.task_executor
            if executor is None:
                return
            active = self._active_tasks()
            pending = [t for t in self.tasks if t.status == "排队中"]
            if not pending and not active:
                self.root.after(0, self._maybe_finish_queue)
                return
            if pending and len(active) < self._concurrency():
                task = pending[0]
                task.status = "执行中"
                task.started = True
                self.root.after(0, self._refresh_task_rows)
                # 落盘记录在跑状态：万一进程被强杀，重启后能识别为「已中断」并清半成品
                self._save_tasks()
                try:
                    executor.submit(self._run_queued_task, task)
                except RuntimeError:
                    # 线程池已经关掉了（停止队列），把任务放回排队状态
                    task.status = "排队中"
                    task.started = False
                    return
                continue
            time.sleep(0.2)

    def _active_tasks(self) -> list["MergeTask"]:
        """占着并发名额的任务（暂停中的也算，因为它还占着一个线程）。"""
        return [
            t for t in self.tasks
            if t.status in ("执行中", "暂停中", "已暂停", "取消中")
        ]

    def _run_queued_task(self, task: MergeTask) -> None:
        """Execute a queued task inline on the pool worker thread."""
        try:
            if not self._prepare_task_sources(task):
                raise RuntimeError(task.error or "素材无法读取，任务无法执行")
            self._launch_task(task, single=False, background=False)
        except Exception as exc:  # noqa: BLE001 - 回到主线程统一收尾
            self.root.after(0, lambda e=exc, t=task: self.on_prepare_error(e, [], t))

    def _prepare_task_sources(self, task: MergeTask) -> bool:
        """恢复出来的任务没有探测缓存：开工前重新读一遍素材信息。

        队列长期保存，素材可能被改名/挪走/换过，所以每次真正开工前都要
        按当前硬盘上的状态重算时长、帧数和逐段判定，不能沿用上次的结论。
        """
        ffmpeg = find_binary("ffmpeg", task.ffmpeg or self.ffmpeg_var.get().strip() or None)
        ffprobe = find_binary(
            "ffprobe",
            str(Path(ffmpeg).with_name("ffprobe.exe")) if ffmpeg else None,
        )
        if not ffmpeg or not ffprobe:
            task.error = build_error_text(ERR_FFMPEG_MISSING)
            return False
        task.ffmpeg, task.ffprobe = ffmpeg, ffprobe
        missing = [p for p in task.paths if not Path(p).is_file()]
        if missing:
            task.error = f"素材已不存在：{Path(missing[0]).name}"
            return False
        if task.infos and len(task.infos) == len(task.paths):
            return True

        infos = []
        for path in task.paths:
            info = self.infos.get(path) if path in self.paths else None
            if info is None or not Path(path).is_file():
                try:
                    info = probe(path, ffprobe)
                except Exception as exc:  # noqa: BLE001
                    task.error = build_error_text(
                        ERR_SOURCE_BROKEN, f"{Path(path).name}：{exc}")
                    return False
            infos.append(info)
        task.infos = infos
        task.source_size = total_source_size(list(dict.fromkeys(task.paths)))
        task.expected_duration = expected_output_duration(infos)
        task.expected_frames = sum(info.real_frames for info in infos)
        task.source_gaps = collect_source_gaps(infos)
        # 素材可能被换过/重剪过：裁剪区间按当前时长重新校正一遍
        task.trims = self._clamp_trims(list(task.trims or []), infos)
        task.effective_duration = 0.0
        task.effective_frames = 0
        if task.is_replace:
            # 替换任务：预期输出是"拼装后"的长度，基准规格固定取原片（paths[0]）
            task.expected_duration = sum(
                (pair[1] - pair[0]) if pair and pair[1] > pair[0]
                else (info.video_duration or info.duration or 0.0)
                for info, pair in zip(infos, task.trims)
            )
            task.expected_frames = sum(
                int(round((
                    (pair[1] - pair[0]) if pair and pair[1] > pair[0]
                    else (info.video_duration or info.duration or 0.0)
                ) * (info.time_fps or 25.0)))
                for info, pair in zip(infos, task.trims)
            )
            task.base_spec = select_base_spec([infos[0]])
            task.base_spec["width"] = infos[0].width
            task.base_spec["height"] = infos[0].height
        if task.mode == "lossless":
            task.base_spec = select_base_spec(
                infos, unify_canvas=task.unify_canvas,
                canvas_ratio=task.canvas_ratio or "auto",
            )
            task.flags = [needs_reencode(info, task.base_spec) for info in infos]
            task.reencoded = [i for i, (need, _) in enumerate(task.flags) if need]
            task.scale_mode = "canvas" if task.base_spec.get("canvas") else "plain"
        elif task.mode in REENCODE_MODES:
            task.base_spec = select_encode_spec(
                infos, codec=MODE_CODEC[task.mode],
                canvas_ratio=task.canvas_ratio or "auto",
            )
        self.append_log(
            f"[{task.label}] 已重新读取 {len(infos)} 个素材的信息，按当前文件状态执行。"
        )
        return True

    def _shutdown_executor(self, cancel_futures: bool = False) -> None:
        """关闭线程池，避免工作线程常驻导致进程退出时挂死。"""
        executor = self.task_executor
        self.task_executor = None
        if executor is None:
            return
        try:
            executor.shutdown(wait=False, cancel_futures=cancel_futures)
        except Exception:
            pass

    def stop_queue(self) -> None:
        self.queue_generation += 1
        self._shutdown_executor(cancel_futures=True)
        for task in self.tasks:
            if task.status in ("执行中", "排队中", "取消中", "暂停中", "已暂停"):
                task.cancel_event.set()
                # 暂停中的任务也要唤醒：否则 worker 还卡在等待里，进程和线程都留着
                task.pause_event.clear()
                task.paused = False
                # 未开始的任务会被 cancel_futures 丢弃，不会再触发 on_task_done，
                # 直接标记结束，避免队列状态永远卡在"取消中"。
                task.status = "已取消"
                task.error = "已取消"
                task.abandoned = True
                task.started = False
        self.queue_running = False
        self.run_queue_var.set("开始队列")
        self.set_busy(False)
        self.status_var.set("队列已停止")
        self.append_log("队列已停止，已取消未完成任务。")
        self._refresh_task_rows()
        self._save_tasks()

    def _maybe_finish_queue(self) -> None:
        if not self.queue_running:
            return
        # 「已暂停」的任务算在队列里（等继续），不能让队列提前收尾
        if any(t.status in ("排队中", "执行中", "取消中", "暂停中", "已暂停") for t in self.tasks):
            return
        self.queue_running = False
        self.run_queue_var.set("开始队列")
        self._shutdown_executor()
        self.set_busy(False)
        self.status_var.set("队列全部完成")
        done = sum(1 for t in self.tasks if t.status in ("完成", "完成·自检异常"))
        failed = sum(1 for t in self.tasks if t.status == "失败")
        self.append_log(f"队列结束：完成 {done} 个，失败 {failed} 个。")
        self._save_tasks()
        # 不再弹模态框：任务结束不等于用户要停手，弹窗会挡住下一次操作。
        # 结果写进日志与状态栏，需要细看就点「历史记录」。
        self.status_var.set(f"队列结束：完成 {done} 个，失败 {failed} 个")

    def _requeue_task(self, task: MergeTask) -> None:
        """把任务放回「排队中」，换成全新的取消/暂停信号。

        裁剪任务逐段续做：已成功且产物仍在的段保留，失败/产物缺失的段回退
        为待执行，重跑时只跑这些段，不重复导出已完成片段。
        """
        task.cancel_event = threading.Event()
        task.pause_event.clear()
        task.status = "排队中"
        task.progress = 0.0
        task.error = ""
        task.abandoned = False
        task.started = False
        task.paused = False
        task.verified = False
        task.verify_detail = ""
        if task.kind == "crop" and task.clip_plan:
            resume_clip_plan(task.clip_plan)

    def apply_task_params(self, task: MergeTask, params: dict) -> bool:
        """把参数写回同一任务对象；不可编辑状态拒绝且不改字段。

        返回是否有字段被写回。不新建任务、不新增队列条目；非法枚举 / 越界值
        丢弃对应字段，其余合法字段照常写回。可编辑状态：尚未被 worker 接手
        （排队中 / 排队中被暂停）。
        """
        if task.status not in EDITABLE_TASK_STATUSES or task.started:
            return False
        applied = False
        if "mode" in params:
            mode = str(params["mode"])
            if mode in MODE_CHOICES:
                task.mode = mode
                applied = True
        if "crf" in params:
            try:
                crf = int(params["crf"])
            except (TypeError, ValueError):
                crf = -1
            if 0 <= crf <= 51:
                task.crf = crf
                applied = True
        if "preset" in params:
            preset = str(params["preset"])
            if preset in PRESET_CHOICES:
                task.preset = preset
                applied = True
        if "trim_mode" in params:
            trim_mode = str(params["trim_mode"])
            if trim_mode in TRIM_MODE_CHOICES:
                task.trim_mode = trim_mode
                applied = True
        if "unify_canvas" in params:
            task.unify_canvas = bool(params["unify_canvas"])
            applied = True
        if "canvas_ratio" in params:
            ratios = {value for _text, value in CANVAS_RATIO_CHOICES}
            ratio = str(params["canvas_ratio"])
            if ratio in ratios:
                task.canvas_ratio = ratio
                applied = True
        if "output" in params:
            output = str(params["output"]).strip()
            if output:
                task.output = output
                applied = True
        if "label" in params:
            label = str(params["label"]).strip()
            if label:
                task.label = label
                applied = True
        return applied

    def edit_selected_task(self) -> None:
        """编辑单选队列任务的参数；写回同一任务，不另开新任务。"""
        targets = self._selected_tasks()
        if len(targets) != 1:
            messagebox.showinfo("编辑参数", "请先在队列里选中一个任务（仅支持单选）。")
            return
        task = targets[0]
        if task.status not in EDITABLE_TASK_STATUSES or task.started:
            messagebox.showinfo(
                "不可编辑",
                "只有排队中（含已暂停、尚未开工）的任务能改参数；执行中或已结束的任务不可编辑。")
            return

        win = tk.Toplevel(self.root)
        win.title("编辑任务参数")
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(16, 14))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=f"编辑任务：{task.label or Path(task.output).name}",
                  style="Title.TLabel").pack(anchor=tk.W)
        grid = ttk.Frame(body)
        grid.pack(fill=tk.X, pady=(10, 0))
        grid.columnconfigure(1, weight=1)

        def _row(row: int, label: str):
            ttk.Label(grid, text=label, style="Hint.TLabel").grid(
                row=row, column=0, sticky="w", pady=3)

        mode_var = tk.StringVar(value=task.mode)
        crf_var = tk.StringVar(value=str(task.crf))
        preset_var = tk.StringVar(value=task.preset)
        trim_var = tk.StringVar(value=task.trim_mode)
        unify_var = tk.BooleanVar(value=task.unify_canvas)
        ratio_var = tk.StringVar(value=task.canvas_ratio)
        output_var = tk.StringVar(value=task.output)
        label_var = tk.StringVar(value=task.label)

        _row(0, "合并模式")
        ttk.Combobox(grid, textvariable=mode_var, state="readonly",
                     values=list(MODE_CHOICES)).grid(row=0, column=1, sticky="ew", padx=(12, 0))
        _row(1, "CRF（0-51）")
        ttk.Entry(grid, textvariable=crf_var, width=10).grid(row=1, column=1, sticky="w", padx=(12, 0))
        _row(2, "编码预设")
        ttk.Combobox(grid, textvariable=preset_var, state="readonly",
                     values=list(PRESET_CHOICES)).grid(row=2, column=1, sticky="ew", padx=(12, 0))
        _row(3, "裁剪方式")
        ttk.Combobox(grid, textvariable=trim_var, state="readonly",
                     values=list(TRIM_MODE_CHOICES)).grid(row=3, column=1, sticky="ew", padx=(12, 0))
        _row(4, "统一画面")
        ttk.Checkbutton(grid, text="横竖混排等比缩放补黑边", variable=unify_var).grid(
            row=4, column=1, sticky="w", padx=(12, 0))
        _row(5, "画面比例")
        ttk.Combobox(grid, textvariable=ratio_var, state="readonly",
                     values=[value for _t, value in CANVAS_RATIO_CHOICES]).grid(
            row=5, column=1, sticky="ew", padx=(12, 0))
        _row(6, "输出路径")
        ttk.Entry(grid, textvariable=output_var).grid(row=6, column=1, sticky="ew", padx=(12, 0))
        _row(7, "任务标签")
        ttk.Entry(grid, textvariable=label_var).grid(row=7, column=1, sticky="ew", padx=(12, 0))

        result = {"ok": False}

        def confirm() -> None:
            params = {
                "mode": mode_var.get(),
                "crf": crf_var.get(),
                "preset": preset_var.get(),
                "trim_mode": trim_var.get(),
                "unify_canvas": unify_var.get(),
                "canvas_ratio": ratio_var.get(),
                "output": output_var.get(),
                "label": label_var.get(),
            }
            if self.apply_task_params(task, params):
                result["ok"] = True
                win.destroy()
            else:
                messagebox.showwarning("未写回", "参数未通过校验，未改动任务。", parent=win)

        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(btn_row, text="取消", command=win.destroy, width=10).pack(side=tk.RIGHT)
        ttk.Button(btn_row, text="保存参数", command=confirm,
                   style="Accent.TButton", width=12).pack(side=tk.RIGHT, padx=(0, 8))

        self._center_toplevel(win)
        win.grab_set()
        self.root.wait_window(win)
        if result["ok"]:
            self._refresh_task_rows()
            self._save_tasks()
            self.append_log(f"任务参数已更新：{task.label or Path(task.output).name}")

    def retry_task(self, task: MergeTask) -> bool:
        """单任务重试：可重试状态 → 按输出名去重 → 回排队。

        返回是否成功重新入队。状态不可重试、或已有同输出的活跃任务时，
        不重复排队（同一产物在队列里只允许一条活跃任务）。
        """
        if task.status not in RETRYABLE_STATUSES:
            return False
        dup = active_duplicate(self.tasks, task.output, exclude=task)
        if dup is not None:
            self.append_log(
                f"[{task.label}] 已有同输出任务在队列中，不重复入队：{Path(task.output).name}")
            return False
        self._requeue_task(task)
        self._refresh_task_rows()
        self._save_tasks()
        return True

    def retry_failed_tasks(self, only_selected: bool = True) -> None:
        """重试任务：失败 / 已中断 / 已取消 的都能重新排队，完成的不受影响。"""
        if getattr(self, "busy", False) and not self.queue_running:
            return
        selection = set(self.task_tree.selection())
        targets: list[MergeTask] = []
        for index, task in enumerate(self.tasks):
            if task.status not in RETRYABLE_STATUSES:
                continue
            if only_selected and selection and str(index) not in selection:
                continue
            targets.append(task)
        if not targets:
            if selection:
                messagebox.showinfo("没有可重试的任务", "选中的任务里没有失败 / 已中断 / 已取消的项。")
            else:
                messagebox.showinfo("没有可重试的任务", "队列里没有失败 / 已中断 / 已取消的任务。")
            return
        requeued = [t for t in targets if self.retry_task(t)]
        if not requeued:
            return
        self._refresh_task_rows()
        self.append_log(f"重新排队 {len(requeued)} 个任务：{'、'.join(t.label for t in requeued)}")
        # 重试是用户主动发起的，结束时不再弹模态框打断
        self.suppress_queue_dialog = True
        self._ensure_queue()

    def remove_tasks(self) -> None:
        indices = sorted((int(i) for i in self.task_tree.selection()), reverse=True)
        running = [
            self.tasks[i] for i in indices
            if 0 <= i < len(self.tasks) and self.tasks[i].status in ("执行中", "暂停中", "取消中")
        ]
        if running:
            messagebox.showinfo("任务正在执行", "正在执行（含暂停）的任务不能移除，请先取消它。")
            indices = [i for i in indices if 0 <= i < len(self.tasks)
                       and self.tasks[i].status not in ("执行中", "暂停中", "取消中")]
        for index in indices:
            if 0 <= index < len(self.tasks):
                self.tasks.pop(index)
        self._refresh_task_rows()
        self._save_tasks()

    # ---------- 单个任务的暂停 / 继续 / 取消 ----------
    def _selected_tasks(self) -> list[MergeTask]:
        result = []
        for iid in self.task_tree.selection():
            try:
                index = int(iid)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(self.tasks):
                result.append(self.tasks[index])
        return result

    def pause_selected_tasks(self) -> None:
        """暂停选中的任务；没选中就暂停所有正在跑 / 排队中的任务。"""
        targets = self._selected_tasks()
        if not targets:
            targets = [t for t in self.tasks if t.status in ("执行中", "排队中")]
        paused = 0
        for task in targets:
            if task.status in ("执行中", "暂停中"):
                # 置位后 worker 会在当前 ffmpeg 步骤把进程挂起
                task.pause_event.set()
                if task.status == "执行中":
                    task.status = "暂停中"
                paused += 1
            elif task.status == "排队中":
                # 还没开工：留在队列里但不再被调度
                task.pause_event.set()
                task.status = "已暂停"
                paused += 1
        self._refresh_task_rows()
        if paused:
            self._save_tasks()
            self.append_log(f"已暂停 {paused} 个任务（其中执行中的会挂起 FFmpeg 进程，不占 CPU）。")
            self.status_var.set(f"已暂停 {paused} 个任务")
        else:
            self.status_var.set("选中的任务当前不可暂停")

    def resume_selected_tasks(self) -> None:
        """继续选中的任务；没选中就继续所有暂停中的任务。"""
        targets = self._selected_tasks()
        if not targets:
            targets = [t for t in self.tasks if t.status in ("暂停中", "已暂停")]
        resumed = 0
        requeued: list[MergeTask] = []
        for task in targets:
            if task.status in ("暂停中", "已暂停"):
                task.pause_event.clear()
                if task.started:
                    task.status = "执行中"
                else:
                    task.status = "排队中"
                    requeued.append(task)
                resumed += 1
            elif task.status in ("失败", "已中断", "已取消"):
                self._requeue_task(task)
                requeued.append(task)
                resumed += 1
        self._refresh_task_rows()
        if resumed:
            self._save_tasks()
            self.append_log(f"已继续 {resumed} 个任务。")
            self.status_var.set(f"已继续 {resumed} 个任务")
            if requeued:
                # 排队中的任务需要一个队列把它们跑起来
                self._ensure_queue()
        else:
            self.status_var.set("选中的任务当前不需要继续")

    def cancel_selected_tasks(self) -> None:
        """取消选中的任务（执行中的立即停，排队中的直接标记取消）。"""
        targets = self._selected_tasks()
        if not targets:
            self.status_var.set("请先在任务队列里选中要取消的任务")
            return
        count = 0
        for task in targets:
            if self._cancel_task(task):
                count += 1
        self._refresh_task_rows()
        self._save_tasks()
        if count:
            self.append_log(f"已取消 {count} 个任务。")
            self.status_var.set(f"已取消 {count} 个任务")

    def _cancel_task(self, task: MergeTask) -> bool:
        if task.status in ("执行中", "暂停中", "已暂停"):
            task.cancel_event.set()
            if task.started:
                task.status = "取消中"
            else:
                task.status = "已取消"
                task.error = "已取消"
                task.started = False
            return True
        if task.status == "排队中":
            task.status = "已取消"
            task.error = "已取消"
            return True
        return False

    def on_task_press(self, event: tk.Event) -> None:
        """记下拖拽起点（行上或空白处都可以起框）。"""
        self._task_press_item = self.task_tree.identify_row(event.y)
        self._task_anchor = (event.x, event.y)
        if not self._task_press_item:
            self.task_tree.selection_set()

    def on_task_motion(self, event: tk.Event) -> None:
        """按住拖动：矩形框碰到的任务行全部选中。"""
        x0, y0 = self._task_anchor
        if abs(event.y - y0) < 4 and abs(event.x - x0) < 4:
            return
        hits = self._band_hit_rows(self.task_tree, x0, y0, event.x, event.y)
        self._band_show(self.task_tree, x0, y0, event.x, event.y)
        self.task_tree.selection_set(hits)

    def on_task_release(self, _event: tk.Event) -> None:
        self._band_hide(self.task_tree)
        self._task_press_item = ""

    def on_task_double_click(self, event: tk.Event) -> None:
        """双击任务行：用默认播放器播放这个任务的合并结果。"""
        item = self.task_tree.identify_row(event.y)
        if not item:
            return
        index = int(item)
        if not (0 <= index < len(self.tasks)):
            return
        task = self.tasks[index]
        if Path(task.output).is_file():
            self.play_path(task.output)
        else:
            self.status_var.set(f"任务结果还没有生成：{task.label}")

    def on_task_right_click(self, event: tk.Event) -> None:
        """任务队列右键：点已选中的行保留多选，点未选中的行只选它。"""
        item = self.task_tree.identify_row(event.y)
        if item and item not in self.task_tree.selection():
            self.task_tree.selection_set(item)
        if self.task_tree.selection():
            self.task_context_menu.tk_popup(event.x_root, event.y_root)
        else:
            self.task_context_menu.grab_release()

    def on_task_double_click_open(self) -> None:
        """任务队列右键菜单里的「播放结果」。"""
        selection = self.task_tree.selection()
        if not selection:
            self.status_var.set("请先在任务队列里选中一个任务")
            return
        index = int(selection[0])
        if not (0 <= index < len(self.tasks)):
            return
        task = self.tasks[index]
        if Path(task.output).is_file():
            self.play_path(task.output)
        else:
            self.status_var.set(f"任务结果还没有生成：{task.label}")

    def open_task_folder(self) -> None:
        """任务队列右键菜单里的「打开所在文件夹」。"""
        selection = self.task_tree.selection()
        if not selection:
            return
        self._open_task_output(int(selection[0]))

    def _open_task_output(self, index: int) -> None:
        if not 0 <= index < len(self.tasks):
            return
        output = Path(self.tasks[index].output)
        if not output.is_file():
            self.status_var.set(f"输出文件尚未生成：{output}")
            return
        if os.name == "nt":
            try:
                subprocess.run(["explorer", "/select,", str(output)], check=False)
                return
            except OSError:
                pass
        os.startfile(str(output.parent))  # noqa: S606 - explicit user action

    # 这些状态算「已收工」：不再占首页任务列表，收进「历史记录」里
    HISTORY_STATUSES = ("完成", "完成·自检异常", "失败", "已取消", "已中断")

    def _is_history(self, task: "MergeTask") -> bool:
        return task.status in self.HISTORY_STATUSES

    def _visible_task_indices(self) -> list[int]:
        """首页要显示的任务下标（不含历史记录），按最新在上排。"""
        filter_var = getattr(self, "task_filter_var", None)
        kw = filter_var.get().strip() if filter_var is not None else ""
        match = getattr(self, "_task_matches_keyword", None)
        keep = (lambda t: match is None or match(t, kw))
        return self._newest_first(
            [i for i, t in enumerate(self.tasks)
             if not self._is_history(t) and keep(t)]
        )

    def _task_matches_keyword(self, task: "MergeTask", kw: str) -> bool:
        return task_matches_keyword(task, kw)

    def _newest_first(self, indices: list[int]) -> list[int]:
        """入队时间倒序：后加进来的任务排在上面，恢复队列后也一样。

        用 created 排序而不是直接倒转列表，是因为「重新执行」会把任务搬到
        列表末尾、恢复队列时也可能重排，按时间排永远是真实的先后顺序。
        """
        return sorted(
            indices,
            key=lambda i: (self.tasks[i].created or 0.0, i),
            reverse=True,
        )

    def _refresh_task_rows(self) -> None:
        for item in self.task_tree.get_children():
            self.task_tree.delete(item)
        for position, index in enumerate(self._visible_task_indices(), start=1):
            task = self.tasks[index]
            self.task_tree.insert(
                "", "end", iid=str(index),
                values=(position, task.label, task.status, f"{int(task.progress * 100)}%"),
                tags=[_status_tag(task.status)],
            )
        refresh_retry = getattr(self, "_refresh_retry_button", None)
        if refresh_retry is not None:
            refresh_retry()

    def _refresh_retry_button(self) -> None:
        """有可重试的终态任务时，重试按钮提示「重试此次」，否则回默认文案。"""
        try:
            has_retryable = any(t.status in RETRYABLE_STATUSES for t in self.tasks)
            self.retry_btn.configure(text="重试此次" if has_retryable else "重试失败")
        except tk.TclError:
            pass

    def _update_task_row(self, task: MergeTask) -> None:
        """只改这一行的状态/进度，不重建整张表（否则选中状态每 0.2 秒丢一次）。"""
        try:
            index = self.tasks.index(task)
        except ValueError:
            return
        # 刚跑完的任务要移出首页 → 直接重建（历史记录里有它的位置）
        if self._is_history(task):
            self._refresh_task_rows()
            self._refresh_history_rows()
            return
        iid = str(index)
        try:
            if not self.task_tree.exists(iid):
                self._refresh_task_rows()
                return
            self.task_tree.set(iid, "status", task.status)
            self.task_tree.set(iid, "progress", f"{int(task.progress * 100)}%")
            self.task_tree.item(iid, tags=[_status_tag(task.status)])
        except tk.TclError:
            pass

    # ---------- 历史记录（已完成 / 失败 / 取消的任务不再占首页） ----------
    def _history_indices(self) -> list[int]:
        return [i for i, t in enumerate(self.tasks) if self._is_history(t)]

    def reveal_in_explorer(self, path: str) -> None:
        """在资源管理器里定位一个文件（不存在就只提示，不调 explorer 免得弹窗卡住）。"""
        target = Path(path)
        if not target.exists():
            self.status_var.set(f"文件不存在：{target.name}")
            return
        if os.name == "nt":
            try:
                subprocess.run(["explorer", "/select,", str(target)], check=False)
            except OSError as exc:
                messagebox.showerror("无法打开", f"{target}\n{exc}")
        else:
            os.startfile(str(target.parent))  # noqa: S606 - explicit user action

    def _task_time_text(self, task: MergeTask) -> str:
        return task_time_text(task)

    def _in_time_range(self, ts: float, key: str) -> bool:
        return in_time_range(ts, key)

    def _filtered_history_indices(self, kw: str, status: str, range_key: str) -> list[int]:
        """按关键字 / 状态 / 时间范围过滤出历史记录下标。"""
        result: list[int] = []
        for i, t in enumerate(self.tasks):
            if not self._is_history(t):
                continue
            if status != "全部" and t.status != status:
                continue
            if not self._in_time_range(t.created, range_key):
                continue
            if not self._task_matches_keyword(t, kw):
                continue
            result.append(i)
        return result

    def _name_preview_candidates(self) -> list[tuple[str, str]]:
        """命名预览候选：返回 ``(素材组说明, 候选完整路径)``。

        当前列表按自动分组规则拆批；只归为一组（或播放列表）时按单批默认名
        （走命名模板 / 系列名规则）。队列中已有任务的成片一并纳入重名对照。
        """
        candidates: list[tuple[str, str]] = []
        if self.mode_var.get() == "playlist":
            if self.paths:
                candidates.append(("当前列表", self.default_output_path()))
        else:
            groups = group_paths_by_name(self.paths)
            folder = self.archive_folder() if self.archive_var.get() else self.default_output_dir()
            if len(groups) <= 1:
                if len(self.paths) >= 2:
                    candidates.append(("当前列表", self.default_output_path()))
            else:
                for key, members in groups:
                    if len(members) < 2:
                        continue
                    base = build_series_name(members, key) or key
                    base = re.sub(r'[<>:"/\\|?*]', "_", base).strip() or "分组"
                    candidates.append((key, str(Path(folder) / f"{base}.mp4")))
        for task in self.tasks:
            if task.output:
                candidates.append((f"队列任务 · {task.label}", task.output))
        return candidates

    def open_regularize_names(self) -> None:
        """P1-2：批量规整素材文件名（先 dry-run 对照表，确认后才落盘重命名）。"""
        existing = getattr(self, "regularize_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass
        if not self.paths:
            messagebox.showinfo("没有素材", "请先添加需要规整的视频。")
            return

        plan = plan_regularize_names(self.paths)
        renames = [p for p in plan if p["status"] == "rename"]
        blocked = [p for p in plan if p["status"] in ("conflict", "illegal")]

        win = tk.Toplevel(self.root)
        self.regularize_win = win
        win.title("批量规整文件名 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 760, 460)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="批量规整文件名", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="按集号统一命名（剧名 + 两位集号）。先对照表确认，标红项不会被改动；执行后硬盘文件同步重命名。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        tree_box = ttk.Frame(body)
        tree_box.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(
            tree_box, columns=("old", "new", "status", "reason"),
            show="headings", selectmode="extended",
        )
        for key, text, width, anchor in (
            ("old", "原文件名", 250, tk.W), ("new", "规整为", 250, tk.W),
            ("status", "状态", 90, tk.CENTER), ("reason", "说明", 180, tk.W),
        ):
            tree.heading(key, text=text)
            tree.column(key, width=width, anchor=anchor)
        tree.tag_configure("bad", foreground="#C0453C")
        tree.tag_configure("ok", foreground="#2C7A62")
        scroll = ttk.Scrollbar(tree_box, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        status_label = ttk.Label(body, style="Hint.TLabel")
        buttons = ttk.Frame(body)
        buttons.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        status_label.pack(side=tk.BOTTOM, anchor=tk.W, pady=(6, 0))

        for item in plan:
            tags: list[str] = []
            if item["status"] in ("conflict", "illegal"):
                tags = ["bad"]
            elif item["status"] == "rename":
                tags = ["ok"]
            tree.insert(
                "", tk.END,
                values=(item["old_name"], item["new_name"], item["status"], item["reason"]),
                tags=tags,
            )
        status_label.configure(
            text=f"可规整 {len(renames)} 个；冲突/非法 {len(blocked)} 个；其余保持原名。"
        )

        def apply() -> None:
            if not renames:
                messagebox.showinfo("无需改动", "没有需要规整的文件名。", parent=win)
                return
            if blocked:
                messagebox.showwarning(
                    "存在冲突项", "有标红的冲突/非法文件名，请先处理后再执行规整。", parent=win)
                return
            if not messagebox.askyesno(
                "确认重命名", f"将把 {len(renames)} 个文件按上表重命名，是否继续？", parent=win):
                return
            name_map = {
                p["path"]: str(Path(p["path"]).with_name(p["new_name"]))
                for p in renames
            }
            succeeded: dict[str, str] = {}
            failures: list[str] = []
            for old, new in name_map.items():
                try:
                    Path(old).rename(Path(new))
                except OSError as exc:
                    failures.append(f"{Path(old).name}: {exc}")
                    continue
                self._rekey_probe_cache(old, new)
                if old in self.trims:
                    self.trims[new] = self.trims.pop(old)
                succeeded[old] = new
            self.paths = [succeeded.get(p, p) for p in self.paths]
            if failures:
                messagebox.showerror("部分重命名失败", "\n".join(failures[:10]), parent=win)
            if not self.output_path_is_custom():
                self.set_output_path(self.default_output_path())
            self.refresh_list()
            self.append_log(f"批量规整完成：{len(renames) - len(failures)} 个文件已重命名。")
            self.regularize_win = None
            win.destroy()

        apply_btn = ttk.Button(
            buttons, text="执行重命名", command=apply,
            style="Accent.TButton", width=12,
        )
        apply_btn.pack(side=tk.RIGHT, padx=(0, 6))
        ttk.Button(buttons, text="关闭", command=win.destroy, width=8).pack(side=tk.RIGHT)
        if blocked or not renames:
            apply_btn.state(["disabled"])

        def _on_close() -> None:
            self.regularize_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_name_preview(self) -> None:
        """命名预览窗口：出片前列出整批候选成片名，标注重名与非法字符。"""
        existing = getattr(self, "name_preview_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass

        win = tk.Toplevel(self.root)
        self.name_preview_win = win
        win.title("命名预览 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 820, 460)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="命名预览", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="出片前预览整批候选成片名；标红 = 与其他候选重名，含非法字符会被自动替换。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        tree_box = ttk.Frame(body)
        tree = ttk.Treeview(
            tree_box, columns=("group", "name", "status"),
            show="headings", selectmode="extended",
        )
        for key, text, width, anchor in (
            ("group", "素材组", 220, tk.W), ("name", "候选成片名", 380, tk.W),
            ("status", "状态", 120, tk.CENTER),
        ):
            tree.heading(key, text=text)
            tree.column(key, width=width, anchor=anchor)
        tree.tag_configure("duplicate", foreground="#C0453C")
        tree.tag_configure("illegal", foreground="#C0453C")
        scroll = ttk.Scrollbar(tree_box, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        buttons = ttk.Frame(body)
        count_lbl = ttk.Label(body, style="Hint.TLabel")

        candidates = self._name_preview_candidates()
        scanned = scan_name_candidates([path for _, path in candidates])
        dup = sum(1 for s in scanned if s["duplicate"])
        illegal = sum(1 for s in scanned if s["illegal"])
        for (label, _), item in zip(candidates, scanned):
            tags: list[str] = []
            if item["duplicate"]:
                status = "重名"
                tags.append("duplicate")
            elif item["illegal"]:
                status = "含非法字符"
                tags.append("illegal")
            else:
                status = "正常"
            tree.insert("", tk.END, values=(label, item["stem"], status), tags=tags)
        count_lbl.configure(
            text=f"共 {len(scanned)} 个候选，重名 {dup} 个，含非法字符 {illegal} 个。"
        )

        ttk.Button(buttons, text="关闭", command=win.destroy, width=8).pack(side=tk.RIGHT)

        # 底部先贴底预留自然高度，表格最后填充中间，避免窗口偏矮把文字裁掉
        buttons.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        count_lbl.pack(side=tk.BOTTOM, anchor=tk.W, pady=(6, 0))
        tree_box.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        def _on_close() -> None:
            self.name_preview_win = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _on_close)

    def open_history_dialog(self) -> None:
        """历史记录窗口：查看、播放、重试、清理已收工的任务。"""
        existing = getattr(self, "history_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    self._refresh_history_rows()
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                pass

        win = tk.Toplevel(self.root)
        self.history_win = win
        win.title("历史记录 · 视频无损合并")
        win.transient(self.root)
        self._center_toplevel(win, 920, 540)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="历史记录", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            body,
            text="已完成 / 完成但自检异常 / 失败 / 已取消 / 已中断 的任务都在这里；双击一行 = 播放结果。",
            style="Hint.TLabel",
        ).pack(anchor=tk.W, pady=(2, 8))

        filter_bar = ttk.Frame(body)
        filter_bar.pack(fill=tk.X, pady=(0, 8))
        hist_kw = tk.StringVar()
        hist_status = tk.StringVar(value="全部")
        hist_range = tk.StringVar(value="全部时间")
        ttk.Label(filter_bar, text="关键字", style="Hint.TLabel").pack(side=tk.LEFT)
        ttk.Entry(filter_bar, textvariable=hist_kw, width=18).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(filter_bar, text="状态", style="Hint.TLabel").pack(side=tk.LEFT)
        ttk.Combobox(
            filter_bar, textvariable=hist_status, state="readonly", width=14,
            values=("全部",) + self.HISTORY_STATUSES,
        ).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(filter_bar, text="时间", style="Hint.TLabel").pack(side=tk.LEFT)
        ttk.Combobox(
            filter_bar, textvariable=hist_range, state="readonly", width=10,
            values=("全部时间", "今天", "近7天", "近30天"),
        ).pack(side=tk.LEFT, padx=(4, 0))
        for _var in (hist_kw, hist_status, hist_range):
            _var.trace_add("write", lambda *_: self._refresh_history_rows())

        tree_box = ttk.Frame(body)
        tree = ttk.Treeview(
            tree_box, columns=("time", "name", "status", "reason", "output"),
            show="headings", selectmode="extended",
        )
        for key, text, width, anchor in (
            ("time", "入队时间", 90, tk.W), ("name", "任务", 160, tk.W),
            ("status", "状态", 100, tk.CENTER), ("reason", "原因", 230, tk.W),
            ("output", "输出文件", 300, tk.W),
        ):
            tree.heading(key, text=text)
            tree.column(key, width=width, anchor=anchor)
        for tag, color in STATUS_TAG_COLORS.items():
            tree.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(tree_box, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.history_tree = tree

        empty_lbl = ttk.Label(tree_box, style="Hint.TLabel")
        self._history_empty_lbl = empty_lbl

        count_var = tk.StringVar(value="")
        count_lbl = ttk.Label(body, textvariable=count_var, style="Hint.TLabel")

        buttons = ttk.Frame(body)

        def selected_tasks() -> list[MergeTask]:
            result: list[MergeTask] = []
            for iid in tree.selection():
                try:
                    index = int(iid)
                except (TypeError, ValueError):
                    continue
                if 0 <= index < len(self.tasks):
                    result.append(self.tasks[index])
            return result

        def play_selected() -> None:
            for task in selected_tasks():
                if task.output and Path(task.output).is_file():
                    self.play_path(task.output)
                    return
            messagebox.showinfo("找不到结果", "选中的任务没有可播放的输出文件。")

        def open_folder() -> None:
            for task in selected_tasks():
                if task.output and Path(task.output).exists():
                    self.reveal_in_explorer(task.output)
                    return
            messagebox.showinfo("找不到结果", "选中的任务没有可用的输出文件。")

        def show_reason() -> None:
            targets = selected_tasks()
            if not targets:
                messagebox.showinfo("查看原因", "请先选中一条任务。")
                return
            task = targets[0]
            reason = task_reason(task)
            if not reason:
                messagebox.showinfo("查看原因", "该任务没有记录错误原因。")
                return
            messagebox.showinfo(
                f"任务原因 · {task.label}", reason, parent=win)

        def requeue_selected() -> None:
            targets = [t for t in selected_tasks() if t.status != "完成·自检异常"]
            if not targets:
                messagebox.showinfo("没有可重跑的任务", "请先选中要重新执行的任务。")
                return
            requeued = 0
            for task in targets:
                if active_duplicate(self.tasks, task.output, exclude=task) is not None:
                    continue
                self._requeue_task(task)
                requeued += 1
            if not requeued:
                return
            self._refresh_task_rows()
            self._refresh_history_rows()
            self._save_tasks()
            self.append_log(f"从历史记录重新排队 {requeued} 个任务。")
            self._ensure_queue()

        def load_to_list() -> None:
            targets = selected_tasks()
            if not targets:
                messagebox.showinfo("载入素材", "请先选中一条任务。")
                return
            task = targets[0]
            count = self._load_history_to_list(task)
            if count == 0:
                messagebox.showinfo(
                    "素材已不存在", "这条任务的源文件都已不在原位置。", parent=win)
                return
            self.append_log(f"已从历史记录载入 {count} 个素材到列表，可按当前设置重新合并。")
            messagebox.showinfo(
                "载入素材", f"已载入 {count} 个素材到列表，可按当前设置重新合并。",
                parent=win)

        def remove_selected() -> None:
            targets = selected_tasks()
            if not targets:
                return
            if not messagebox.askyesno(
                "移除记录",
                f"将从历史记录移除 {len(targets)} 条记录？此操作不可撤销。\n"
                "（已生成的视频文件不会被删除。）",
                parent=win,
            ):
                return
            for task in targets:
                if task in self.tasks:
                    self.tasks.remove(task)
            self._refresh_task_rows()
            self._refresh_history_rows()
            self._save_tasks()

        def clear_history() -> None:
            indices = self._history_indices()
            if not indices:
                return
            if not messagebox.askyesno(
                "清空历史",
                f"将清空全部 {len(indices)} 条历史记录？此操作不可撤销。\n"
                "（只清记录，不删除已生成的视频文件。）",
                parent=win,
            ):
                return
            self.tasks = [t for i, t in enumerate(self.tasks) if i not in set(indices)]
            self._refresh_task_rows()
            self._refresh_history_rows()
            self._save_tasks()

        def clear_finished() -> None:
            finished = [t for t in self.tasks if t.status == "完成"]
            if not finished:
                messagebox.showinfo("没有可清理的记录", "当前历史里没有纯「完成」的任务。")
                return
            if not messagebox.askyesno(
                "清理已完成",
                f"将移除 {len(finished)} 条已完成记录？此操作不可撤销。\n"
                "（失败 / 自检异常 / 取消 / 中断的记录会保留；不删除视频文件。）",
                parent=win,
            ):
                return
            self.tasks = [t for t in self.tasks if t.status != "完成"]
            self._refresh_task_rows()
            self._refresh_history_rows()
            self._save_tasks()

        btn_play = ttk.Button(buttons, text="播放结果", command=play_selected, width=10)
        btn_play.pack(side=tk.LEFT)
        btn_folder = ttk.Button(buttons, text="打开所在文件夹", command=open_folder, width=14)
        btn_folder.pack(side=tk.LEFT, padx=(6, 0))
        btn_reason = ttk.Button(buttons, text="查看原因", command=show_reason, width=10)
        btn_reason.pack(side=tk.LEFT, padx=(6, 0))
        btn_requeue = ttk.Button(buttons, text="重新执行", command=requeue_selected, width=10)
        btn_requeue.pack(side=tk.LEFT, padx=(6, 0))
        btn_load = ttk.Button(buttons, text="载入素材", command=load_to_list, width=10)
        btn_load.pack(side=tk.LEFT, padx=(6, 0))
        btn_remove = ttk.Button(buttons, text="移除记录", command=remove_selected, width=10)
        btn_remove.pack(side=tk.LEFT, padx=(6, 0))
        btn_finished = ttk.Button(buttons, text="清理已完成", command=clear_finished, width=11)
        btn_finished.pack(side=tk.LEFT, padx=(6, 0))
        btn_clear = ttk.Button(buttons, text="清空历史", command=clear_history, width=10)
        btn_clear.pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(buttons, text="关闭", command=win.destroy, width=8).pack(side=tk.RIGHT)
        # 批量/清理按钮：无历史记录时置灰；选中依赖按钮保持可点，由闭包内提示兜底。
        self._history_batch_btns = [btn_finished, btn_clear]

        # 底部按钮栏先贴底预留自然高度，计数行排在其上方，表格再填充中间剩余空间；
        # 否则窗口偏矮时按钮栏会被压到最小高度，文字被裁掉不显示。
        buttons.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
        count_lbl.pack(side=tk.BOTTOM, anchor=tk.W, pady=(6, 0))
        tree_box.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        tree.bind("<Double-Button-1>", lambda _e: play_selected())

        def update_btn_state() -> None:
            total = len(self._history_indices())
            # 批量/清理类按钮：无历史记录时置灰；选中依赖的按钮保持可点，
            # 未选中时由各闭包内的提示兜底（禁用态按钮 invoke 不会执行命令）。
            for b in self._history_batch_btns:
                b.configure(state=tk.NORMAL if total > 0 else tk.DISABLED)

        def refresh() -> None:
            for item in tree.get_children():
                tree.delete(item)
            kw = hist_kw.get().strip()
            status = hist_status.get()
            range_key = hist_range.get()
            filtered = self._newest_first(
                self._filtered_history_indices(kw, status, range_key))
            for index in filtered:
                task = self.tasks[index]
                tree.insert(
                    "", "end", iid=str(index),
                    values=(self._task_time_text(task), task.label, task.status,
                            short_text(task_reason(task)), task.output or ""),
                    tags=[_status_tag(task.status)],
                )
            total = len(self._history_indices())
            count_var.set(f"显示 {len(filtered)} / 共 {total} 条")
            if not filtered:
                msg = "还没有历史记录，合并完成的任务会出现在这里" if total == 0 else "没有符合筛选条件的记录"
                empty_lbl.configure(text=msg)
                empty_lbl.place(relx=0.5, rely=0.4, anchor=tk.CENTER)
            else:
                empty_lbl.place_forget()
            update_btn_state()

        tree.bind("<<TreeviewSelect>>", lambda _e: update_btn_state())

        self._history_refresh = refresh
        refresh()

    def _refresh_history_rows(self) -> None:
        callback = getattr(self, "_history_refresh", None)
        if callback is None:
            return
        try:
            callback()
        except tk.TclError:
            pass

    def _task_progress(self, task: MergeTask, fraction: float, text: str, single: bool = True) -> None:
        task.progress = max(0.0, min(1.0, fraction))
        if single:
            self.apply_progress(fraction, text)
        self._update_task_row(task)

    def _task_pause_state(self, task: MergeTask, paused: bool) -> None:
        """FFmpeg 真的被挂起 / 恢复时的回调。"""
        task.paused = paused
        if task.status in ("已取消", "取消中", "完成", "完成·自检异常", "失败", "已中断"):
            return
        task.status = "已暂停" if paused else "执行中"
        self._update_task_row(task)
        if paused:
            self.status_var.set(f"已暂停：{task.label}（点「继续」接着跑）")
            self.append_log(f"[{task.label}] 已暂停，FFmpeg 进程已挂起。")
        else:
            self.status_var.set(f"已继续：{task.label}")
            self.append_log(f"[{task.label}] 已继续合并。")

    def _task_log(self, task: MergeTask, text: str) -> None:
        if self.queue_running and len(self.tasks) > 1:
            self.append_log(f"[{task.label}] {text}")
        else:
            self.append_log(text)

    @staticmethod
    def _cleanup_temps(temps: list[str]) -> None:
        cleanup_temps(temps)

    # ---------- 输出自检 + 自动删素材 ----------
    def _verify_task_output(self, task: MergeTask) -> tuple[bool, str]:
        """按任务记录核实成品：时长、帧数、音轨、源缺口都要对得上。"""
        output = Path(task.output)
        if not output.is_file():
            return False, "输出文件不存在"
        ffprobe = find_binary(
            "ffprobe",
            str(Path(task.ffmpeg).with_name("ffprobe.exe")) if task.ffmpeg else None,
        )
        if not ffprobe:
            return False, "未找到 ffprobe，无法自检"
        infos = task.infos or []
        try:
            expected_audio = (
                expected_output_duration(infos, audio=True)
                if infos and all(i.audio_codec for i in infos) else 0.0
            )
        except Exception:  # noqa: BLE001 - 自检不因为估算失败而中断
            expected_audio = 0.0
        source_has_audio = bool(infos) and any(i.audio_codec for i in infos)
        verified, detail = verify_output(
            str(output), ffprobe,
            task.effective_duration or task.expected_duration,
            task.effective_frames or task.expected_frames,
            expected_audio, task.source_gaps,
            ffmpeg=task.ffmpeg,
            source_has_audio=source_has_audio,
            check_silence=True,
        )
        # 接缝自动抽检：时长对齐 + 关键帧分布 + 画面连续性，分级 OK / 需人工；
        # 结构化结果落证据 JSON 并绑到任务，只附加提示，不翻转自检通过/失败判定。
        try:
            seam_audit = self._run_seam_audit(task, str(output), infos)
            if seam_audit.get("status") == "needs_review" and seam_audit.get("message"):
                detail = f"{detail}  ⚠ {seam_audit['message']}"
            review = review_seams(str(output), infos, task.ffmpeg, ffprobe)
            if review.get("message"):
                detail = f"{detail}  ⚠ {review['message']}"
            drift = drift_report(infos)
            if drift:
                detail = f"{detail}  ⚠ {drift}"
        except Exception as exc:  # noqa: BLE001 - 复核异常不影响主自检结论
            record_exception(exc, "接缝复核")
        return verified, detail

    def _run_seam_audit(self, task: MergeTask, output: str, infos: list) -> dict:
        """合并完跑接缝抽检：自动落证据 JSON，把路径绑到队列条目。

        只产出抽检结论与证据，不翻转自检通过/失败；落盘 / 解析异常一律吞掉，
        不影响合并主流程。返回结构化抽检结果（含 evidence_path）。
        """
        result: dict = {}
        try:
            ffprobe = find_binary(
                "ffprobe",
                str(Path(task.ffmpeg).with_name("ffprobe.exe")) if task.ffmpeg else None,
            )
            evidence_path = seam_evidence_path(task.label or task.output, output)
            meta = {
                "task_id": task.label or task.output,
                "label": task.label,
                "output": output,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
                "evidence_path": str(evidence_path),
            }
            result = audit_seams(
                output, infos, task.ffmpeg, ffprobe,
                evidence_path=str(evidence_path), meta=meta,
            )
            task.seam_audit = result
        except Exception as exc:  # noqa: BLE001 - 复核异常不影响主自检结论
            record_exception(exc, "接缝抽检落证据")
        return result

    def _auto_delete_sources(self, task: MergeTask, verified: bool) -> None:
        """自检通过后，把这次合并用过的素材删掉（移到回收站）。

        判定全部走 merger.delete_policy 纯函数；本方法只负责取开关、落审计、
        把可删路径交给回收站通道。只有 verified 才动手：自检异常 / 失败 /
        取消一律保留素材原样，判定分支与旧行为逐条一致，不新增删除条件。
        """
        # 被其他活动任务占用的素材（同一素材出不同成片时不能删）
        occupied_paths: set[str] = {
            path for other in self.tasks
            if other is not task and other.status in ACTIVE_STATUSES
            for path in other.paths
        }
        decision = decide_source_deletion(
            verified=verified,
            mode=task.mode,
            is_replace=task.is_replace,
            effective_duration=task.effective_duration,
            paths=task.paths,
            output=task.output,
            protected_paths=task.protected_paths,
            occupied_paths=occupied_paths,
            auto_delete_enabled=self.auto_delete_var.get(),
        )
        task_id = task.label or task.output
        if decision.decision == DECISION_KEEP:
            if decision.reason_code == REASON_PARTIAL:
                # 这次合并只用了素材的一部分（时间裁剪 / 片段替换）：删掉原片会
                # 连带丢掉没参与合并的画面，所以这类任务一律保留素材。
                self.append_log(
                    "本次任务是时间裁剪或片段替换，素材里还有没用到的内容，为避免误删已保留素材。"
                )
            record_delete_decision(
                task_id=task_id,
                decision=decision.decision,
                reason=decision.reason_code,
                files=decision.files,
                channel=CHANNEL_NONE,
                excluded=decision.excluded,
            )
            return
        deleted, failed = delete_files_to_recycle_bin(decision.files)
        record_delete_decision(
            task_id=task_id,
            decision=DECISION_DELETE,
            reason=decision.reason_code,
            files=deleted,
            channel=CHANNEL_RECYCLE_BIN,
            excluded=decision.excluded,
            failed=failed,
        )
        if deleted:
            self._forget_paths(deleted)
            names = "、".join(Path(p).name for p in deleted[:4])
            if len(deleted) > 4:
                names += f" 等 {len(deleted)} 个"
            self.append_log(
                f"合并自检通过，已把 {len(deleted)} 个已合并素材移到回收站（可还原）：{names}"
            )
            self.status_var.set(f"已删除 {len(deleted)} 个已合并素材（回收站）")
        if failed:
            self.append_log(
                "⚠ 有 " + str(len(failed)) + " 个素材删除失败（可能被占用）："
                + "、".join(Path(p).name for p in failed[:4])
            )

    def on_task_done(
        self, task: MergeTask, ok: bool, message: str, temps: list[str],
        final_frames: int, expected_audio: float,
    ) -> None:
        """Finish a task: clean temps, verify, then update the queue ledger."""
        task.started = False
        task.paused = False
        task.pause_event.clear()
        if task.abandoned:
            # 队列被整体停止：这个任务只来得及写一半，产物必须删掉，
            # 否则下次自动分组会因为「文件已存在」改名成 xxx_2.mp4。
            if not ok:
                self._delete_partial_output(task.output)
            self._cleanup_temps(temps)
            self._save_tasks()
            return
        if task.via_single and not self.queue_running:
            # on_merge_done 负责清理 temps、自检、自动删素材与弹窗
            self.on_merge_done(
                ok, message, task.output, temps,
                task.effective_duration or task.expected_duration, final_frames,
                task.source_size, task.mode, task.reencoded, expected_audio,
                task.source_gaps,
                task.effective_duration or sum(i.real_duration for i in task.infos),
                task=task,
            )
            return

        self._cleanup_temps(temps)
        if not ok:
            # 队列路径以前只清 temps，半成品 MP4 会留在输出目录里占着磁盘。
            self._delete_partial_output(task.output)
        verified = False
        detail = ""
        if ok:
            verified, detail = self._verify_task_output(task)
            task.verified = verified
            task.verify_detail = detail
            self.append_log(f"[{task.label}] {detail}")
        if task.cancel_event.is_set():
            task.status = "已取消"
            task.error = "已取消"
        elif ok and verified:
            task.status = "完成"
            task.progress = 1.0
            task.error = ""
        elif ok:
            task.status = "完成·自检异常"
            task.progress = 1.0
            task.error = build_error_text(ERR_VERIFY_FAILED, detail)
        else:
            task.status = "失败"
            task.error = message
        self._update_task_row(task)
        self._task_log(
            task,
            "合并完成" if ok and verified else (
                f"合并完成但自检异常：{detail}" if ok else f"合并失败：{message}"
            ),
        )
        self._auto_delete_sources(task, verified)
        self._save_tasks()
        if task.status in ("完成", "完成·自检异常"):
            self._show_result_summary(task)
        self._maybe_finish_queue()

    def _show_result_summary(self, task: MergeTask) -> None:
        """首页不再弹完成框，用对比栏给最近完成的任务留个结果摘要。"""
        path = Path(task.output)
        lines = [f"最近完成：{path.name}", f"位置：{path.parent}"]
        try:
            info = probe(str(path), task.ffprobe)
            lines.append(
                f"时长 {format_clock(info.real_duration)} · "
                f"{info.width}x{info.height} · {format_size(info.size)}"
            )
        except Exception:  # noqa: BLE001 - 摘要读不到就只显示路径
            pass
        if task.status == "完成·自检异常":
            lines.append(f"⚠ 自检异常：{task.verify_detail}")
        lines.append("历史记录里可以回看、重试、播放结果。")
        self.compare_var.set("\n".join(lines))
        self.status_var.set(f"完成：{path.name}")

    @staticmethod
    @staticmethod
    def _delete_partial_output(output: str) -> None:
        delete_partial_output(output)

    def on_prepare_error(self, exc: Exception, temps: list[str], task: MergeTask | None = None) -> None:
        self._cleanup_temps(temps)
        log_ref = record_exception(exc, f"任务 {task.label if task else '单任务'}")
        detail = str(exc)
        if log_ref:
            detail = f"{detail}（详细日志：{log_ref}）"
        if task is not None and (task.abandoned or self.queue_running or not task.via_single):
            if task.abandoned:
                # 队列被停掉时，这个任务可能只写了一半，产物要删掉。
                self._delete_partial_output(task.output)
                return
            task.status = "失败"
            task.error = detail
            task.started = False
            self._delete_partial_output(task.output)
            self._update_task_row(task)
            self.append_log(f"[{task.label}] 预处理失败：{exc}")
            self._save_tasks()
            self._maybe_finish_queue()
            return
        if task is not None:
            task.status = "失败"
            task.error = detail
            task.started = False
            self._update_task_row(task)
            self._save_tasks()
        self.set_busy(False)
        self.status_var.set("预处理失败")
        self.append_log(f"预处理失败：{exc}")
        messagebox.showerror("预处理失败", str(exc))

    def apply_progress(self, fraction: float, text: str) -> None:
        self.status_var.set(text)

    @staticmethod
    def build_comparison(
        source_duration: float, source_size: int,
        out_duration: float, out_size: int, mode: str,
        source_gaps: list[tuple[str, int, float]] | None = None,
        real_content_duration: float = 0.0,
    ) -> str:
        duration_delta = out_duration - source_duration
        size_delta = out_size - source_size
        size_pct = (size_delta / source_size * 100) if source_size else 0.0
        duration_note = (
            "时长一致" if abs(duration_delta) <= 1.0 else "时长存在差异，请查看自检结果"
        )
        source_text = format_time(source_duration)
        if source_gaps and real_content_duration > 0:
            source_text = (
                f"{format_time(real_content_duration)} 有效内容"
                f" / {format_time(source_duration)} 时间轴"
            )
        lines = [
            "合并后对比：",
            f"  素材 {source_text} / {format_size(source_size)}"
            f"  →  输出 {format_time(out_duration)} / {format_size(out_size)}",
            f"  时长差 {duration_delta:+.2f} 秒（{duration_note}）；"
            f"大小差 {format_size(abs(size_delta))}（{size_pct:+.1f}%）",
        ]
        if source_gaps:
            missing_frames = sum(item[1] for item in source_gaps)
            missing_seconds = sum(item[2] for item in source_gaps)
            lines.append(
                f"  ⚠ {len(source_gaps)} 个源文件不完整，共缺少 {missing_frames} 帧"
                f"（{missing_seconds:.1f} 秒）；输出保留了原时间轴，缺口处为空白"
            )
        if mode == "lossless":
            lines.append(
                "  体积接近，视频为原始码流无损复制"
                if abs(size_pct) <= 5 else
                "  体积差异较大：可能已自动切换重编码，或音频被重新编码"
            )
        else:
            lines.append(f"  {MODE_CODEC_LABEL.get(mode, 'H264')} 重编码模式：体积变化属正常，画质以 CRF 设定为准")
        return "\n".join(lines)

    def on_merge_done(
        self, ok: bool, message: str, output: str, temps: list[str],
        expected_duration: float = 0.0, expected_frames: int = 0,
        source_size: int = 0, merge_mode: str = "lossless",
        reencoded: list[int] | None = None,
        expected_audio_duration: float = 0.0,
        source_gaps: list[tuple[str, int, float]] | None = None,
        real_content_duration: float = 0.0,
        task: MergeTask | None = None,
    ) -> None:
        # 先把日志尾部读出来再删临时文件 —— 之前是删完才读，
        # 结果永远读不到内容，取消/失败时看不到任何原因。
        log_tail = ""
        if temps:
            log_tail = read_log_tail(temps[0])
        for path in temps:
            try:
                candidate = Path(path)
                if candidate.is_dir():
                    shutil.rmtree(candidate, ignore_errors=True)
                else:
                    candidate.unlink(missing_ok=True)
            except OSError:
                pass
        self.set_busy(False)
        if ok:
            ffprobe = find_binary("ffprobe", str(Path(self.ffmpeg_var.get()).with_name("ffprobe.exe")))
            source_has_audio = None
            if task is not None and task.infos:
                source_has_audio = any(i.audio_codec for i in task.infos)
            verified, detail = verify_output(
                output, ffprobe, expected_duration, expected_frames,
                expected_audio_duration, source_gaps,
                ffmpeg=self.ffmpeg_var.get(),
                source_has_audio=source_has_audio,
                check_silence=True,
            ) if ffprobe else (False, "未找到 ffprobe，跳过自检")
            self.append_log(detail)
            self.status_var.set("合并完成" if verified else "合并完成（自检异常）")
            if task is not None:
                task.verified = verified
                task.verify_detail = detail
                task.status = "完成" if verified else "完成·自检异常"
                task.progress = 1.0
                task.error = "" if verified else detail
                self._run_seam_audit(task, output, task.infos)
                self._update_task_row(task)
            try:
                info = probe(output, ffprobe)
                out_duration = info.video_duration or info.duration
                out_size = Path(output).stat().st_size if Path(output).is_file() else 0
                summary = (
                    f"输出：{output}\n"
                    f"时长：{format_time(info.duration)}  分辨率：{info.size_label}  编码：{info.codec_label}"
                    f"  {frames_per_second(info.time_fps)}fps"
                    + ("（可变帧率）" if info.vfr else "")
                )
                compare = self.build_comparison(
                    expected_duration, source_size, out_duration, out_size, merge_mode,
                    source_gaps,
                    real_content_duration=real_content_duration,
                )
                if reencoded and merge_mode == "lossless":
                    total_segments = len(task.paths) if task else len(self.paths)
                    compare += (
                        f"\n  逐段处理：{len(reencoded)} 段单独重编码，"
                        f"{max(total_segments - len(reencoded), 0)} 段原始码流零损失"
                    )
                if task is not None and task.is_replace:
                    compare += (
                        f"\n  片段替换：成片 = 原片前面 + 替换片段 + 原片后面，"
                        f"共 {format_time(task.effective_duration or task.expected_duration)}；"
                        "原片与替换片段都未被改动"
                    )
                    if getattr(task, "trim_drift", ""):
                        compare += "\n  " + task.trim_drift
                elif task is not None and task.effective_duration:
                    compare += (
                        f"\n  已按裁剪区间截取：参与合并 {format_time(task.effective_duration)}"
                        f"（素材原长 {format_time(task.expected_duration)}），"
                        "素材原文件未被改动"
                    )
                self.compare_var.set(compare)
                summary += "\n" + compare
            except Exception:  # noqa: BLE001
                summary = f"输出：{output}"
            summary += "\n" + detail
            self.append_log(summary)
            if verified:
                messagebox.showinfo("合并完成", summary)
            else:
                messagebox.showwarning("输出自检异常", summary + "\n\n请检查运行日志，必要时用 H264 重编码模式重试。")
            if self.open_folder_var.get():
                self.open_output_folder()
            # 关键顺序：先自检、再弹窗告诉用户结果，最后才删素材
            if task is not None:
                self._auto_delete_sources(task, verified)
                self._save_tasks()
        else:
            self.status_var.set(message)
            if log_tail:
                self.append_log(log_tail)
            if Path(output).is_file():
                try:
                    Path(output).unlink()
                    self.append_log("已删除未完成的输出文件。")
                except OSError:
                    pass
            if task is not None:
                cancelled = "取消" in message
                task.status = "已取消" if cancelled else "失败"
                task.error = "已取消" if cancelled else message
                task.progress = 0.0 if cancelled else task.progress
                self._update_task_row(task)
                self._save_tasks()
            if "取消" in message:
                # 用户主动取消不是错误，不用弹红色的失败框。
                self.append_log("已取消合并，临时文件已清理。")
                return
            messagebox.showerror("合并失败", message + "\n\n详情见运行日志。")

    def cancel_merge(self) -> None:
        if self.queue_running:
            # 取消所有任务。正在跑的会立刻停（ffmpeg 被杀掉），还没开始的
            # 直接从线程池里丢弃 —— 否则它们会在前一个任务腾出位置后又跑起来，
            # 白白再写一遍临时文件。
            self.queue_generation += 1
            self._shutdown_executor(cancel_futures=True)
            for task in self.tasks:
                if task.status in ("执行中", "排队中", "暂停中", "已暂停"):
                    task.cancel_event.set()
                    task.status = "已取消"
                    task.error = "已取消"
                    task.abandoned = True
                    task.started = False
                    task.pause_event.clear()
            self.queue_running = False
            self.run_queue_var.set("开始队列")
            self.set_busy(False)
            self.status_var.set("已取消所有任务")
            self.append_log("已取消所有任务，未完成的临时数据已清理。")
            self._refresh_task_rows()
            self._save_tasks()
        else:
            self.cancel_event.set()
            self.status_var.set("正在取消...")

    def on_close(self) -> None:
        if getattr(self, "settings_win", None) is not None:
            try:
                self.settings_win.grab_release()
            except tk.TclError:
                pass
        if self.queue_running:
            self.stop_queue()
        elif getattr(self, "busy", False):
            # 单任务还在跑（可能处于暂停）：先取消，别把挂起的 ffmpeg 留在后台
            self.cancel_merge()
        self._shutdown_executor(cancel_futures=True)
        self.config["ffmpeg"] = self.ffmpeg_var.get()
        self.config["mode"] = self.mode_var.get()
        self.config["preset"] = self.preset_var.get()
        self.config["open_folder"] = self.open_folder_var.get()
        self.config["ssd_workspace"] = self.ssd_var.get()
        self.config["ssd_dir"] = self.ssd_dir_var.get()
        self.config["output_dir"] = self.output_dir_var.get()
        self.config["unify_output"] = self.unify_output_var.get()
        self.config["concurrency"] = int(self.concurrency_var.get())
        self.config["theme"] = self.theme_var.get()
        self.config["wait_download"] = self.wait_download_var.get()
        self.config["deep_probe"] = self.deep_probe_var.get()
        self.config["archive_output"] = self.archive_var.get()
        self.config["auto_delete_sources"] = self.auto_delete_var.get()
        self.config["trim_mode"] = self.trim_mode_var.get()
        self.config["unify_canvas"] = self.unify_canvas_var.get()
        self.config["canvas_ratio"] = self.canvas_ratio
        self.config["name_template"] = self.name_template_var.get()
        self.config["name_suffix"] = self.name_suffix_var.get().strip()
        self.config["intro_path"] = self.intro_var.get().strip()
        self.config["outro_path"] = self.outro_var.get().strip()
        # 关窗前把队列落到磁盘：下次打开任务还在
        self._save_tasks()
        try:
            self.config["window_geometry"] = self.root.geometry()
        except tk.TclError:
            pass
        crf_text = self.crf_var.get().split("（", 1)[0]
        try:
            self.config["crf"] = int(crf_text)
        except ValueError:
            pass
        save_config(self.config)
        # 取消尚未触发的挂起 after 任务，避免窗口销毁后回调命中失效命令
        for after_id in (getattr(self, "_cleanup_after_id", None),):
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
        self.root.destroy()


def _parse_ui_scale(argv: list[str]) -> float:
    """解析 ``--ui-scale <float>``，只调整 Tk 字号缩放；缺省 / 非法回到 1.0。

    仅用于三档缩放（1.0 / 1.25 / 1.5）无头布局复核，不改动配置与界面布局逻辑。
    """
    for i, arg in enumerate(argv):
        if arg == "--ui-scale" and i + 1 < len(argv):
            try:
                scale = float(argv[i + 1])
            except ValueError:
                return 1.0
            return scale if scale > 0 else 1.0
    return 1.0


def main() -> None:
    ui_scale = _parse_ui_scale(sys.argv[1:])
    root = DndTk() if DndTk is not None else tk.Tk()
    root.withdraw()  # 先隐藏，构建完并定位好再显示，避免默认位置闪一下
    if ui_scale != 1.0:
        root.tk.call("tk", "scaling", ui_scale)
    app = VideoMergerApp(root)
    root.deiconify()
    root.update_idletasks()
    root.lift()
    root.mainloop()


if __name__ == "__main__":
    main()
