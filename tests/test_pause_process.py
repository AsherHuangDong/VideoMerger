# -*- coding: utf-8 -*-
"""验证「暂停」是真的挂起 FFmpeg 进程，而不是只停界面。

判据用 CPU 时间：运行中 CPU 时间持续增长，挂起后必须停止增长，
恢复后重新增长。临时文件大小靠不住 —— mp4 封装有缓冲，看大小会误判。
"""
import ctypes
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG  # noqa: E402

import merge_core as mc  # noqa: E402


OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


class FILETIME(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


K32 = ctypes.WinDLL("kernel32", use_last_error=True)


def cpu_seconds(pid):
    handle = K32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        a, b, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not K32.GetProcessTimes(ctypes.c_void_p(handle), ctypes.byref(a),
                                   ctypes.byref(b), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        total = ((kernel.high << 32) | kernel.low) + ((user.high << 32) | user.low)
        return total / 1e7
    finally:
        K32.CloseHandle(ctypes.c_void_p(handle))


out = Path(tempfile.mkdtemp(prefix="vm_pause_")) / "check.mp4"
cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi",
       "-i", "testsrc=size=1280x720:rate=30:duration=60", "-c:v", "libx264",
       "-preset", "veryslow", "-pix_fmt", "yuv420p", str(out)]
proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, creationflags=mc.no_window_flags())
try:
    time.sleep(2.5)
    c0 = cpu_seconds(proc.pid)
    time.sleep(1.5)
    c1 = cpu_seconds(proc.pid)
    check("正常运行：CPU 时间在增长", (c1 - c0) > 0.5, True)

    check("挂起调用成功", mc.set_process_paused(proc.pid, True), True)
    p0 = cpu_seconds(proc.pid)
    time.sleep(2.0)
    p1 = cpu_seconds(proc.pid)
    check("挂起后 CPU 时间不再增长", round(p1 - p0, 2), 0.0)
    check("挂起后进程仍在运行（没被杀掉）", proc.poll(), None)

    check("恢复调用成功", mc.set_process_paused(proc.pid, False), True)
    r0 = cpu_seconds(proc.pid)
    time.sleep(1.5)
    r1 = cpu_seconds(proc.pid)
    check("恢复后 CPU 时间继续增长", (r1 - r0) > 0.3, True)
finally:
    proc.kill()
    proc.wait()

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for name in FAILS:
    print("  FAILED:", name)
sys.exit(1 if FAILS else 0)