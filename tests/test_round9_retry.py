# -*- coding: utf-8 -*-
"""第九轮回归：失败后的状态恢复与可重试（命令行 / 无头 Tk，不弹窗、不抢桌面）。

覆盖：
1. 状态序列：失败 → 排队中 → 执行中 → 完成，可逐条断言。
2. 重试去重：同一输出名在队列里只允许一条活跃任务；重复重试不新增条目；
   完成态任务不可重试。
3. 持久化不被写坏：重试 / 收尾后 tasks.json 可解析、顶层键与每条任务键集合
   不变；config.json 前后两次均可解析、键集合一致。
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

# 队列持久化隔离：各测试各跑各的 tasks.json，不碰真实队列
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r9_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merger.config import load_config  # noqa: E402
from merger.models import task_to_dict  # noqa: E402
from merger.utils import RETRYABLE_STATUSES, ACTIVE_TASK_STATUSES  # noqa: E402

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def make_clip(target: Path, seconds: int = 1) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(target),
    ], check=True)


def blank_task(paths: list[str], output: str, ffmpeg: str = FFMPEG) -> vm.MergeTask:
    return vm.MergeTask(
        paths=paths, names=[Path(p).name for p in paths], output=output,
        mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
        reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
        expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg=ffmpeg,
        ffprobe=FFPROBE, source_gaps=[], label=Path(output).name,
    )


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: None
    vm.messagebox.askyesno = lambda *a, **k: True
    # 隔离配置落盘：走完退出路径但不写真实 config.json
    vm.save_config = lambda *a, **k: None
    # 自动删素材一律不触发，避免删掉测试素材
    vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
    vm.VideoMergerApp.start_probe = lambda self: None
    vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
    vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True


def active_count(tasks: list[vm.MergeTask], output: str) -> int:
    return sum(1 for t in tasks
               if t.output == output and t.status in ACTIVE_TASK_STATUSES)


def main() -> int:
    stub_dialogs()
    root = tk.Tk()
    root.withdraw()
    try:
        work = Path(tempfile.mkdtemp(prefix="vm_r9_"))
        src_a = work / "a.mp4"
        src_b = work / "b.mp4"
        make_clip(src_a)
        make_clip(src_b)
        infos = [mc.probe(str(src_a), FFPROBE), mc.probe(str(src_b), FFPROBE)]

        # 真实合并出一条合法成品，供收尾自检通过
        merged = work / "merged.mp4"
        list_path = str(work / "concat.txt")
        mc.write_concat_list([str(src_a), str(src_b)], list_path,
                             durations=[i.video_duration for i in infos], infos=infos)
        merge_cmd = mc.build_lossless_cmd(
            [str(src_a), str(src_b)], str(merged), FFMPEG, list_path, infos)
        rc, err = mc.run_ffmpeg_step(merge_cmd)
        check("真实合并产物生成", rc == 0 and merged.is_file() and merged.stat().st_size > 0,
              err[:160])
        out_info = mc.probe(str(merged), FFPROBE)
        expected_dur = out_info.video_duration
        expected_frames = int(round(out_info.real_frame_count))

        app = vm.VideoMergerApp(root)
        app.ffmpeg_var.set(FFMPEG)

        # ---------- 1. 状态序列：失败 → 排队中 → 执行中 → 完成 ----------
        print("\n--- 1. 状态序列 ---", flush=True)
        seq_task = blank_task([str(src_a), str(src_b)], str(merged))
        seq_task.infos = infos
        seq_task.expected_duration = expected_dur
        seq_task.expected_frames = expected_frames
        seq_task.effective_duration = expected_dur
        seq_task.effective_frames = expected_frames
        seq_task.status = "失败"
        seq_task.error = "FFmpeg 缺失（模拟上一轮失败）"
        app.tasks.append(seq_task)

        sequence = [seq_task.status]
        retry_ok = app.retry_task(seq_task)
        sequence.append(seq_task.status)
        check("失败任务可重试入队", retry_ok is True)
        check("重试后回到排队中", seq_task.status == "排队中", seq_task.status)

        # 模拟队列调度器接手（与 _queue_scheduler 同一状态置位）
        seq_task.status = "执行中"
        seq_task.started = True
        sequence.append(seq_task.status)

        # 真实收尾：走 on_task_done 完整自检 → 完成
        app.on_task_done(seq_task, True, "", [], expected_frames, expected_dur)
        sequence.append(seq_task.status)
        check("状态序列 失败→排队中→执行中→完成",
              sequence == ["失败", "排队中", "执行中", "完成"],
              " → ".join(sequence))
        check("完成态任务自检通过", seq_task.verified is True, seq_task.verify_detail)

        # ---------- 3. 重试去重 ----------
        print("\n--- 3. 重试去重 ---", flush=True)
        dup_out = str(work / "dup.mp4")
        d1 = blank_task([str(src_a)], dup_out)
        d1.status = "失败"
        d2 = blank_task([str(src_b)], dup_out)
        d2.status = "失败"
        app.tasks.append(d1)
        app.tasks.append(d2)

        n_before = len(app.tasks)
        r1 = app.retry_task(d1)
        check("第一条失败任务重试入队", r1 is True)
        check("第一条回排队中", d1.status == "排队中")

        # 同一输出名已有 d1 在队列，d2 再次重试不得重复入队
        r2 = app.retry_task(d2)
        check("同输出已有活跃任务，重复重试被拒", r2 is False)
        check("拒绝后队列条数不新增", len(app.tasks) == n_before,
              f"before={n_before} after={len(app.tasks)}")
        check("同输出活跃任务仅一条", active_count(app.tasks, dup_out) == 1,
              f"active={active_count(app.tasks, dup_out)}")
        check("被拒任务仍为失败态", d2.status == "失败")

        # 队列里存在可重试（失败）任务时，按钮文案切为「重试此次」
        app._refresh_task_rows()
        check("存在可重试任务时按钮文案=重试此次",
              app.retry_btn.cget("text") == "重试此次", app.retry_btn.cget("text"))

        # 完成态任务不可重试
        done = blank_task([str(src_a)], str(work / "done.mp4"))
        done.status = "完成"
        app.tasks.append(done)
        r3 = app.retry_task(done)
        check("完成态任务不可重试", r3 is False)
        check("完成态不被改动", done.status == "完成")

        # ---------- 4. 持久化不被写坏 ----------
        print("\n--- 4. tasks.json / config.json 完整性 ---", flush=True)
        tasks_path = Path(app.tasks_path)
        check("tasks.json 已落盘", tasks_path.is_file())
        parsed = None
        try:
            parsed = json.loads(tasks_path.read_text(encoding="utf-8"))
            check("tasks.json 可解析", isinstance(parsed, dict))
        except (OSError, ValueError) as exc:
            check("tasks.json 可解析", False, repr(exc))
        if parsed is not None:
            top_keys = set(parsed.keys())
            check("tasks.json 顶层键不变",
                  top_keys == {"version", "saved_at", "tasks"}, str(top_keys))
            task_keys = set(task_to_dict(blank_task([str(src_a)], str(work / "k.mp4"))).keys())
            records = parsed.get("tasks") or []
            key_ok = all(set(rec.keys()) == task_keys for rec in records)
            check("每条任务记录键集合不变", key_ok, f"records={len(records)}")

        cfg_before = load_config()
        cfg_before_keys = set(cfg_before.keys())
        # 再走一次重试/收尾路径，config 不应被写坏
        d3 = blank_task([str(src_b)], str(work / "cfg.mp4"))
        d3.status = "失败"
        app.tasks.append(d3)
        app.retry_task(d3)
        app.on_task_done(d3, False, "模拟失败收尾", [], 0, 0.0)
        cfg_after = load_config()
        cfg_after_keys = set(cfg_after.keys())
        check("config.json 重试后仍可解析", isinstance(cfg_after, dict))
        check("config.json 键集合前后一致", cfg_before_keys == cfg_after_keys,
              f"before={len(cfg_before_keys)} after={len(cfg_after_keys)}")

        root.update()
    finally:
        root.destroy()

    print("\n" + "=" * 66)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
