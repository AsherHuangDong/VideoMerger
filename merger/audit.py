"""删除决策审计：把每次自动删源判定落 JSONL，事后可核对「为什么没删 / 删了哪些」。

落盘目录是可写数据目录（源码运行=工程根，单文件包=exe 同级）；测试可用环境
变量 ``VIDEOMERGER_AUDIT`` 指到临时文件做隔离。写入失败只静默跳过，绝不影响
合并主流程。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from merger.constants import BASE_DIR

AUDIT_FILE = "delete_audit.jsonl"

#: 删除通道：素材走回收站（可还原）；保留决策不落删除通道。
CHANNEL_RECYCLE_BIN = "recycle_bin"
CHANNEL_NONE = "none"


def audit_path() -> Path:
    """审计 JSONL 路径；环境变量优先，便于测试隔离与便携部署。"""
    override = os.environ.get("VIDEOMERGER_AUDIT")
    return Path(override) if override else BASE_DIR / AUDIT_FILE


def record_delete_decision(
    *,
    task_id: str,
    decision: str,
    reason: str,
    files: list[str],
    channel: str = CHANNEL_NONE,
    excluded: dict[str, list[str]] | None = None,
    failed: list[str] | None = None,
) -> None:
    """追加一条删除决策审计记录。

    字段：timestamp（本地时间）、ts（epoch 秒）、task_id、decision、reason、
    files、channel；excluded 为按原因分组的被排除素材，failed 为回收站删除
    失败的素材（仅删除决策携带）。
    """
    record: dict[str, object] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "ts": time.time(),
        "task_id": task_id,
        "decision": decision,
        "reason": reason,
        "files": list(files),
        "channel": channel,
    }
    if excluded:
        record["excluded"] = {
            key: list(value) for key, value in excluded.items() if value
        }
    if failed:
        record["failed"] = list(failed)
    try:
        path = audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="replace") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
