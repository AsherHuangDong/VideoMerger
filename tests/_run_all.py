# -*- coding: utf-8 -*-
"""按顺序跑全部测试文件，只把每个的结尾几行汇总下来。"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PY = sys.executable
DIR = Path(__file__).resolve().parent.parent

# 统一隔离审计目录：删源决策 JSONL 与接缝抽检证据都落到临时目录，
# 不往工程根写本地运行数据；子进程继承父进程环境变量。
_audit_tmp = Path(tempfile.mkdtemp(prefix="vm_all_audit_"))
os.environ.setdefault("VIDEOMERGER_AUDIT", str(_audit_tmp / "delete_audit.jsonl"))
FILES = [
    "test_trim.py", "test_unify_canvas.py", "test_seam_timeline.py",
    "test_concat_duration.py",
    "test_verify_decode.py",
    "test_error_logging.py",
    "test_command_logging.py",
    "test_boundary_matrix.py",
    "test_canvas_ratio.py", "test_fps_timescale.py",
    "test_range_merge.py", "test_single_file.py", "test_replace.py",
    "test_queue_features.py", "test_history_output_ui.py", "test_history_filter.py",
    "test_history_reason.py", "test_history_empty_state.py",
    "test_check_indicator.py",
    "test_list_editing.py",
    "test_left_queue_dedup.py", "test_task_order.py", "test_cut_accuracy.py", "test_vfr_duration.py",
    "test_folder_filter.py", "test_probe_gate.py", "test_probe_speed.py",
    "test_pause_process.py", "test_cancel_cleanup.py", "test_stability_reload.py", "test_naming_gui.py",
    "test_naming_e2e.py", "test_series_name.py", "test_name_template.py",
    "test_name_preview.py",
    "test_regularize_export.py", "test_p1_features.py", "test_crop_task_queue.py",
    "test_config_normalize.py", "test_seam_review.py", "test_drift_report.py",
    "test_source_review.py", "test_presets.py", "test_resume_plan.py",
    "test_history_reprocess.py", "test_intro_outro.py", "test_metadata.py",
    "test_encode_modes.py", "test_gif_export.py", "test_mux_tracks.py", "test_timeline.py",
    "test_verify_output.py", "test_cut_detect.py", "test_waveform.py",
    "test_compat_tags.py", "test_delete_policy.py", "test_audit_export.py",
    "test_audit_real_delete.py", "test_round7_robustness.py",
    "test_layout_bounds.py",
    "test_round9_retry.py",
    "test_round10_e2e.py",
    "test_round11_release.py",
    "test_round12_seam_edit.py",
    "test_round13_seam_link.py",
    "test_round14_seam_perf.py",
    "test_round15_hevc_unify.py",
]
log = DIR / "tests" / "_all_tests.log"
lines = []

# 静态门禁先行：源码编译/解析不过就不必跑功能用例。
static = subprocess.run([PY, str(DIR / "tests" / "_static_check.py")],
                         capture_output=True, text=True, errors="replace", cwd=str(DIR))
static_out = (static.stdout or "") + (static.stderr or "")
lines.append(f"===== _static_check.py rc={static.returncode}\n{static_out.strip()}")
if static.returncode != 0:
    log.write_text("\n\n".join(lines), encoding="utf-8")
    print("静态门禁未通过，终止回归")
    sys.exit(1)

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
