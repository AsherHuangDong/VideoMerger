# -*- coding: utf-8 -*-
"""第十一轮（0.2.9）打包发布回归：无头命令行复验，不起 Tk 主循环、不抢桌面。

覆盖：
1. 版本号：APP_VERSION == 0.2.9。
2. 三档 DPI 布局：1.0 / 1.25 / 1.5 各建 withdraw 主窗，遍历已映射控件断言右/下边缘
   不越界，越界清单 0 条。
3. 核心合并：3 段素材（含中文+空格长路径）合并一次，自检时长差 0、帧数差 0，
   ffprobe 可读并报出时长。
4. 失败重试：坏素材入队进入失败态 → 可重试回排队列 → 重试后完成；
   状态序列 ``失败 → 排队中 → 执行中 → 完成``，同输出名活跃任务仅一条、不重复入队。

证据落盘到 ``C:\\Users\\Public\\release-r11\\vm\\report.json``。
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _fixture import FFMPEG, FFPROBE  # noqa: E402

# 队列持久化隔离：不碰真实 tasks.json
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r11_{os.getpid()}.json")

EVIDENCE = Path(r"C:\Users\Public\release-r11\vm")
EVIDENCE.mkdir(parents=True, exist_ok=True)

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merger.constants import APP_VERSION  # noqa: E402
from merger.utils import ACTIVE_TASK_STATUSES  # noqa: E402

OKS, FAILS = [], []
REPORT: dict = {"version": APP_VERSION, "checks": {}, "cases": []}


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


# --------------------------------------------------------------------------- #
# 素材生成 / 合并辅助
# --------------------------------------------------------------------------- #
def make_clip(target: Path, seconds: float, color: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=25:d={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-shortest", str(target),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=mc.no_window_flags())
    if r.returncode != 0:
        raise SystemExit(f"素材生成失败 {target.name}: {r.stderr[-300:]}")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def merge_three_segments(work: Path) -> dict:
    """3 段（含中文+空格长路径）lossless 合并，返回结构化证据。"""
    base = work / "中文 空格目录" / ("超长剧集名称片段" * 6) / "素材 子目录"
    base.mkdir(parents=True, exist_ok=True)
    segs = [base / "seg_1.mp4", base / "seg_2.mp4", base / "seg_3.mp4"]
    for seg, color in zip(segs, ("red", "green", "blue")):
        make_clip(seg, 1.0, color)

    infos = [mc.probe(str(p), FFPROBE) for p in segs]
    src_duration = sum(i.video_duration or i.duration for i in infos)
    src_frames = sum(i.real_frames for i in infos)
    src_audio = sum(i.audio_duration or 0 for i in infos)
    src_has_audio = any(i.audio_codec for i in infos)

    out = base / "merged.mp4"
    list_path = base / "concat.txt"
    mc.write_concat_list([str(p) for p in segs], str(list_path),
                         [i.video_duration for i in infos], infos=infos)
    cmd = mc.build_lossless_cmd([str(p) for p in segs], str(out), FFMPEG,
                                str(list_path), infos)
    t0 = time.monotonic()
    rc, stderr = mc.run_ffmpeg_step(cmd)
    elapsed = round(time.monotonic() - t0, 3)

    ev: dict = {
        "case_id": "core-merge-3seg",
        "sources": [str(p) for p in segs],
        "command": cmd,
        "elapsed_s": elapsed,
        "ffmpeg_rc": rc,
    }
    if rc != 0 or not out.is_file() or out.stat().st_size == 0:
        ev["merge_ok"] = False
        ev["stderr"] = stderr[-400:]
        return ev

    out_info = mc.probe(str(out), FFPROBE)
    duration_delta = round(abs((out_info.video_duration or out_info.duration) - src_duration), 3)
    frame_delta = abs((out_info.frame_count or 0) - src_frames)
    probe_readable = bool(out_info.video_codec)
    verified, detail = mc.verify_output(
        str(out), FFPROBE, src_duration, src_frames, src_audio,
        ffmpeg=FFMPEG, source_has_audio=src_has_audio)

    ev.update({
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
            "duration_delta": duration_delta,
            "frame_delta": frame_delta,
            "probe_readable": probe_readable,
            "verified": verified,
            "detail": detail,
            "src_duration": round(src_duration, 3),
            "src_frames": src_frames,
        },
    })
    return ev


# --------------------------------------------------------------------------- #
# 布局越界（无头 withdraw 建窗）
# --------------------------------------------------------------------------- #
def _walk(w: tk.Widget):
    yield w
    for child in w.winfo_children():
        yield from _walk(child)


def layout_violations(root: tk.Tk) -> list[tuple]:
    root.update_idletasks()
    root.update()
    W, H = root.winfo_width(), root.winfo_height()
    rx, ry = root.winfo_rootx(), root.winfo_rooty()
    bad: list[tuple] = []
    for w in _walk(root):
        try:
            if not w.winfo_exists():
                continue
            ww, hh = w.winfo_width(), w.winfo_height()
            if ww <= 1 or hh <= 1:
                continue
            x = w.winfo_rootx() - rx
            y = w.winfo_rooty() - ry
            if x + ww > W + 1 or y + hh > H + 1:
                bad.append((w.winfo_class(), w.winfo_pathname(w),
                            x + ww, y + hh, W, H))
        except tk.TclError:
            continue
    return bad


def test_layout_scales() -> dict:
    print("\n--- 三档 DPI 布局越界 ---", flush=True)
    per_scale: dict = {}
    for scale in (1.0, 1.25, 1.5):
        root = tk.Tk()
        root.withdraw()
        if scale != 1.0:
            root.tk.call("tk", "scaling", scale)
        app = vm.VideoMergerApp(root)
        bad = layout_violations(root)
        check(f"scale={scale} 越界 0 条", len(bad) == 0,
              f"bad={len(bad)}" + (f" 首条={bad[0]}" if bad else ""))
        per_scale[str(scale)] = {"violations": len(bad), "bad": bad}
        app.on_close()
    return per_scale


# --------------------------------------------------------------------------- #
# 失败重试（Tk 壳，无头）
# --------------------------------------------------------------------------- #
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


def active_count(tasks: list[vm.MergeTask], output: str) -> int:
    return sum(1 for t in tasks if t.output == output and t.status in ACTIVE_TASK_STATUSES)


def test_retry(work: Path) -> dict:
    print("\n--- 失败注入重试 ---", flush=True)
    root = tk.Tk()
    root.withdraw()
    result: dict = {"sequence": [], "active_after_retry": None, "queue_size_delta": None}
    try:
        good_a = work / "good_a.mp4"
        good_b = work / "good_b.mp4"
        make_clip(good_a, 1.0, "navy")
        make_clip(good_b, 1.0, "olive")
        infos = [mc.probe(str(good_a), FFPROBE), mc.probe(str(good_b), FFPROBE)]

        merged = work / "retry-merged.mp4"
        list_path = str(work / "retry_concat.txt")
        mc.write_concat_list([str(good_a), str(good_b)], list_path,
                             [i.video_duration for i in infos], infos=infos)
        cmd = mc.build_lossless_cmd([str(good_a), str(good_b)], str(merged), FFMPEG,
                                    list_path, infos)
        rc, _ = mc.run_ffmpeg_step(cmd)
        check("重试目标成片已生成", rc == 0 and merged.is_file() and merged.stat().st_size > 0)
        out_info = mc.probe(str(merged), FFPROBE)
        expected_dur = out_info.video_duration
        expected_frames = int(round(out_info.real_frame_count))

        app = vm.VideoMergerApp(root)
        app.ffmpeg_var.set(FFMPEG)

        # 坏素材入队：损坏文件（urandom），模拟探测/解码失败收尾进入失败态
        bad = work / "bad.mp4"
        bad.write_bytes(os.urandom(2048))
        task = blank_task([str(bad), str(good_a)], str(merged))
        task.infos = infos
        task.expected_duration = expected_dur
        task.expected_frames = expected_frames
        task.effective_duration = expected_dur
        task.effective_frames = expected_frames
        task.status = "失败"
        task.error = "素材损坏：无法解码（模拟失败收尾）"
        app.tasks.append(task)

        sequence = [task.status]
        retry_ok = app.retry_task(task)
        sequence.append(task.status)
        check("失败任务可重试入队", retry_ok is True)
        check("重试后回到排队中", task.status == "排队中", task.status)

        # 调度器接手
        task.status = "执行中"
        task.started = True
        sequence.append(task.status)

        app.on_task_done(task, True, "", [], expected_frames, expected_dur)
        sequence.append(task.status)
        check("状态序列 失败→排队中→执行中→完成",
              sequence == ["失败", "排队中", "执行中", "完成"], " → ".join(sequence))
        check("重试完成态自检通过", task.verified is True, task.verify_detail)
        result["sequence"] = sequence

        # 去重：同一输出名另一条失败任务再重试，不得重复入队
        dup_out = str(work / "dup.mp4")
        d1 = blank_task([str(good_a)], dup_out)
        d1.status = "失败"
        d2 = blank_task([str(good_b)], dup_out)
        d2.status = "失败"
        app.tasks.append(d1)
        app.tasks.append(d2)
        n_before = len(app.tasks)
        app.retry_task(d1)
        r2 = app.retry_task(d2)
        check("同输出已有活跃任务，重复重试被拒", r2 is False)
        check("拒绝后队列条数不新增", len(app.tasks) == n_before,
              f"before={n_before} after={len(app.tasks)}")
        check("同输出活跃任务仅一条", active_count(app.tasks, dup_out) == 1,
              f"active={active_count(app.tasks, dup_out)}")
        result["active_after_retry"] = active_count(app.tasks, dup_out)
        result["queue_size_delta"] = len(app.tasks) - n_before

        root.update()
    finally:
        root.destroy()
    return result


def main() -> int:
    stub_dialogs()

    # 1. 版本号
    check("版本号 = 0.2.9", APP_VERSION == "0.2.9", APP_VERSION)
    REPORT["checks"]["version"] = APP_VERSION == "0.2.9"

    work = Path(tempfile.mkdtemp(prefix="vm_r11_"))

    # 2. 三档 DPI 布局
    REPORT["layout"] = test_layout_scales()

    # 3. 核心合并（3 段中文长路径）
    print("\n--- 核心合并：3 段中文长路径 ---", flush=True)
    merge_ev = merge_three_segments(work)
    REPORT["cases"].append(merge_ev)
    if merge_ev.get("merge_ok"):
        c = merge_ev["checks"]
        check("成片 ffprobe 可读", c["probe_readable"])
        check("时长差 = 0", c["duration_delta"] == 0, f"Δ={c['duration_delta']}")
        check("帧数差 = 0", c["frame_delta"] == 0, f"Δ={c['frame_delta']}")
        check("自检通过", c["verified"], c["detail"])
        check("成片报出时长", merge_ev["output"]["duration"] > 0,
              f"{merge_ev['output']['duration']}s")
    else:
        check("核心合并成功", False, merge_ev.get("stderr", ""))

    # 4. 失败重试
    REPORT["retry"] = test_retry(work)

    # 汇总落盘
    REPORT["summary"] = {
        "passed": len(OKS),
        "failed": len(FAILS),
        "failures": FAILS,
    }
    (EVIDENCE / "report.json").write_text(
        json.dumps(REPORT, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 汇总 =====")
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        for name in FAILS:
            print("  FAILED:", name)
        return 1
    print(f"证据目录：{EVIDENCE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
