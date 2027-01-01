"""合并任务的数据模型。"""

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(eq=False)
class MergeTask:
    """Immutable snapshot of one merge job, executed independently in a worker."""

    paths: list[str]
    names: list[str]
    output: str
    mode: str
    crf: int
    preset: str
    use_nvenc: bool
    base_spec: dict
    reencoded: list[int]
    flags: list[tuple[bool, str]]
    infos: list
    source_size: int
    expected_duration: float
    expected_frames: int
    ssd_enabled: bool
    ssd_dir: str
    ffmpeg: str
    ffprobe: str
    source_gaps: list[tuple[str, int, float]] = field(default_factory=list)
    label: str = ""
    status: str = "排队中"
    progress: float = 0.0
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # 置位即暂停：worker 会在下一个 ffmpeg 步骤（或当场挂起进程）停下来等待
    pause_event: threading.Event = field(default_factory=threading.Event)
    error: str = ""
    abandoned: bool = False  # 队列被整体停止，完成任务不再走单任务弹窗
    # 下面几项只用于界面与持久化，不参与合并计算
    created: float = field(default_factory=time.time)  # 入队时间，恢复队列时排序用
    verified: bool = False      # 输出自检是否通过（自动删素材的前提）
    verify_detail: str = ""     # 自检结论原文
    via_single: bool = False    # 由「开始合并」直接发起（走弹窗/进度条）
    started: bool = False       # 已经被某个 worker 接手执行（用于区分「排队中暂停」）
    paused: bool = False        # 进程是否真的已被挂起
    # 裁剪：与 paths 一一对应，(开始秒, 结束秒)，(0, 0) 表示这段不裁；
    # trim_mode 是切割方式（copy=无损 keyframe 对齐 / exact=帧级精确重编码）。
    trims: list[tuple[float, float]] = field(default_factory=list)
    trim_mode: str = "copy"
    # 裁剪后重新计算的预期值（自检用）：0 表示这次没有裁剪，沿 expected_*
    effective_duration: float = 0.0
    effective_frames: int = 0
    # 片段替换任务：素材是本任务临时拼的（原片会出现两次），自动删素材一律不触发
    is_replace: bool = False
    # 任务类型：merge=合并/替换（既有链路）；crop=片段裁剪（独立成片的多段导出）
    kind: str = "merge"
    # kind=crop 时的裁剪计划：每项 {path,start,end,out_path,stem,seg,mode,status}
    clip_plan: list[dict] = field(default_factory=list)
    # 裁剪完成后是否把产物加回合并素材列表（仅 crop 任务用）
    add_back: bool = False
    # 重编码时的缩放方式：plain=直接缩放（宽高比一致）；canvas=等比缩放加黑边
    scale_mode: str = "plain"
    # 这个任务是否要统一画面尺寸（横竖混排时等比缩放 + 补黑边）
    unify_canvas: bool = False
    # 画面比例（剪映那套）：auto=适应原始；其余按比例定画布，见 merge_core
    canvas_ratio: str = "auto"
    # 无损切割对齐关键帧造成的切口偏差提示（空串=没有偏差提醒）
    trim_drift: str = ""
    # 不参与自动删除的素材路径（如复用的片头/片尾模板，删除后下次还要用）
    protected_paths: list[str] = field(default_factory=list)
    # 成片容器元数据标签（title/artist/comment/date），空字典=不写标签
    metadata: dict = field(default_factory=dict)
    # 接缝自动抽检结构化结果（merge_core.audit_seams 产出）；仅界面/当次运行用，不落盘
    seam_audit: dict = field(default_factory=dict)


def task_to_dict(task: MergeTask) -> dict:
    """把任务快照序列化为可落盘的字典（探测结果 infos 不落盘）。"""
    return {
        "paths": list(task.paths),
        "names": list(task.names),
        "output": task.output,
        "mode": task.mode,
        "crf": task.crf,
        "preset": task.preset,
        "use_nvenc": task.use_nvenc,
        "base_spec": dict(task.base_spec or {}),
        "reencoded": list(task.reencoded or []),
        "flags": [[bool(flag), str(reason)] for flag, reason in (task.flags or [])],
        "source_size": task.source_size,
        "expected_duration": task.expected_duration,
        "expected_frames": task.expected_frames,
        "ssd_enabled": task.ssd_enabled,
        "ssd_dir": task.ssd_dir,
        "ffmpeg": task.ffmpeg,
        "ffprobe": task.ffprobe,
        "source_gaps": [[str(name), int(frames), float(secs)]
                        for name, frames, secs in (task.source_gaps or [])],
        "label": task.label,
        "status": task.status,
        "progress": task.progress,
        "error": task.error,
        "created": task.created,
        "verified": task.verified,
        "verify_detail": task.verify_detail,
        "trims": [[float(pair[0] or 0.0), float(pair[1] or 0.0)]
                  for pair in (task.trims or [])],
        "trim_mode": task.trim_mode,
        "effective_duration": task.effective_duration,
        "effective_frames": task.effective_frames,
        "is_replace": task.is_replace,
        "kind": task.kind,
        "clip_plan": list(task.clip_plan or []),
        "add_back": task.add_back,
        "scale_mode": task.scale_mode,
        "unify_canvas": task.unify_canvas,
        "canvas_ratio": task.canvas_ratio,
        "protected_paths": list(task.protected_paths or []),
        "metadata": dict(task.metadata or {}),
        "seam_audit": _persist_seam_audit(task.seam_audit),
    }


