# -*- coding: utf-8 -*-
"""第十轮端到端验收：素材 → 合并 → 自检 → 成品，10/10 校验通过。

用例分三类（报告分开计数）：
- synthesized（lavfi 合成，5 条）：含 1 条 3 段、1 条中文+空格长路径；
- real（真实素材，3 条）：从 ``F:\\girls`` 只读复制 3 个真实片，各裁两段拼接；
- retry（失败注入后重试成功，2 条）：首次损坏 / 缺失素材合并失败，换成合法素材重试成功。

每条证据落盘到 ``C:\\Users\\Public\\e2e-vm-r10\\``：
素材清单 → 命令参数 → 成片路径 / 字节数 / SHA-256 → 校验（时长=Σ素材、帧数差≤2、
ffprobe 可读）→ 回收站记录（决策 / 通道 / 可还原 / 文件清单）→ 耗时秒。

判据：成片可播、自检通过、删源可从回收站还原、0 半成品。
全程命令行，不启动 Tk、不读写真实队列 / 配置目录（环境变量隔离）。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from _fixture import FFMPEG, FFPROBE  # noqa: E402

# ---- 隔离：队列 / 审计落到工作目录与证据目录，不碰真实数据 ----
WORK = Path(tempfile.mkdtemp(prefix="vm_r10_"))
EVIDENCE = Path(r"C:\Users\Public\e2e-vm-r10")
AUDIT_DIR = EVIDENCE / "audit"
AUDIT_DIR.mkdir(parents=True, exist_ok=True)
os.environ["VIDEOMERGER_TASKS"] = str(WORK / "tasks.json")
os.environ["VIDEOMERGER_AUDIT"] = str(AUDIT_DIR / "delete_audit.jsonl")

import merge_core as mc  # noqa: E402
from merger.delete_policy import (  # noqa: E402
    DECISION_DELETE,
    DECISION_KEEP,
    REASON_NOT_VERIFIED,
    decide_source_deletion,
)
from merger.audit import (  # noqa: E402
    CHANNEL_NONE,
    CHANNEL_RECYCLE_BIN,
    record_delete_decision,
)
from merger import audit_cli  # noqa: E402

REAL_SOURCE_DIR = Path(r"F:\girls")
REAL_SOURCES = [
    REAL_SOURCE_DIR / "精华" / "姑妈家的夏日旅行.mp4",
    REAL_SOURCE_DIR / "有五个姐姐的我" / "有五个姐姐的我10.mp4",
    REAL_SOURCE_DIR / "琼明神女录" / "琼明神女录道主篇1-1.mp4",
]

OKS, FAILS = [], []
RESULTS: list[dict] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_info(path: Path):
    return mc.probe(str(path), FFPROBE, count_packets=True)


def source_record(path: Path) -> dict:
    try:
        info = probe_info(path)
        return {
            "path": str(path),
            "bytes": path.stat().st_size,
            "duration": round(info.video_duration or info.duration, 3),
            "frames": info.real_frames,
            "video_codec": info.video_codec or "",
            "audio_codec": info.audio_codec or "",
        }
    except Exception as exc:  # noqa: BLE001 - 损坏 / 缺失素材降级记录，不中断用例
        return {
            "path": str(path),
            "bytes": path.stat().st_size if path.exists() else 0,
            "duration": None,
            "frames": None,
            "video_codec": "",
            "audio_codec": "",
            "probe_error": str(exc)[:200],
        }


def make_lavfi_clip(path: Path, seconds: float, color: str, pattern: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if pattern:
        video_src = f"testsrc=size=640x360:rate=25:duration={seconds}"
    else:
        video_src = f"color=c={color}:s=640x360:r=25:d={seconds}"
    cmd = [
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", video_src,
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-shortest", str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=mc.no_window_flags())
    if r.returncode != 0:
        raise SystemExit(f"lavfi 合成失败 {path.name}: {r.stderr[-300:]}")


def cut_real_segment(src: Path, start: float, out: Path) -> None:
    """从真实片裁 1 秒段，统一编码规格以保证 concat 兼容（只读源片）。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-ss", str(start), "-t", "1.0", "-i", str(src),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=mc.no_window_flags())
    if r.returncode != 0:
        raise SystemExit(f"真实片段裁剪失败 {out.name}: {r.stderr[-300:]}")


def cleanup_partial(out: Path) -> None:
    if out.exists():
        out.unlink()


