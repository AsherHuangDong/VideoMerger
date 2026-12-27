"""合并任务的数据模型。"""

import threading
import time
from dataclasses import dataclass, field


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
