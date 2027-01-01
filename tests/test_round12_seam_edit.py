# -*- coding: utf-8 -*-
"""第十二轮回归：接缝自动抽检 + 排队中任务可编辑（命令行 / 无头 Tk，不弹窗、不抢桌面）。

P1 接缝抽检（``merge_core.audit_seams``）：
- ffprobe 对齐成片时长与素材总和，探测关键帧分布，逐接缝抽帧判连续性；
- 自动分级 ``ok`` / ``needs_review`` / ``skipped``，结构化证据落 JSON；
- 黑场接缝、时长未对齐判需人工；单段素材 / 工具不可用记跳过，不误判。

P2 队列可编辑（``VideoMergerApp.apply_task_params``）：
- 排队中（含已暂停、未开工）任务参数写回同一对象，不新建、不新增队列条目；
- 执行中 / 已结束 / 已开工任务拒绝；非法枚举与越界值丢弃对应字段。

边界：不触发自动删源、不动回收站通道；测试经环境变量隔离队列文件。
"""
import json
import os
import subprocess
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _fixture import FFMPEG, FFPROBE, PROJECT_ROOT  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r12_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402

EVIDENCE_DIR = Path(r"C:\Users\Public\e2e-vm-r12")
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
EVIDENCE_FILE = EVIDENCE_DIR / "seam_audit.json"

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def make_clip(target: Path, seconds: float, color: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=160x120:r=30:d={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(target),
    ], check=True)


def make_info(path: Path, duration: float) -> mc.MediaInfo:
    return mc.MediaInfo(
        path=str(path), duration=duration, width=160, height=120,
        video_codec="h264", audio_codec="aac", fps=30.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, video_duration=duration,
    )


def concat_two(a: Path, b: Path, out: Path) -> None:
    lst = out.with_suffix(".txt")
    lst.write_text(f"file '{a.name}'\nfile '{b.name}'\n", encoding="utf-8")
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i", str(lst), "-c", "copy", str(out),
    ], check=True)


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: None
    vm.messagebox.askyesno = lambda *a, **k: True
    vm.save_config = lambda *a, **k: None
    vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
    vm.VideoMergerApp.start_probe = lambda self: None
    vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
    vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True


