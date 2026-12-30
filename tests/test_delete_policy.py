# -*- coding: utf-8 -*-
"""门禁矩阵：自动删源纯函数 decide_source_deletion 全分支 + 删除决策审计 JSONL。

不启动 Tk、不触达 FFmpeg；每个分支至少一条「可删」和一条「不可删」用例。
纯函数级判定，审计记录写到临时 JSONL（环境变量隔离），不碰真实数据目录。
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from merger.delete_policy import (  # noqa: E402
    ACTIVE_STATUSES,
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
    decide_source_deletion,
)
from merger.audit import (  # noqa: E402
    CHANNEL_NONE,
    CHANNEL_RECYCLE_BIN,
    audit_path,
    record_delete_decision,
)

WORK = Path(tempfile.mkdtemp(prefix="vm_delete_policy_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def touch(name: str) -> str:
    path = WORK / name
    path.write_bytes(name.encode("utf-8"))
    return str(path)


def decide(**overrides):
    kwargs = dict(
        verified=True,
        mode="lossless",
        is_replace=False,
        effective_duration=0.0,
        paths=[],
        output=str(WORK / "out.mp4"),
        protected_paths=[],
        occupied_paths=None,
        auto_delete_enabled=True,
    )
    kwargs.update(overrides)
    return decide_source_deletion(**kwargs)


# ---------- 分支矩阵：顶层判定 ----------

# 1. 自检未通过：不可删（对应删除对照：正常合并可删）
src_a, src_b = touch("a.mp4"), touch("b.mp4")
d = decide(verified=False, paths=[src_a, src_b])
check("自检未通过 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_NOT_VERIFIED)
check("自检未通过 -> 无可删文件", d.files == [])

# 2. 正常合并（自检通过、开关开、整段合并）：可删
d = decide(verified=True, paths=[src_a, src_b])
check("正常合并 -> 可删", d.decision == DECISION_DELETE and d.reason_code == REASON_DELETE)
check("正常合并 -> 候选即全部素材", d.files == [src_a, src_b])

# 3. 播放列表任务：不可删（对照：lossless 模式可删）
d = decide(mode="playlist", paths=[src_a])
check("播放列表 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_PLAYLIST)
d = decide(mode="lossless", paths=[src_a])
check("lossless 模式 -> 可删", d.decision == DECISION_DELETE and d.files == [src_a])

# 4. 自动删源开关关闭：不可删（对照：开关开启可删）
d = decide(auto_delete_enabled=False, paths=[src_a])
check("开关关闭 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_DISABLED)
d = decide(auto_delete_enabled=True, paths=[src_a])
check("开关开启 -> 可删", d.decision == DECISION_DELETE and d.files == [src_a])

# 5. 片段替换：不可删（对照：普通合并可删）
d = decide(is_replace=True, paths=[src_a])
check("片段替换 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_PARTIAL)
d = decide(is_replace=False, paths=[src_a])
check("非替换 -> 可删", d.decision == DECISION_DELETE and d.files == [src_a])

# 6. 时间裁剪（effective_duration 非零）：不可删（对照：未裁剪可删）
d = decide(effective_duration=12.5, paths=[src_a])
check("时间裁剪 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_PARTIAL)
d = decide(effective_duration=0.0, paths=[src_a])
check("未裁剪 -> 可删", d.decision == DECISION_DELETE and d.files == [src_a])

# 7. 输出路径与素材同路径：绝不删（对照：成片与素材不同路径可删）
d = decide(paths=[src_a], output=src_a)
check("输出=素材 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_EMPTY)
check("输出=素材 -> 归到 output_equals_source", d.excluded[EXCLUDED_OUTPUT_MATCH] == [src_a])
d = decide(paths=[src_a], output=str(WORK / "out.mp4"))
check("成片独立 -> 可删", d.decision == DECISION_DELETE and d.files == [src_a])

# 8. 受保护的片头片尾：排除，其余素材可删（对照：无保护素材全删）
intro, outro, main = touch("intro.mp4"), touch("outro.mp4"), touch("main.mp4")
d = decide(paths=[intro, main, outro], protected_paths=[intro, outro])
check("受保护模板 -> 主片可删", d.decision == DECISION_DELETE and d.files == [main])
check("受保护模板 -> 分组正确", d.excluded[EXCLUDED_PROTECTED] == [intro, outro])
d = decide(paths=[main])
check("无保护 -> 全删", d.decision == DECISION_DELETE and d.files == [main])

# 9. 被其他活动任务占用：排除，未占用素材可删（对照：无占用全删）
busy = touch("busy.mp4")
free = touch("free.mp4")
d = decide(paths=[busy, free], occupied_paths={busy})
check("占用素材 -> 未占用可删", d.decision == DECISION_DELETE and d.files == [free])
check("占用素材 -> 归到 in_use", d.excluded[EXCLUDED_BUSY] == [busy])
d = decide(paths=[free])
check("无占用 -> 全删", d.decision == DECISION_DELETE and d.files == [free])

# 10. 素材已不存在：归 missing，其余可删
ghost = str(WORK / "ghost.mp4")
exist = touch("exist.mp4")
d = decide(paths=[ghost, exist])
check("缺失素材 -> 现存可删", d.decision == DECISION_DELETE and d.files == [exist])
check("缺失素材 -> 归到 missing", d.excluded[EXCLUDED_MISSING] == [ghost])

# 11. 混合场景：缺失 + 受保护 + 占用 + 可删，只保留可删候选
mixed = [ghost, intro, busy, exist]
d = decide(paths=mixed, protected_paths=[intro], occupied_paths={busy})
check("混合 -> 仅现存未保护未占用可删", d.files == [exist])
check("混合 -> 三类排除各自归组", d.excluded[EXCLUDED_MISSING] == [ghost]
      and d.excluded[EXCLUDED_PROTECTED] == [intro]
      and d.excluded[EXCLUDED_BUSY] == [busy])

# 12. 全部被排除：empty_candidates
d = decide(paths=[ghost], output=src_a)
check("无可删候选 -> 保留", d.decision == DECISION_KEEP and d.reason_code == REASON_EMPTY)

# 13. 活动状态集合与旧判定一致
check("活动状态集合", ACTIVE_STATUSES,
      ("排队中", "执行中", "暂停中", "已暂停", "取消中"))

# ---------- 自检失败场景：源文件 SHA-256 前后不变 ----------

def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

source = WORK / "hash_src.mp4"
source.write_bytes(b"verify-failed-keep-me-bytes" * 64)
before = sha256(source)
d = decide(verified=False, paths=[str(source)])
after = sha256(source)
check("自检失败决策为保留", d.decision == DECISION_KEEP)
check("自检失败源文件哈希不变", before == after, f"{before} == {after}")
check("自检失败文件仍在", source.exists())

# ---------- 删除决策审计 JSONL ----------

audit_file = WORK / "audit.jsonl"
os.environ["VIDEOMERGER_AUDIT"] = str(audit_file)

record_delete_decision(
    task_id="任务-1",
    decision=DECISION_DELETE,
    reason=REASON_DELETE,
    files=[exist],
    channel=CHANNEL_RECYCLE_BIN,
    excluded=d.excluded,
)
record_delete_decision(
    task_id="任务-2",
    decision=DECISION_KEEP,
    reason=REASON_NOT_VERIFIED,
    files=[],
    channel=CHANNEL_NONE,
)

check("审计文件已生成", audit_file.exists())
records = [
    json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()
    if line.strip()
]
check("审计两条记录", len(records) == 2)
required = {"timestamp", "task_id", "decision", "reason", "files", "channel"}
for rec in records:
    missing = required - set(rec)
    check(f"审计字段齐全: {rec.get('task_id')}", not missing, missing)

deleted_rec, kept_rec = records
check("删除记录通道=回收站", deleted_rec["channel"] == CHANNEL_RECYCLE_BIN)
check("删除记录文件清单", deleted_rec["files"] == [exist])
check("保留记录通道=none", kept_rec["channel"] == CHANNEL_NONE)
check("保留记录原因", kept_rec["reason"] == REASON_NOT_VERIFIED)
check("审计时间戳非空", bool(deleted_rec["timestamp"]) and bool(kept_rec["timestamp"]))

print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for name in FAILS:
        print("  FAILED:", name)
    sys.exit(1)
