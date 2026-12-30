# -*- coding: utf-8 -*-
"""审计导出一致性：真实决策 + fake 删除通道后，导出集合必须与实际被删集合逐条一致。

不启动 Tk、不触达 FFmpeg；复用 test_queue_features 那套 fake unlink 删除通道，
决策走 merger.delete_policy 纯函数，落审计后经 merger.audit_cli 导出 JSON / CSV，
逐条比对 files 集合、decision、reason；keep 分支 files 必须为空。
"""
import csv
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from merger.delete_policy import (  # noqa: E402
    DECISION_DELETE,
    DECISION_KEEP,
    EXCLUDED_OUTPUT_MATCH,
    REASON_DELETE,
    REASON_EMPTY,
    REASON_NOT_VERIFIED,
    REASON_PLAYLIST,
    decide_source_deletion,
)
from merger.audit import (  # noqa: E402
    CHANNEL_NONE,
    CHANNEL_RECYCLE_BIN,
    audit_path,
    record_delete_decision,
)
from merger import audit_cli  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="vm_audit_export_"))
AUDIT = WORK / "audit.jsonl"
os.environ["VIDEOMERGER_AUDIT"] = str(AUDIT)

OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def touch(name: str) -> str:
    path = WORK / name
    path.write_bytes(name.encode("utf-8"))
    return str(path)


def fake_delete(paths: list[str]) -> tuple[list[str], list[str]]:
    """与 test_queue_features 一致的 fake 删除通道：直接 unlink，不碰回收站。"""
    deleted, failed = [], []
    for path in paths:
        try:
            Path(path).unlink()
            deleted.append(path)
        except OSError:
            failed.append(path)
    return deleted, failed


def decide(**overrides):
    kwargs = dict(
        verified=True, mode="lossless", is_replace=False, effective_duration=0.0,
        paths=[], output=str(WORK / "out.mp4"), protected_paths=[],
        occupied_paths=None, auto_delete_enabled=True,
    )
    kwargs.update(overrides)
    return decide_source_deletion(**kwargs)


# task_id -> 实际被删文件集合（fake unlink 成功的集合）
actual_deleted: dict[str, set[str]] = {}
expected: dict[str, dict] = {}

# 1. 单文件 delete（文件名带逗号 + 中文，校验 CSV 转义后不丢字符）
f1 = touch("单文件, 甲.mp4")
d = decide(paths=[f1])
deleted, failed = fake_delete(d.files)
record_delete_decision(task_id="单文件", decision=d.decision, reason=d.reason_code,
                       files=deleted, channel=CHANNEL_RECYCLE_BIN, excluded=d.excluded)
actual_deleted["单文件"] = set(deleted)
expected["单文件"] = {"decision": DECISION_DELETE, "reason": REASON_DELETE, "files": {f1}}

# 2. 批量 delete
f2, f3 = touch("批量 乙.mp4"), touch("批量 丙.mp4")
d = decide(paths=[f2, f3])
deleted, _ = fake_delete(d.files)
record_delete_decision(task_id="批量", decision=d.decision, reason=d.reason_code,
                       files=deleted, channel=CHANNEL_RECYCLE_BIN, excluded=d.excluded)
actual_deleted["批量"] = set(deleted)
expected["批量"] = {"decision": DECISION_DELETE, "reason": REASON_DELETE, "files": {f2, f3}}

# 3. not_verified keep：素材原样保留
f4 = touch("自检失败 丁.mp4")
d = decide(verified=False, paths=[f4])
record_delete_decision(task_id="自检未过", decision=d.decision, reason=d.reason_code,
                       files=d.files, channel=CHANNEL_NONE, excluded=d.excluded)
actual_deleted["自检未过"] = set()
expected["自检未过"] = {"decision": DECISION_KEEP, "reason": REASON_NOT_VERIFIED, "files": set()}

# 4. playlist_mode keep
f5 = touch("播放列表 戊.mp4")
d = decide(mode="playlist", paths=[f5])
record_delete_decision(task_id="播放列表", decision=d.decision, reason=d.reason_code,
                       files=d.files, channel=CHANNEL_NONE, excluded=d.excluded)