def blank_task(paths: list[str], output: str) -> vm.MergeTask:
    return vm.MergeTask(
        paths=paths, names=[Path(p).name for p in paths], output=output,
        mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
        reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
        expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg=FFMPEG,
        ffprobe=FFPROBE, source_gaps=[], label=Path(output).name,
    )


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="vm_r12_"))

    # ---------- P1：接缝自动抽检 ----------
    print("\n--- P1 接缝自动抽检 ---", flush=True)
    clip_a = work / "a.mp4"
    clip_b = work / "b.mp4"
    make_clip(clip_a, 1.0, "red")
    make_clip(clip_b, 1.0, "blue")
    merged = work / "merged.mp4"
    concat_two(clip_a, clip_b, merged)

    audit = mc.audit_seams(
        str(merged), [make_info(clip_a, 1.0), make_info(clip_b, 1.0)],
        FFMPEG, FFPROBE, evidence_path=str(EVIDENCE_FILE))

    check("正常两段抽检分级 ok", audit["status"] == "ok", audit["status"])
    check("时长对齐通过", audit["duration_aligned"] is True, audit["duration_delta"])
    check("时长差≈0", audit["duration_delta"] is not None and audit["duration_delta"] <= 0.15,
          audit["duration_delta"])
    check("识别出 1 处接缝", len(audit["seams"]) == 1, len(audit["seams"]))
    check("关键帧列表非空", len(audit["keyframes"]) >= 1, len(audit["keyframes"]))
    seam0 = audit["seams"][0]
    check("接缝透出最近关键帧", seam0["nearest_keyframe"] is not None, seam0)
    check("接缝关键帧距离已记录", seam0["keyframe_distance"] is not None, seam0)

    evidence = json.loads(EVIDENCE_FILE.read_text(encoding="utf-8"))
    check("证据 JSON 落盘可解析", evidence["status"] == "ok" and "seams" in evidence,
          list(evidence.keys()))

    # 黑场段 → 需人工
    clip_black = work / "black.mp4"
    make_clip(clip_black, 1.0, "black")
    merged_black = work / "merged_black.mp4"
    concat_two(clip_a, clip_black, merged_black)
    audit_black = mc.audit_seams(
        str(merged_black), [make_info(clip_a, 1.0), make_info(clip_black, 1.0)],
        FFMPEG, FFPROBE)
    check("黑场接缝判需人工", audit_black["status"] == "needs_review", audit_black["status"])
    check("黑场问题进清单", any("黑帧" in p for p in audit_black["problems"]),
          audit_black["problems"])
    check("黑场接缝 issues 检出",
          any("黑帧" in i for i in audit_black["seams"][0]["issues"]),
          audit_black["seams"][0]["issues"])

    # 单段素材 → ok 且无接缝
    audit_single = mc.audit_seams(str(merged), [make_info(clip_a, 1.0)], FFMPEG, FFPROBE)
    check("单段素材判 ok", audit_single["status"] == "ok", audit_single["status"])
    check("单段无接缝", audit_single["seams"] == [], audit_single["seams"])

    # ffmpeg 不可用 → skipped，不误判
    audit_skip = mc.audit_seams(str(merged), [make_info(clip_a, 1.0), make_info(clip_b, 1.0)],
                                None, FFPROBE)
    check("ffmpeg 缺失记 skipped", audit_skip["status"] == "skipped", audit_skip["status"])

    # 时长未对齐（虚高素材时长 vs 实际成片）→ 需人工
    audit_drift = mc.audit_seams(
        str(merged), [make_info(clip_a, 5.0), make_info(clip_b, 5.0)], FFMPEG, FFPROBE)
    check("时长未对齐判需人工", audit_drift["status"] == "needs_review", audit_drift["status"])
    check("时长对齐标记为 False", audit_drift["duration_aligned"] is False,
          audit_drift["duration_delta"])

    # ---------- P2：排队中任务可编辑 ----------
    print("\n--- P2 排队中任务可编辑 ---", flush=True)
    stub_dialogs()
    root = tk.Tk()
    root.withdraw()
    try:
        app = vm.VideoMergerApp(root)

        t1 = blank_task([str(clip_a)], str(work / "out1.mp4"))
        t1.status = "排队中"
        app.tasks.append(t1)
        n0 = len(app.tasks)
        ok = app.apply_task_params(t1, {
            "mode": "h265", "crf": "20", "preset": "slow", "trim_mode": "exact",
            "unify_canvas": True, "canvas_ratio": "16:9",
            "output": str(work / "out2.mp4"), "label": "L2",
        })
        check("排队中任务参数写回成功", ok is True, ok)
        check("写回后仍是同一对象", app.tasks[0] is t1)
        check("队列条目数不变", len(app.tasks) == n0, len(app.tasks))
        check("状态保持排队中", t1.status == "排队中", t1.status)
        check("模式写回", t1.mode == "h265", t1.mode)
        check("CRF 写回", t1.crf == 20, t1.crf)
        check("预设写回", t1.preset == "slow", t1.preset)
        check("裁剪方式写回", t1.trim_mode == "exact", t1.trim_mode)
        check("统一画面写回", t1.unify_canvas is True)
        check("比例写回", t1.canvas_ratio == "16:9", t1.canvas_ratio)
        check("输出路径写回", Path(t1.output).name == "out2.mp4", t1.output)
        check("标签写回", t1.label == "L2", t1.label)

        # 全非法值 → 拒绝写回，字段保持原样
        t_bad = blank_task([str(clip_a)], str(work / "bad.mp4"))
        t_bad.status = "排队中"
        ok_bad = app.apply_task_params(t_bad, {"mode": "bogus", "crf": "999", "preset": "bogus"})
        check("全非法值拒绝写回", ok_bad is False, ok_bad)
        check("非法模式被丢弃", t_bad.mode == "lossless", t_bad.mode)
        check("越界 CRF 被丢弃", t_bad.crf == 16, t_bad.crf)

        # 混合：合法写回、非法丢弃
        t_mix = blank_task([str(clip_a)], str(work / "mix.mp4"))
        t_mix.status = "排队中"
        ok_mix = app.apply_task_params(t_mix, {"mode": "h264", "crf": "999"})
        check("混合参数部分写回", ok_mix is True and t_mix.mode == "h264" and t_mix.crf == 16,
              f"{ok_mix}/{t_mix.mode}/{t_mix.crf}")

        # 失败态不可编辑
        t_done = blank_task([str(clip_a)], str(work / "done.mp4"))
        t_done.status = "失败"
        ok_done = app.apply_task_params(t_done, {"mode": "h264"})
        check("失败态拒绝编辑", ok_done is False and t_done.mode == "lossless", t_done.mode)

        # 已开工（started=True）不可编辑
        t_started = blank_task([str(clip_a)], str(work / "started.mp4"))
        t_started.status = "排队中"
        t_started.started = True
        ok_started = app.apply_task_params(t_started, {"mode": "h264"})
        check("已开工任务拒绝编辑", ok_started is False and t_started.mode == "lossless",
              t_started.mode)
    finally:
        root.destroy()

    print(f"\n通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        for name in FAILS:
            print("  FAILED:", name)
        return 1
    print(f"证据目录：{EVIDENCE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
