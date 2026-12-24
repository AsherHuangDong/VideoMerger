# -*- coding: utf-8 -*-
"""按顺序跑全部测试文件，只把每个的结尾几行汇总下来。"""
import subprocess
import sys
from pathlib import Path

PY = sys.executable
DIR = Path(r"D:\tools\VideoMerger")
FILES = [
    "test_trim.py", "test_unify_canvas.py", "test_seam_timeline.py",
    "test_concat_duration.py",
    "test_canvas_ratio.py", "test_fps_timescale.py",
    "test_range_merge.py", "test_single_file.py", "test_replace.py",
    "test_queue_features.py", "test_history_output_ui.py", "test_history_filter.py",
    "test_history_reason.py",
    "test_list_editing.py",
    "test_left_queue_dedup.py", "test_task_order.py", "test_cut_accuracy.py", "test_vfr_duration.py",
    "test_folder_filter.py", "test_probe_gate.py", "test_probe_speed.py",
    "test_pause_process.py", "test_cancel_cleanup.py", "test_stability_reload.py", "test_naming_gui.py",
    "test_naming_e2e.py", "test_series_name.py", "test_name_template.py",
    "test_name_preview.py",
    "test_regularize_export.py", "test_p1_features.py", "test_crop_task_queue.py",
]
log = DIR / "tests" / "_all_tests.log"
lines = []
for name in FILES:
    path = DIR / "tests" / name
    if not path.exists():
        lines.append(f"===== {name} 缺少文件")
        continue
    proc = subprocess.run([PY, str(path)], capture_output=True, text=True,
                          errors="replace", cwd=str(DIR))
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join([ln for ln in out.strip().splitlines() if ln.strip()][-6:])
    lines.append(f"===== {name} rc={proc.returncode}\n{tail}")
    log.write_text("\n\n".join(lines), encoding="utf-8")
lines.append("ALL DONE")
log.write_text("\n\n".join(lines), encoding="utf-8")
print("done")