actual_deleted["播放列表"] = set()
expected["播放列表"] = {"decision": DECISION_KEEP, "reason": REASON_PLAYLIST, "files": set()}

# 5. output_equals_source 排除：素材与成片同路径，归到 output_equals_source，文件仍在
f6 = touch("同名同路径 己.mp4")
d = decide(paths=[f6], output=f6)
record_delete_decision(task_id="同名同路径", decision=d.decision, reason=d.reason_code,
                       files=d.files, channel=CHANNEL_NONE, excluded=d.excluded)
actual_deleted["同名同路径"] = set()
expected["同名同路径"] = {"decision": DECISION_KEEP, "reason": REASON_EMPTY, "files": set()}
check("同名同路径素材仍在", Path(f6).exists())
check("同名同路径归到排除分组", d.excluded[EXCLUDED_OUTPUT_MATCH] == [f6])

# ---------- 导出 JSON，逐条比对 ----------

records = audit_cli.load_audit_records(audit_path())
check("审计记录条数", len(records) == 5, len(records))

json_text = audit_cli.render(records, "json")
rows = json.loads(json_text)
by_id = {row["task_id"]: row for row in rows}

for task_id, want in expected.items():
    row = by_id.get(task_id)
    check(f"{task_id}: 记录存在", row is not None)
    if row is None:
        continue
    got_files = set(row["files"])
    check(f"{task_id}: files 集合 == 实际被删集合", got_files == want["files"],
          f"{got_files} vs {want['files']}")
    check(f"{task_id}: decision 一致", row["decision"] == want["decision"], row["decision"])
    check(f"{task_id}: reason 一致", row["reason"] == want["reason"], row["reason"])
    if row["decision"] == DECISION_KEEP:
        check(f"{task_id}: keep 分支 files 为空", row["files"] == [])
    check(f"{task_id}: 条数与实际删除一致", len(got_files) == len(actual_deleted[task_id]))

# 单文件 / 批量走回收站，可还原标记为 True
check("单文件可还原", by_id["单文件"]["restorable"] is True)
check("批量可还原", by_id["批量"]["restorable"] is True)
check("保留决策不可还原", by_id["自检未过"]["restorable"] is False)

# ---------- 决策类型过滤 ----------

deleted_rows = audit_cli.filter_records(records, decision=DECISION_DELETE)
kept_rows = audit_cli.filter_records(records, decision=DECISION_KEEP)
check("过滤 delete 得 2 条", len(deleted_rows) == 2, len(deleted_rows))
check("过滤 keep 得 3 条", len(kept_rows) == 3, len(kept_rows))

# ---------- CSV 往返：逗号 / 引号 / 中文不丢 ----------

csv_text = audit_cli.render(records, "csv")
reader = csv.DictReader(io.StringIO(csv_text))
csv_rows = {row["task_id"]: row for row in reader}
single = csv_rows["单文件"]
csv_files = set(filter(None, (x.strip() for x in single["files"].split("; "))))
check("CSV 文件名逗号+中文保留", csv_files == {f1}, csv_files)
check("CSV 列齐全", set(reader.fieldnames) == set(audit_cli.CSV_COLUMNS))

# CSV 里 keep 分支 files 列为空
for task_id in ("自检未过", "播放列表", "同名同路径"):
    check(f"CSV {task_id}: files 为空", csv_rows[task_id]["files"] == "")

# ---------- 时间范围过滤 ----------

all_rows = audit_cli.filter_records(records, start=0.0)
check("远古起点不过滤掉记录", len(all_rows) == 5)
future = audit_cli.filter_records(records, start=9_999_999_999)
check("未来起点清空记录", len(future) == 0)

# ---------- 导出到文件 ----------

json_out = WORK / "export.json"
csv_out = WORK / "export.csv"
audit_cli.export_to_file(records, "json", json_out)
audit_cli.export_to_file(records, "csv", csv_out)
check("JSON 导出文件已写", json_out.exists() and len(json_out.read_text(encoding="utf-8")) > 0)
check("CSV 导出文件已写", csv_out.exists() and len(csv_out.read_text(encoding="utf-8-sig")) > 0)

print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for name in FAILS:
        print("  FAILED:", name)
    sys.exit(1)
