# -*- coding: utf-8 -*-
"""回归测试：异常留栈工具 record_exception 完整落盘 traceback。

背景：宽兜底若只存 str(exc)，排查时只剩一句消息、定位不到堆栈。这里验证：
1. 捕获的异常能写出带时间戳/PID 的日志文件；
2. 日志包含异常类型、消息和完整 traceback 帧；
3. 落盘路径在系统临时目录的错误日志子目录下。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_errlog_{os.getpid()}.json")

import merge_core as mc  # noqa: E402

OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


log_path = ""
try:
    raise ValueError("boom-123-marker")
except ValueError as exc:
    log_path = mc.record_exception(exc, "单元测试上下文")

check("返回了日志路径", bool(log_path), log_path)
p = Path(log_path) if log_path else None
check("日志文件存在", p is not None and p.is_file())
check("日志位于错误日志目录",
      p is not None and p.parent == mc.error_log_dir())

if p and p.is_file():
    body = p.read_text(encoding="utf-8", errors="replace")
    check("日志含异常类型名", "ValueError" in body)
    check("日志含消息标记", "boom-123-marker" in body)
    check("日志含完整 traceback 帧", "Traceback" in body and 'File "' in body)
    check("日志含上下文", "单元测试上下文" in body)
    # 测试产物清理，不污染错误日志目录
    p.unlink(missing_ok=True)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
