"""自动删源决策：把「自检通过后是否删除这次合并用过的素材」的判定抽成纯函数。

- 本模块不依赖 Tkinter / FFmpeg / 界面状态：只吃任务快照字段与占用该素材的
  其他任务路径，返回结构化决策；GUI 侧负责取开关、落审计、把可删路径交给
  回收站删除通道。
- 分支口径与重构前 GUI 内联判定逐条一致，不新增任何自动删除条件。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# ---- 决策结果 ----
DECISION_DELETE = "delete"
DECISION_KEEP = "keep"

# ---- 顶层保留原因码 ----
REASON_NOT_VERIFIED = "not_verified"        # 输出自检未通过：素材原样保留
REASON_PLAYLIST = "playlist_mode"           # 播放列表任务不产生成片，不删源
REASON_DISABLED = "auto_delete_disabled"    # 设置里关闭了自动删源
REASON_PARTIAL = "partial_source"          # 裁剪 / 片段替换：素材还有没用到的内容
REASON_EMPTY = "empty_candidates"          # 过滤后没有可删候选
REASON_DELETE = "delete"                   # 允许删除（files 即可删候选）

# ---- 单文件排除原因码（审计 excluded 分组） ----
EXCLUDED_MISSING = "missing"                    # 文件已不存在，不算失败也不删
EXCLUDED_OUTPUT_MATCH = "output_equals_source"  # 输出与素材同名同路径，绝不删
EXCLUDED_PROTECTED = "protected"                # 片头 / 片尾模板复用，受保护
EXCLUDED_BUSY = "in_use"                       # 被其他排队 / 执行中任务占用

# 被其他活动任务占用的状态（与重构前 GUI 判定保持一致）
ACTIVE_STATUSES: tuple[str, ...] = (
    "排队中", "执行中", "暂停中", "已暂停", "取消中",
)


def _resolve(path: str) -> Path:
    """路径归一化；解析失败时退回未解析的 Path，保持与旧行为一致。"""
    try:
        return Path(path).resolve()
    except OSError:
        return Path(path)


@dataclass(frozen=True)
class DeleteDecision:
    """一次自动删源判定的结构化结果。

    decision: ``delete`` 允许删除 files；``keep`` 保留素材，reason_code 说明原因。
    files: decision=delete 时可交给回收站通道的候选路径。
    excluded: 被逐条排除的素材，按原因码分组，仅供审计与排查，不参与删除。
    """

    decision: str
    reason_code: str
    files: list[str] = field(default_factory=list)
    excluded: dict[str, list[str]] = field(default_factory=dict)

    @property
    def can_delete(self) -> bool:
        return self.decision == DECISION_DELETE


def decide_source_deletion(
    *,
    verified: bool,
    mode: str,
    is_replace: bool,
    effective_duration: float,
    paths: list[str],
    output: str,
    protected_paths: list[str] | None = None,
    occupied_paths: set[str] | None = None,
    auto_delete_enabled: bool = True,
) -> DeleteDecision:
    """判定本次任务结束后能否自动删除用过的素材。

    参数与旧 GUI 内联判定一一对应：
    - verified: 输出自检是否通过；未通过一律保留。
    - mode: 任务模式；``playlist`` 播放列表不产生成片，不删源。
    - is_replace: 是否片段替换任务。
    - effective_duration: 裁剪后预期时长；非零表示只用了素材的一部分。
    - paths / output: 本次素材清单与成片路径。
    - protected_paths: 不参与自动删除的片头 / 片尾模板路径。
    - occupied_paths: 被其他活动任务占用的素材原始路径集合。
    - auto_delete_enabled: 设置里是否开启自动删源。
    """
    # 1. 自检未通过：自检异常 / 失败 / 取消一律保留素材原样。
    if not verified:
        return DeleteDecision(DECISION_KEEP, REASON_NOT_VERIFIED)
    # 2. 播放列表任务只生成引用清单，没有成片，素材不参与删除。
    if mode == "playlist":
        return DeleteDecision(DECISION_KEEP, REASON_PLAYLIST)
    # 3. 设置里关闭了自动删源。
    if not auto_delete_enabled:
        return DeleteDecision(DECISION_KEEP, REASON_DISABLED)
    # 4. 时间裁剪 / 片段替换：删掉原片会丢掉没参与合并的画面，一律保留。
    if effective_duration or is_replace:
        return DeleteDecision(DECISION_KEEP, REASON_PARTIAL)

    output_resolved = _resolve(output)
    protected_resolved = {_resolve(p) for p in (protected_paths or [])}
    occupied = occupied_paths or set()

    files: list[str] = []
    excluded: dict[str, list[str]] = {
        EXCLUDED_MISSING: [],
        EXCLUDED_OUTPUT_MATCH: [],
        EXCLUDED_PROTECTED: [],
        EXCLUDED_BUSY: [],
    }
    for raw in paths:
        if not Path(raw).is_file():
            excluded[EXCLUDED_MISSING].append(raw)
            continue
        resolved = _resolve(raw)
        if resolved == output_resolved:
            excluded[EXCLUDED_OUTPUT_MATCH].append(raw)
            continue  # 输出文件和素材同名同路径时绝不删
        if resolved in protected_resolved:
            excluded[EXCLUDED_PROTECTED].append(raw)
            continue  # 片头 / 片尾模板复用，不参与自动删除
        if raw in occupied:
            excluded[EXCLUDED_BUSY].append(raw)
            continue  # 还有别的任务要用同一批素材，不能删
        files.append(raw)

    if not files:
        return DeleteDecision(DECISION_KEEP, REASON_EMPTY, excluded=excluded)
    return DeleteDecision(
        DECISION_DELETE, REASON_DELETE, files=files, excluded=excluded)
