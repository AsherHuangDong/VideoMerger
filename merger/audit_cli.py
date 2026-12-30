"""删除决策审计的命令行导出出口（不依赖 Tkinter / video_merger）。

独立于 GUI 层：只读写 `merger.audit` 落盘的 JSONL，可在命令行 / 脚本里直接调用。
支持 JSON / CSV 导出、时间范围与决策类型过滤；默认读可写数据目录里的审计文件，
环境变量 ``VIDEOMERGER_AUDIT`` 仍可覆盖（也可用 ``--audit`` 指定）。

可还原标记说明：回收站里的原始回收路径在系统层面不可直接读取，因此
``restorable=true`` 仅表示该文件经回收站通道删除、可从回收站手动还原；
``files`` 里保留删除前的原始绝对路径。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

from merger.audit import CHANNEL_NONE, CHANNEL_RECYCLE_BIN, audit_path
from merger.delete_policy import DECISION_DELETE, DECISION_KEEP

#: CSV 列顺序；files/excluded/failed 为聚合字段，其余一一对应审计记录。
CSV_COLUMNS = (
    "timestamp", "task_id", "decision", "reason", "channel",
    "restorable", "files", "excluded", "failed",
)
_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


def load_audit_records(path: Path) -> list[dict]:
    """读取 JSONL 审计；空文件返回空表，损坏行跳过而不中断导出。"""
    records: list[dict] = []
    if not path.is_file():
        return records
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _parse_bound(text: str | None) -> float | None:
    """解析时间边界：epoch 秒，或 YYYY-MM-DD / YYYY-MM-DD HH:MM:SS。"""
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    for fmt in _TIME_FORMATS:
        try:
            return time.mktime(time.strptime(text, fmt))
        except ValueError:
            continue
    raise SystemExit(f"时间格式无法解析: {text!r}（用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS）")


def _record_ts(record: dict) -> float | None:
    ts = record.get("ts")
    if isinstance(ts, (int, float)):
        return float(ts)
    stamp = record.get("timestamp")
    if isinstance(stamp, str):
        for fmt in _TIME_FORMATS:
            try:
                return time.mktime(time.strptime(stamp, fmt))
            except ValueError:
                continue
    return None


def filter_records(
    records: list[dict],
    *,
    decision: str | None = None,
    start: float | None = None,
    end: float | None = None,
) -> list[dict]:
    """按决策类型与时间区间过滤；时间闭区间，缺省边界不约束。"""
    result: list[dict] = []
    for record in records:
        if decision and record.get("decision") != decision:
            continue
        ts = _record_ts(record)
        if start is not None and (ts is None or ts < start):
            continue
        if end is not None and (ts is None or ts > end):
            continue
        result.append(record)
    return result


def restorable(record: dict) -> bool:
    """回收站通道删除的素材可还原；保留决策不落删除通道。"""
    return record.get("channel") == CHANNEL_RECYCLE_BIN


def export_rows(records: list[dict]) -> list[dict]:
    """导出视图行：补 restorable 标记，files 保留删除前原始绝对路径。"""
    rows: list[dict] = []
    for record in records:
        rows.append({
            "timestamp": record.get("timestamp", ""),
            "task_id": record.get("task_id", ""),
            "decision": record.get("decision", ""),
            "reason": record.get("reason", ""),
            "channel": record.get("channel", CHANNEL_NONE),
            "restorable": restorable(record),
            "files": list(record.get("files") or []),
            "excluded": record.get("excluded") or {},
            "failed": list(record.get("failed") or []),
        })
    return rows


def render(records: list[dict], fmt: str) -> str:
    """把记录渲染为 JSON 文本或 CSV 文本。"""
    rows = export_rows(records)
    if fmt == "json":
        return json.dumps(rows, ensure_ascii=False, indent=2)
    # CSV：文件名里的逗号 / 引号交给 csv 模块转义；中文用 utf-8-sig 便于 Excel 打开。
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            **row,
            "files": "; ".join(row["files"]),
            "excluded": json.dumps(row["excluded"], ensure_ascii=False),
            "failed": "; ".join(row["failed"]),
        })
    return buffer.getvalue()


def export_to_file(records: list[dict], fmt: str, out_path: Path | None) -> str:
    """导出到文件；``out_path`` 为空时返回文本（供 stdout / 测试复用）。"""
    text = render(records, fmt)
    if out_path is None:
        return text
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
    out_path.write_text(text, encoding=encoding)
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audit_cli",
        description="导出 VideoMerger 删除决策审计（JSON / CSV）。",
    )
    parser.add_argument("--format", choices=("json", "csv"), default="json",
                        help="输出格式，默认 json")
    parser.add_argument("--out", help="输出文件路径；缺省输出到标准输出")
    parser.add_argument("--decision", choices=(DECISION_DELETE, DECISION_KEEP),
                        help="只导出指定决策：delete 或 keep")
    parser.add_argument("--from", dest="start", help="起始时间 YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--to", dest="end", help="结束时间 YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--audit", help="审计 JSONL 路径；缺省走可写数据目录 / VIDEOMERGER_AUDIT")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.audit) if args.audit else audit_path()
    records = load_audit_records(path)
    records = filter_records(
        records,
        decision=args.decision,
        start=_parse_bound(args.start),
        end=_parse_bound(args.end),
    )
    text = export_to_file(records, args.format, Path(args.out) if args.out else None)
    if args.out is None:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
