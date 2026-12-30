# -*- coding: utf-8 -*-
"""真实删源审计对账：命令行跑一次真实 FFmpeg 合并 + 真实回收站删源，导出审计并与磁盘集合逐条对账。

既有 ``test_delete_policy`` / ``test_audit_export`` 用 fake unlink 通道与占位文件，本用例
补上真实样本：

- 临时目录用 lavfi 合成两段短视频（小体积），走 ``merge_core`` 流复制合并；
- 自检通过后复刻控制器删源链路（``decide_source_deletion`` → 回收站通道 → 落审计）；
- 经 ``merger.audit_cli`` 导出，把审计 ``files`` 与磁盘上实际消失 / 仍在的素材集合逐条比对，
  对称差必须为 0；另跑一个自检失败场景，证明源文件 SHA-256 前后不变、原样保留。

不启动 Tk、不读写真实队列 / 配置目录（``VIDEOMERGER_TASKS`` / ``VIDEOMERGER_AUDIT``
隔离到临时目录）。
"""
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from _fixture import FFMPEG, FFPROBE  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="vm_audit_real_"))
os.environ["VIDEOMERGER_TASKS"] = str(WORK / "tasks.json")
os.environ["VIDEOMERGER_AUDIT"] = str(WORK / "delete_audit.jsonl")

import merge_core as mc  # noqa: E402
from merge_core import probe  # noqa: E402
from merger.delete_policy import (  # noqa: E402
    DECISION_DELETE,
    DECISION_KEEP,
    REASON_DELETE,
    REASON_NOT_VERIFIED,
    decide_source_deletion,
)
from merger.audit import (  # noqa: E402
    CHANNEL_NONE,
    CHANNEL_RECYCLE_BIN,
    audit_path,
    record_delete_decision,
)
from merger import audit_cli  # noqa: E402

OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=mc.no_window_flags())
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


def make_clip(path: Path, seconds: float, color: str) -> None:
    run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", f"color=c={color}:s=640x360:r=25:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)])


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------- 场景一：真实合并 + 自检通过 + 自动删源（真实回收站） ----------

A = WORK / "src_a.mp4"
B = WORK / "src_b.mp4"
make_clip(A, 2.0, "red")
make_clip(B, 2.0, "blue")
paths = [str(A), str(B)]
infos = [probe(p, FFPROBE) for p in paths]
src_v = sum(i.video_duration for i in infos)
src_frames = sum(i.real_frames or i.frame_count or 0 for i in infos)

list_path = WORK / "concat.txt"
mc.write_concat_list(paths, str(list_path), [i.video_duration for i in infos], infos=infos)
OUT = WORK / "merged.mp4"
run(mc.build_copy_cmd(str(OUT), FFMPEG, str(list_path)))
out = probe(str(OUT), FFPROBE, count_packets=True)

dur_ok = abs(out.video_duration - src_v) < 0.15
frame_ok = (out.real_frames or out.frame_count) == src_frames
av_ok = abs(out.video_duration - (out.audio_duration or 0)) < 0.2
verified = dur_ok and frame_ok and av_ok

check("真实合并成片时长贴合源总和", dur_ok, f"{out.video_duration:.3f} vs {src_v:.3f}")
check("真实合并帧数守恒", frame_ok, f"{out.real_frames} vs {src_frames}")
check("真实合并音视频时长差很小", av_ok, f"{out.video_duration - (out.audio_duration or 0):.3f}")
check("自检通过（verified=True）", verified)
check("成片已落盘", OUT.is_file() and OUT.stat().st_size > 0)

# 删前候选存在集合（决定对账基线）
before = {p for p in paths if Path(p).is_file()}

# 复刻控制器 _auto_delete_sources 的判定 → 通道 → 落审计链路（去掉界面层依赖）
decision = decide_source_deletion(
    verified=verified,
    mode="lossless",
    is_replace=False,
    effective_duration=0.0,
    paths=paths,
    output=str(OUT),
    protected_paths=[],
    occupied_paths=set(),
    auto_delete_enabled=True,
)