def _persist_seam_audit(seam_audit: dict | None) -> dict:
    """落盘接缝抽检摘要：只留结论与证据绑定字段，明细留在证据 JSON 文件里。"""
    if not isinstance(seam_audit, dict):
        return {}
    keep = ("status", "message", "skipped_reason", "evidence_path",
            "saved_at", "task_id", "label", "output")
    return {key: seam_audit[key] for key in keep if key in seam_audit}


def task_matches_keyword(task: MergeTask, kw: str) -> bool:
    """关键字匹配任务名、输出文件名、素材文件名（忽略大小写）。"""
    kw = (kw or "").strip()
    if not kw:
        return True
    kw_l = kw.lower()
    hay = " ".join([
        task.label or "", task.output or "",
        " ".join(task.names or []),
    ]).lower()
    return kw_l in hay


def task_time_text(task: MergeTask) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(task.created or time.time()))
    except (OSError, ValueError):
        return ""


def in_time_range(ts: float, key: str) -> bool:
    """按时间范围过滤历史记录。"""
    if key == "今天":
        now = time.localtime()
        day = time.localtime(ts or 0)
        return now[:3] == day[:3]
    if key == "近7天":
        return time.time() - (ts or 0) <= 7 * 86400
    if key == "近30天":
        return time.time() - (ts or 0) <= 30 * 86400
    return True


def task_from_dict(record: dict) -> MergeTask | None:
    """从磁盘字典重建任务；损坏记录返回 None（跳过，不抛错）。"""
    try:
        paths = [str(path) for path in (record.get("paths") or []) if str(path).strip()]
        if not paths:
            return None
        names = [str(name) for name in (record.get("names") or [])]
        if len(names) != len(paths):
            names = [Path(path).name for path in paths]
        return MergeTask(
            paths=paths,
            names=names,
            output=str(record.get("output") or ""),
            mode=str(record.get("mode") or "lossless"),
            crf=int(record.get("crf") or 16),
            preset=str(record.get("preset") or "medium"),
            use_nvenc=bool(record.get("use_nvenc")),
            base_spec=dict(record.get("base_spec") or {}),
            reencoded=[int(i) for i in (record.get("reencoded") or [])],
            flags=[(bool(item[0]), str(item[1])) for item in (record.get("flags") or [])
                   if len(item) == 2],
            infos=[],  # 探测结果不落盘：开工前按当前硬盘状态重新读
            source_size=int(record.get("source_size") or 0),
            expected_duration=float(record.get("expected_duration") or 0.0),
            expected_frames=int(record.get("expected_frames") or 0),
            ssd_enabled=bool(record.get("ssd_enabled")),
            ssd_dir=str(record.get("ssd_dir") or ""),
            ffmpeg=str(record.get("ffmpeg") or ""),
            ffprobe=str(record.get("ffprobe") or ""),
            source_gaps=[(str(item[0]), int(item[1]), float(item[2]))
                         for item in (record.get("source_gaps") or []) if len(item) == 3],
            label=str(record.get("label") or Path(paths[0]).name),
            status=str(record.get("status") or "排队中"),
            progress=float(record.get("progress") or 0.0),
            error=str(record.get("error") or ""),
            created=float(record.get("created") or time.time()),
            verified=bool(record.get("verified")),
            verify_detail=str(record.get("verify_detail") or ""),
            trims=[(float(item[0] or 0.0), float(item[1] or 0.0))
                   for item in (record.get("trims") or []) if isinstance(item, (list, tuple))
                   and len(item) == 2],
            trim_mode=str(record.get("trim_mode") or "copy"),
            effective_duration=float(record.get("effective_duration") or 0.0),
            effective_frames=int(record.get("effective_frames") or 0),
            is_replace=bool(record.get("is_replace")),
            kind=str(record.get("kind") or "merge"),
            clip_plan=[dict(item) for item in (record.get("clip_plan") or [])
                       if isinstance(item, dict)],
            add_back=bool(record.get("add_back")),
            scale_mode=str(record.get("scale_mode") or "plain"),
            # 老队列文件没有这个键：按开启处理（那时统一画面的批次
            # 本身已经写进了 base_spec，这里只是补一个开关）
            unify_canvas=bool(record.get("unify_canvas", True)),
            canvas_ratio=str(record.get("canvas_ratio") or "auto"),
            protected_paths=[str(p) for p in (record.get("protected_paths") or [])],
            metadata=dict(record.get("metadata") or {}) if isinstance(record.get("metadata"), dict) else {},
            seam_audit=dict(record.get("seam_audit") or {})
            if isinstance(record.get("seam_audit"), dict) else {},
        )
    except (TypeError, ValueError, KeyError):
        return None