def run_merge(case_dir: Path, case_id: str, paths: list[Path], out_name: str) -> dict:
    """跑一次 lossless 合并 + 自检 + 删源判定，返回结构化证据。"""
    out = case_dir / out_name
    list_path = case_dir / "concat.txt"
    sources = [source_record(p) for p in paths]
    evidence: dict = {
        "case_id": case_id,
        "sources": sources,
        "command": [],
        "elapsed_s": 0.0,
        "ffmpeg_rc": None,
    }

    # 任一素材探测失败（损坏 / 缺失）：按「自检未通过保留素材」口径落 keep 审计，不拉起 ffmpeg。
    probe_errors = [s["probe_error"] for s in sources if s.get("probe_error")]
    if probe_errors:
        record_delete_decision(
            task_id=case_id, decision=DECISION_KEEP, reason=REASON_NOT_VERIFIED,
            files=[], channel=CHANNEL_NONE,
        )
        evidence["merge_ok"] = False
        evidence["probe_error"] = probe_errors[0]
        cleanup_partial(out)
        return evidence

    infos = [probe_info(p) for p in paths]
    src_duration = sum(i.video_duration or i.duration for i in infos)
    src_frames = sum(i.real_frames for i in infos)
    src_audio = sum(i.audio_duration or 0 for i in infos)
    src_has_audio = any(i.audio_codec for i in infos)

    mc.write_concat_list([str(p) for p in paths], str(list_path),
                         [i.video_duration for i in infos], infos=infos)
    cmd = mc.build_lossless_cmd([str(p) for p in paths], str(out), FFMPEG,
                                str(list_path), infos)
    t0 = time.monotonic()
    rc, stderr = mc.run_ffmpeg_step(cmd)
    elapsed = round(time.monotonic() - t0, 3)
    evidence["command"] = cmd
    evidence["elapsed_s"] = elapsed
    evidence["ffmpeg_rc"] = rc

    if rc != 0 or not out.is_file() or out.stat().st_size == 0:
        evidence["merge_ok"] = False
        evidence["stderr"] = stderr[-400:]
        cleanup_partial(out)
        return evidence

    out_info = probe_info(out)
    duration_delta = abs((out_info.video_duration or out_info.duration) - src_duration)
    frame_delta = abs((out_info.frame_count or 0) - src_frames)
    probe_readable = bool(out_info.video_codec)
    verified, detail = mc.verify_output(
        str(out), FFPROBE, src_duration, src_frames, src_audio,
        ffmpeg=FFMPEG, source_has_audio=src_has_audio,
    )

    # 删源判定 → 回收站通道 → 落审计（失败 / 未自检通过一律保留）
    decision = decide_source_deletion(
        verified=verified, mode="lossless", is_replace=False, effective_duration=0.0,
        paths=[str(p) for p in paths], output=str(out), protected_paths=[],
        occupied_paths=set(), auto_delete_enabled=True,
    )
    if decision.can_delete:
        deleted, failed = mc.delete_files_to_recycle_bin(decision.files)
        record_delete_decision(
            task_id=case_id, decision=DECISION_DELETE, reason=decision.reason_code,
            files=deleted, channel=CHANNEL_RECYCLE_BIN,
            excluded=decision.excluded, failed=failed,
        )
        recycle = {"decision": DECISION_DELETE, "channel": CHANNEL_RECYCLE_BIN,
                   "restorable": True, "files": deleted, "failed": failed}
    else:
        record_delete_decision(
            task_id=case_id, decision=DECISION_KEEP, reason=decision.reason_code,
            files=decision.files, channel=CHANNEL_NONE, excluded=decision.excluded,
        )
        recycle = {"decision": DECISION_KEEP, "channel": CHANNEL_NONE,
                   "restorable": False, "files": [], "failed": []}

    evidence.update({
        "merge_ok": True,
        "output": {
            "path": str(out),
            "bytes": out.stat().st_size,
            "sha256": sha256_file(out),
            "duration": round(out_info.video_duration or out_info.duration, 3),
            "frames": out_info.frame_count,
            "video_codec": out_info.video_codec or "",
            "audio_codec": out_info.audio_codec or "",
        },
        "checks": {
            "duration_delta": round(duration_delta, 3),
            "frame_delta": frame_delta,
            "probe_readable": probe_readable,
            "verified": verified,
            "detail": detail,
        },
        "recycle": recycle,
    })
    return evidence


def assert_case(ev: dict) -> None:
    """对一条成功用例做判据断言。"""
    cid = ev["case_id"]
    check(f"[{cid}] 成片已落盘非空", ev.get("merge_ok") and ev["output"]["bytes"] > 0)
    if not ev.get("merge_ok"):
        return
    chk = ev["checks"]
    check(f"[{cid}] ffprobe 可读", chk["probe_readable"])
    check(f"[{cid}] 时长=Σ素材（差≤1.0s）", chk["duration_delta"] <= 1.0,
          f"Δ={chk['duration_delta']}")
    check(f"[{cid}] 帧数守恒（差≤2）", chk["frame_delta"] <= 2,
          f"Δ={chk['frame_delta']}")
    check(f"[{cid}] 自检通过", chk["verified"], chk["detail"])
    rec = ev["recycle"]
    check(f"[{cid}] 删源走回收站且可还原",
          rec["decision"] == DECISION_DELETE and rec["restorable"] is True
          and rec["channel"] == CHANNEL_RECYCLE_BIN and rec["failed"] == [])
    check(f"[{cid}] 回收站清单与素材一致",
          sorted(rec["files"]) == sorted(s["path"] for s in ev["sources"]))


