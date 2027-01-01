# -*- coding: utf-8 -*-
"""第十三轮回归：接缝抽检接进真实合并链路——合并完自动落证据 JSON 并绑定队列条目。

覆盖：
1. 队列路径真实合并收尾（on_task_done → _verify_task_output → _run_seam_audit）：
   证据 JSON 自动落盘，task.seam_audit 回写 evidence_path，绑定 task_id/label/output。
2. 持久化闭环：摘要进 tasks.json，task_to_dict / task_from_dict 还原后证据路径不丢；
   老记录无 seam_audit 键时按空字典恢复，不崩。
3. 证据目录与删源审计同一可写目录，经 VIDEOMERGER_AUDIT 隔离；单段 / 空素材不崩。

边界：不触发自动删源、不动回收站通道；队列与审计路径均经环境变量隔离。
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

# 队列持久化隔离
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r13_{os.getpid()}.json")
# 审计目录隔离：删源审计 JSONL 与接缝证据同目录，均落到临时目录
AUDIT_DIR = Path(tempfile.mkdtemp(prefix="vm_r13_audit_"))
os.environ["VIDEOMERGER_AUDIT"] = str(AUDIT_DIR / "delete_audit.jsonl")

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merger.models import task_to_dict, task_from_dict  # noqa: E402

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
    vm.save_config = lambda *a, **k: None
    vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
    vm.VideoMergerApp.start_probe = lambda self: None
    vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
    vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True


def main() -> int:
    stub_dialogs()
    root = tk.Tk()
    root.withdraw()
    evidence_path: Path | None = None
    try:
        work = Path(tempfile.mkdtemp(prefix="vm_r13_"))
        src_a = work / "a.mp4"
        src_b = work / "b.mp4"
        make_clip(src_a)
        make_clip(src_b)
        infos = [mc.probe(str(src_a), FFPROBE), mc.probe(str(src_b), FFPROBE)]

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

        # ---------- 1. 队列链路真实合并落证据 ----------
        print("\n--- 1. 队列链路自动落证据 ---", flush=True)
        task = blank_task([str(src_a), str(src_b)], str(merged))
        task.infos = infos
        task.expected_duration = expected_dur
        task.expected_frames = expected_frames
        task.effective_duration = expected_dur
        task.effective_frames = expected_frames
        app.tasks.append(task)

        app.on_task_done(task, True, "", [], expected_frames, expected_dur)
        check("收尾进入完成态", task.status in ("完成", "完成·自检异常"), task.status)
        check("抽检结果已挂到任务", bool(task.seam_audit), list(task.seam_audit.keys()))
        check("回写证据路径", bool(task.seam_audit.get("evidence_path")),
              task.seam_audit.get("evidence_path"))

        evidence_path = Path(task.seam_audit["evidence_path"])
        check("证据文件已落盘", evidence_path.is_file(), str(evidence_path))
        check("证据落在隔离审计目录 seam_evidence 下",
              evidence_path.parent == AUDIT_DIR / "seam_evidence",
              str(evidence_path.parent))

        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        check("证据 JSON 可解析", isinstance(evidence, dict))
        check("证据分级 ok", evidence.get("status") == "ok", evidence.get("status"))
        check("绑定 task_id", evidence.get("task_id") == task.label, evidence.get("task_id"))
        check("绑定 label", evidence.get("label") == task.label, evidence.get("label"))
        check("绑定 output", evidence.get("output") == str(merged), evidence.get("output"))
        check("证据内含自指 evidence_path", evidence.get("evidence_path") == str(evidence_path))
        check("时长对齐透出", evidence.get("duration_aligned") is True,
              evidence.get("duration_delta"))
        check("接缝条目数=1", len(evidence.get("seams", [])) == 1,
              len(evidence.get("seams", [])))

        # ---------- 2. 持久化闭环 ----------
        print("\n--- 2. 持久化摘要闭环 ---", flush=True)
        record = task_to_dict(task)
        check("落盘记录含 seam_audit 摘要", isinstance(record.get("seam_audit"), dict))
        check("摘要保留证据路径", record["seam_audit"].get("evidence_path") == str(evidence_path))
        check("摘要不含完整接缝明细", "seams" not in record["seam_audit"])

        restored = task_from_dict(record)
        check("还原任务不崩", restored is not None)
        if restored is not None:
            check("还原后证据路径保留",
                  restored.seam_audit.get("evidence_path") == str(evidence_path),
                  restored.seam_audit.get("evidence_path"))
            check("还原后状态保留", restored.status == task.status, restored.status)

        # 老记录无 seam_audit 键 → 空字典，不崩
        legacy = {k: v for k, v in record.items() if k != "seam_audit"}
        legacy_task = task_from_dict(legacy)
        check("老记录无 seam_audit 键按空字典恢复",
              legacy_task is not None and legacy_task.seam_audit == {},
              type(legacy_task.seam_audit).__name__)

        # ---------- 3. 单段 / 空素材不崩 ----------
        print("\n--- 3. 边界容错 ---", flush=True)
        single = blank_task([str(src_a)], str(work / "single.mp4"))
        single.infos = [infos[0]]
        single_audit = app._run_seam_audit(single, str(work / "single.mp4"), [infos[0]])
        check("单段抽检不崩且落证据", bool(single_audit.get("evidence_path")),
              single_audit.get("status"))
        check("单段证据文件存在", Path(single_audit["evidence_path"]).is_file())

        empty = blank_task([str(src_a)], str(work / "empty.mp4"))
        empty_audit = app._run_seam_audit(empty, str(work / "empty.mp4"), [])
        check("空素材抽检不崩", isinstance(empty_audit, dict))

        root.update()
    finally:
        root.destroy()

    print("\n" + "=" * 66)
    if evidence_path is not None:
        print(f"真实合并产出的审计 JSON：{evidence_path}")
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
