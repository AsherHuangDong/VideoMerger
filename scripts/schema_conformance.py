# -*- coding: utf-8 -*-
"""Schema 自查：按 docs/evidence-schema.md 声明的枚举与必填字段，校验本地产物。

只读、不改动任何文件；直接用 Python 3.12 运行：

    py -3.12 scripts/schema_conformance.py

退出码：0 = 全部合规；1 = 存在不合规记录。逐项输出 PASS / FAIL 与总条数。
校验对象：
- 删除决策审计 JSONL（默认可写数据目录，VIDEOMERGER_AUDIT 可覆盖）；
- 历史任务记录 tasks.json。
本脚本不依赖 Tkinter / video_merger。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from merger.audit import audit_path  # noqa: E402
from merger.config import MODE_CHOICES  # noqa: E402
from merger.constants import TASKS_PATH  # noqa: E402
from merger.delete_policy import (  # noqa: E402
    DECISION_DELETE,
    DECISION_KEEP,
    EXCLUDED_BUSY,
    EXCLUDED_MISSING,
    EXCLUDED_OUTPUT_MATCH,
    EXCLUDED_PROTECTED,
    REASON_DELETE,
    REASON_DISABLED,
    REASON_EMPTY,
    REASON_NOT_VERIFIED,
    REASON_PARTIAL,
    REASON_PLAYLIST,
)

DECISIONS = {DECISION_DELETE, DECISION_KEEP}
REASONS = {
    REASON_DELETE, REASON_NOT_VERIFIED, REASON_PLAYLIST,
    REASON_DISABLED, REASON_PARTIAL, REASON_EMPTY,
}
EXCLUDED_KEYS = {
    EXCLUDED_MISSING, EXCLUDED_OUTPUT_MATCH, EXCLUDED_PROTECTED, EXCLUDED_BUSY,
}
CHANNELS = {"recycle_bin", "none"}
#: docs/evidence-schema §1 登记的中文任务状态封闭枚举。
STATUS_CODES = {
    "排队中", "执行中", "暂停中", "已暂停", "取消中", "已取消",
    "完成", "完成·自检异常", "失败", "已中断",
}
AUDIT_REQUIRED = ("timestamp", "task_id", "decision", "reason", "files", "channel")
TASK_REQUIRED = ("paths", "output", "mode", "status", "verified", "label")

results: list[tuple[bool, str]] = []


def record(ok: bool, message: str) -> None:
    results.append((ok, message))


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def check_audit_record(index: int, record_data: dict) -> None:
    tag = f"audit #{index} task={record_data.get('task_id', '?')}"
    for field in AUDIT_REQUIRED:
        if field not in record_data:
            record(False, f"{tag}: 缺少必填字段 {field}")
            return
    missing = [f for f in AUDIT_REQUIRED if not isinstance(record_data.get(f), str) and f != "files"]
    if missing:
        record(False, f"{tag}: 字段类型非字符串 {missing}")
        return
    decision = record_data["decision"]
    reason = record_data["reason"]
    channel = record_data["channel"]
    if decision not in DECISIONS:
        record(False, f"{tag}: 非法 decision {decision!r}")
        return
    if reason not in REASONS:
        record(False, f"{tag}: 非法 reason {reason!r}")
        return
    if channel not in CHANNELS:
        record(False, f"{tag}: 非法 channel {channel!r}")
        return
    if not _is_str_list(record_data["files"]):
        record(False, f"{tag}: files 必须为字符串列表")
        return
    # 决策与通道一致性：delete 走回收站，keep 不落删除通道。
    if decision == DECISION_DELETE and channel != "recycle_bin":
        record(False, f"{tag}: delete 决策通道应为 recycle_bin，实际 {channel}")
        return
    if decision == DECISION_KEEP and channel != "none":
        record(False, f"{tag}: keep 决策通道应为 none，实际 {channel}")
        return
    excluded = record_data.get("excluded")
    if excluded is not None:
        if not isinstance(excluded, dict):
            record(False, f"{tag}: excluded 必须为对象")
            return
        for key, value in excluded.items():
            if key not in EXCLUDED_KEYS:
                record(False, f"{tag}: excluded 非法分组 {key}")
                return
            if not _is_str_list(value):
                record(False, f"{tag}: excluded.{key} 必须为字符串列表")
                return
    failed = record_data.get("failed")
    if failed is not None and not _is_str_list(failed):
        record(False, f"{tag}: failed 必须为字符串列表")
        return
    record(True, f"{tag}: {decision}/{reason} files={len(record_data['files'])}")


def check_task(index: int, task: dict) -> None:
    tag = f"task #{index} label={task.get('label', '?')}"
    missing = [f for f in TASK_REQUIRED if f not in task]
    if missing:
        record(False, f"{tag}: 缺少元信息字段 {missing}")
        return
    if not _is_str_list(task["paths"]):
        record(False, f"{tag}: paths 必须为字符串列表")
        return
    if not isinstance(task["output"], str):
        record(False, f"{tag}: output 必须为字符串")
        return
    if task["mode"] not in MODE_CHOICES:
        record(False, f"{tag}: 非法 mode {task['mode']!r}")
        return
    if task["status"] not in STATUS_CODES:
        record(False, f"{tag}: 非法 status {task['status']!r}")
        return
    if not isinstance(task["verified"], bool):
        record(False, f"{tag}: verified 必须为布尔值")
        return
    record(True, f"{tag}: {task['status']} verified={task['verified']}")


def main() -> int:
    # ---- 删除决策审计 ----
    audit_file = audit_path()
    audit_records: list[dict] = []
    if audit_file.is_file():
        for line in audit_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                audit_records.append(json.loads(line))
            except ValueError:
                record(False, f"audit 损坏 JSON 行: {line[:60]}")
    print(f"审计文件: {audit_file}（{len(audit_records)} 条）")
    for index, record_data in enumerate(audit_records, start=1):
        check_audit_record(index, record_data)

    # ---- 历史任务记录 ----
    task_records: list[dict] = []
    if TASKS_PATH.is_file():
        try:
            payload = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
            task_records = list(payload.get("tasks") or [])
        except ValueError:
            record(False, f"tasks.json 解析失败: {TASKS_PATH}")
    print(f"历史任务: {TASKS_PATH}（{len(task_records)} 条）")
    for index, task in enumerate(task_records, start=1):
        check_task(index, task)

    passed = sum(1 for ok, _ in results if ok)
    failed = sum(1 for ok, _ in results if not ok)
    for ok, message in results:
        print(f"{'PASS' if ok else 'FAIL'} {message}")
    print(f"\n总计 pass={passed} fail={failed}（审计 {len(audit_records)} 条，任务 {len(task_records)} 条）")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