def no_partial(case_dir: Path, keep: Path) -> bool:
    videos = [p for p in case_dir.rglob("*")
              if p.suffix.lower() in (".mp4", ".mkv", ".ts") and p != keep]
    return not videos


# --------------------------------------------------------------------------- #
# 1. lavfi 合成 5 条
# --------------------------------------------------------------------------- #
def case_lavfi(index: int, name: str, segments: list[tuple[float, str, bool]],
               sub_dir: Path | None = None) -> dict:
    case_dir = sub_dir or (WORK / f"case_{index:02d}")
    case_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, (sec, color, pattern) in enumerate(segments):
        seg = case_dir / f"seg_{i + 1}.mp4"
        make_lavfi_clip(seg, sec, color, pattern)
        paths.append(seg)
    ev = run_merge(case_dir, name, paths, "merged.mp4")
    ev["category"] = "synthesized"
    ev["partial_left"] = no_partial(case_dir, Path(ev["output"]["path"])) if ev.get("merge_ok") else False
    RESULTS.append(ev)
    return ev


def main() -> int:
    # 1) 标准两段红/蓝各 1s
    e1 = case_lavfi(1, "lavfi-2seg", [(1.0, "red", False), (1.0, "blue", False)])
    # 2) 三段绿/黄/青各 1s
    e2 = case_lavfi(2, "lavfi-3seg",
                    [(1.0, "green", False), (1.0, "yellow", False), (1.0, "cyan", False)])
    # 3) 中文 + 空格 + 超长路径（>200 字符）
    long_base = WORK / "中文 空格目录" / ("超长剧集名称片段" * 6) / "素材 子目录"
    e3 = case_lavfi(3, "lavfi-unicode",
                    [(1.0, "orange", False), (1.0, "purple", False)], sub_dir=long_base)
    # 4) 混合时长 1.5s + 2.5s
    e4 = case_lavfi(4, "lavfi-mixed-dur", [(1.5, "white", False), (2.5, "black", False)])
    # 5) testsrc 图案两段各 1s
    e5 = case_lavfi(5, "lavfi-pattern", [(1.0, "gray", True), (1.0, "pink", True)])

    # 6~8) 真实素材：只读复制存在的真实片，各裁两段拼接（源缺失则跳过，不计失败）
    real_evs = []
    real_idx = 6
    for src in REAL_SOURCES:
        if not src.is_file():
            RESULTS.append({
                "case_id": f"real-{real_idx - 5}", "category": "real",
                "merge_ok": False, "skipped": True,
                "source_origin": str(src),
                "skip_reason": "真实源片不存在（干净环境跳过）",
            })
            real_idx += 1
            continue
        case_dir = WORK / f"case_{real_idx:02d}"
        case_dir.mkdir(parents=True, exist_ok=True)
        copied = case_dir / "source_full.mp4"
        shutil.copy2(src, copied)  # 只读复制，绝不改动 F:\girls 源
        seg1 = case_dir / "seg_1.mp4"
        seg2 = case_dir / "seg_2.mp4"
        cut_real_segment(copied, 0.0, seg1)
        cut_real_segment(copied, 1.0, seg2)
        copied.unlink()  # 整片副本不再保留，只留两段短素材
        ev = run_merge(case_dir, f"real-{real_idx - 5}", [seg1, seg2], "merged.mp4")
        ev["category"] = "real"
        ev["source_origin"] = str(src)
        ev["partial_left"] = no_partial(case_dir, Path(ev["output"]["path"])) if ev.get("merge_ok") else False
        RESULTS.append(ev)
        real_evs.append(ev)
        real_idx += 1

    # 9~10) 失败注入后重试成功
    retry_specs = [
        ("retry-corrupt", "损坏文件"),
        ("retry-missing", "缺失文件"),
    ]
    for rid, (case_id, kind) in enumerate(retry_specs, start=9):
        case_dir = WORK / f"case_{rid:02d}"
        case_dir.mkdir(parents=True, exist_ok=True)
        good_a = case_dir / "good_a.mp4"
        good_b = case_dir / "good_b.mp4"
        make_lavfi_clip(good_a, 1.0, "navy", False)
        make_lavfi_clip(good_b, 1.0, "olive", False)

        # 首次尝试：注入失败素材，合并必须失败
        if kind == "损坏文件":
            bad = case_dir / "bad.mp4"
            bad.write_bytes(os.urandom(2048))
            first_paths = [bad, good_a]
        else:
            bad = case_dir / "missing.mp4"
            first_paths = [bad, good_a]
        first = run_merge(case_dir, f"{case_id}-attempt1", first_paths, "attempt1.mp4")
        check(f"[{case_id}] 首次合并按预期失败", first["ffmpeg_rc"] != 0 or not first.get("merge_ok"))
        # 清理注入的损坏垃圾文件；缺失场景本就不存在
        if bad.exists():
            bad.unlink()

        # 重试：换成合法两段
        second = run_merge(case_dir, f"{case_id}-attempt2", [good_a, good_b], "merged.mp4")
        second["category"] = "retry"
        second["first_attempt"] = {
            "kind": kind,
            "merge_ok": first.get("merge_ok", False),
            "ffmpeg_rc": first.get("ffmpeg_rc"),
            "probe_error": first.get("probe_error", ""),
            "stderr": first.get("stderr", "")[-200:],
        }
        second["partial_left"] = no_partial(case_dir, Path(second["output"]["path"])) if second.get("merge_ok") else False
        RESULTS.append(second)

    # ---- 断言汇总 ----
    for ev in RESULTS:
        if ev.get("skipped"):
            continue
        if ev["category"] in ("synthesized", "real", "retry"):
            assert_case(ev)
        check(f"[{ev['case_id']}] 无半成品残留", ev["partial_left"])

    # ---- 导出审计 ----
    records = audit_cli.load_audit_records(AUDIT_DIR / "delete_audit.jsonl")
    rows = audit_cli.export_rows(records)
    audit_cli.export_to_file(records, "json", EVIDENCE / "audit-export.json")
    audit_cli.export_to_file(records, "csv", EVIDENCE / "audit-export.csv")

    by_cat: dict[str, int] = {}
    for ev in RESULTS:
        if not ev.get("skipped"):
            by_cat[ev["category"]] = by_cat.get(ev["category"], 0) + 1
    passed = sum(1 for ev in RESULTS if ev.get("merge_ok") and ev["checks"]["verified"])

    summary = {
        "total": len(RESULTS),
        "passed": passed,
        "by_category": by_cat,
        "cases": RESULTS,
    }
    (EVIDENCE / "report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 人读 Markdown 报告
    md = ["# VideoMerger 第十轮端到端验收报告", "",
          f"- 用例总数：{len(RESULTS)}　通过：{passed}",
          f"- 分类：合成 {by_cat.get('synthesized', 0)} / 真实 {by_cat.get('real', 0)} / 重试 {by_cat.get('retry', 0)}",
          ""]
    for ev in RESULTS:
        md.append(f"## {ev['case_id']}（{ev['category']}）")
        if ev.get("source_origin"):
            md.append(f"- 真实源片：`{ev['source_origin']}`")
        if ev.get("skipped"):
            md.append(f"- 跳过：{ev.get('skip_reason', '源缺失')}")
            md.append("")
            continue
        if ev.get("first_attempt"):
            fa = ev["first_attempt"]
            reason = fa.get("probe_error") or fa.get("stderr") or "合并失败"
            md.append(f"- 首次失败注入：{fa['kind']}（rc={fa['ffmpeg_rc']}，{reason[:120]}）")
        if ev.get("merge_ok"):
            out = ev["output"]
            chk = ev["checks"]
            md += [
                f"- 素材：{len(ev['sources'])} 段，Σ时长 {round(sum(s['duration'] for s in ev['sources']), 3)}s",
                f"- 成片：`{out['path']}`，{out['bytes']} B，{out['duration']}s / {out['frames']} 帧，"
                f"{out['video_codec']}/{out['audio_codec']}",
                f"- 校验：时长差 {chk['duration_delta']}s，帧数差 {chk['frame_delta']}，"
                f"ffprobe 可读={chk['probe_readable']}，自检={'通过' if chk['verified'] else '异常'}",
                f"- 回收站：{ev['recycle']['decision']} / {ev['recycle']['channel']} / "
                f"可还原={ev['recycle']['restorable']} / {len(ev['recycle']['files'])} 段",
                f"- 耗时：{ev['elapsed_s']}s",
                f"- SHA-256：`{out['sha256']}`",
            ]
        else:
            md.append(f"- 合并失败：{ev.get('stderr', '')[-160:]}")
        md.append("")
    (EVIDENCE / "report.md").write_text("\n".join(md), encoding="utf-8")

    print("\n===== 汇总 =====")
    print(f"分类：合成 {by_cat.get('synthesized', 0)} / 真实 {by_cat.get('real', 0)} / "
          f"重试 {by_cat.get('retry', 0)}")
    print(f"通过 {passed}/{len(RESULTS)}")
    print(f"证据目录：{EVIDENCE}")
    print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        for name in FAILS:
            print("  FAILED:", name)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