if decision.can_delete:
    deleted, failed = mc.delete_files_to_recycle_bin(decision.files)
    record_delete_decision(
        task_id="真实合并-删源",
        decision=DECISION_DELETE,
        reason=decision.reason_code,
        files=deleted,
        channel=CHANNEL_RECYCLE_BIN,
        excluded=decision.excluded,
        failed=failed,
    )
else:
    record_delete_decision(
        task_id="真实合并-删源",
        decision=DECISION_KEEP,
        reason=decision.reason_code,
        files=decision.files,
        channel=CHANNEL_NONE,
        excluded=decision.excluded,
    )

# 删后复查磁盘集合
gone = {p for p in before if not Path(p).exists()}
still = {p for p in before if Path(p).exists()}

check("决策为可删", decision.decision == DECISION_DELETE and decision.reason_code == REASON_DELETE)
check("成片未被误删", OUT.is_file())

# 经 audit_cli 导出，逐条核对决策 / 文件列表 / 回收站通道 / 可还原标记
records = audit_cli.load_audit_records(audit_path())
rows = audit_cli.export_rows(records)
delete_rows = [r for r in rows if r["decision"] == DECISION_DELETE]
check("审计至少一条 delete 记录", len(delete_rows) >= 1, len(delete_rows))

drow = delete_rows[0]
audit_files = set(drow["files"])
diff = audit_files ^ gone

check("delete 记录通道=回收站", drow["channel"] == CHANNEL_RECYCLE_BIN)
check("delete 记录可还原标记为 True", drow["restorable"] is True)
check("delete 记录无删除失败", drow["failed"] == [])
check("审计 files 与磁盘实际消失集合一致（差集 0）", not diff, f"对称差={sorted(diff)}")
check("实际删除数量 == 审计清单数量", len(audit_files) == len(gone),
      f"{len(audit_files)} vs {len(gone)}")
check("未纳入删除的素材仍在", still == set(), still)

audit_out = WORK / "export.json"
audit_cli.export_to_file(records, "json", audit_out)
check("审计 JSON 已导出", audit_out.is_file() and audit_out.stat().st_size > 0)

# ---------- 场景二：自检失败 → 源文件原样保留，SHA-256 前后不变 ----------

C = WORK / "src_keep.mp4"
make_clip(C, 2.0, "green")
c_before = sha256(C)
d2 = decide_source_deletion(
    verified=False,
    mode="lossless",
    is_replace=False,
    effective_duration=0.0,
    paths=[str(C)],
    output=str(WORK / "out2.mp4"),
    protected_paths=[],
    occupied_paths=set(),
    auto_delete_enabled=True,
)
record_delete_decision(
    task_id="自检失败-保留",
    decision=d2.decision,
    reason=d2.reason_code,
    files=d2.files,
    channel=CHANNEL_NONE,
    excluded=d2.excluded,
)
c_after = sha256(C)

check("自检失败决策=保留",
      d2.decision == DECISION_KEEP and d2.reason_code == REASON_NOT_VERIFIED)
check("自检失败源文件 SHA-256 前后不变", c_before == c_after,
      f"{c_before[:16]}… == {c_after[:16]}…")
check("自检失败源文件仍在", C.is_file())

records2 = audit_cli.load_audit_records(audit_path())
rows2 = audit_cli.export_rows(records2)
krows = [r for r in rows2 if r["task_id"] == "自检失败-保留"]
check("保留记录已落审计", len(krows) == 1)
if krows:
    krow = krows[0]
    check("保留记录通道=none", krow["channel"] == CHANNEL_NONE)
    check("保留记录不可还原", krow["restorable"] is False)
    check("保留记录 files 为空", krow["files"] == [])

# ---------- 汇总对账口径 ----------

audit_total = len(rows2)
actual_deleted = len(gone)
delete_audit_files = set()
for r in rows2:
    if r["decision"] == DECISION_DELETE:
        delete_audit_files.update(r["files"])
total_diff = delete_audit_files ^ gone

print(f"\n审计条目 {audit_total} / 实际删除 {actual_deleted} / 差集 {len(total_diff)}")
check("审计条目 >= 1", audit_total >= 1)
check("导出与磁盘集合差集 = 0", len(total_diff) == 0)

print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for name in FAILS:
        print("  FAILED:", name)
    sys.exit(1)
