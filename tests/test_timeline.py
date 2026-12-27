# -*- coding: utf-8 -*-
"""缩略图时间线：取帧时刻均分规划。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import merge_core as mc  # noqa: E402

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


marks = mc.plan_timeline_marks(10.0, count=10)
check("均分 10 段出 10 个时刻", len(marks) == 10, marks)
check("首段中点 0.5", abs(marks[0] - 0.5) < 1e-6, marks)
check("末段中点 9.5", abs(marks[-1] - 9.5) < 1e-6, marks)
check("时刻等差 1.0", all(abs((marks[i+1]-marks[i]) - 1.0) < 1e-6 for i in range(9)), marks)
check("全部落在 (0, 10]", all(0 < t <= 10.0 for t in marks), marks)

# count=1 取中点
one = mc.plan_timeline_marks(10.0, count=1)
check("单帧取中点", one == [5.0], one)

# 时长未知 → 空
check("零时长返回空", mc.plan_timeline_marks(0.0) == [], mc.plan_timeline_marks(0.0))
check("负时长返回空", mc.plan_timeline_marks(-3.0) == [], mc.plan_timeline_marks(-3.0))

# 越界收敛：短时长下末点不超界
short = mc.plan_timeline_marks(2.0, count=5)
check("短时长末点不越界", all(0 < t <= 2.0 for t in short), short)
check("短时长段数仍为 5", len(short) == 5, short)

# count 非法值兜底
check("count 非法兜底为 1", len(mc.plan_timeline_marks(8.0, count=0)) == 1,
      mc.plan_timeline_marks(8.0, count=0))

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
