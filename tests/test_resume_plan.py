# -*- coding: utf-8 -*-
"""裁剪计划续做：已成功段保留，失败/缺失段回退待执行。"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from merge_core import resume_clip_plan  # noqa: E402

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


work = Path(tempfile.mkdtemp(prefix="vm_resume_"))
alive = str(work / "alive.mp4")
Path(alive).write_bytes(b"x")
missing = str(work / "missing.mp4")

plan = [
    {"out_path": alive, "status": "done"},    # 产物在：保留
    {"out_path": missing, "status": "done"},  # 产物缺：回退
    {"out_path": str(work / "failed.mp4"), "status": "failed"},
    {"out_path": str(work / "pending.mp4"), "status": "ok"},
]
report = resume_clip_plan(plan)

check("保留段数", report["kept"] == 1, report)
check("缺失段数", report["missing"] == 1, report)
check("待重跑段数", report["retried"] == 3, report)
check("存在的 done 保留", plan[0]["status"] == "done")
check("缺失 done 回退 ok", plan[1]["status"] == "ok")
check("failed 回退 ok", plan[2]["status"] == "ok")
check("原 ok 保持", plan[3]["status"] == "ok")

# 全已完成且产物都在：全部保留，不重跑
plan2 = [{"out_path": alive, "status": "done"}, {"out_path": alive, "status": "done"}]
rep2 = resume_clip_plan(plan2)
check("全保留时不重跑", rep2["kept"] == 2 and rep2["retried"] == 0, rep2)

# 空计划
rep3 = resume_clip_plan([])
check("空计划归零", rep3 == {"retried": 0, "kept": 0, "missing": 0}, rep3)

# 无 out_path 的 done 视为缺失，回退重跑
plan3 = [{"out_path": "", "status": "done"}]
rep4 = resume_clip_plan(plan3)
check("无产物路径的 done 回退", rep4["missing"] == 1 and plan3[0]["status"] == "ok", rep4)

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
