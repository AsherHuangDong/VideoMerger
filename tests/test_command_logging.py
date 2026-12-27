# -*- coding: utf-8 -*-
"""回归测试：命令行/退出码落日志，以及错误日志过期回收。

覆盖：
1. record_step_failure 把命令行、退出码、stderr 尾部追加进步骤日志；
2. run_merge 的主日志头部写命令行、尾部写退出码；
3. cleanup_stale_temp_files 回收 7 天前的错误/步骤日志，保留当天新日志。
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_cmdlog_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
from merge_core import probe  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_cmdlog_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


def make_clip(path, seconds, color):
    run([FFMPEG, "-y", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", f"color=c={color}:s=640x360:r=25:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)])


# 1. 步骤失败记录落盘
mc.record_step_failure([FFMPEG, "-i", "fake.mp4"], 1, "Invalid NAL unit")
steps = mc.error_log_dir() / f"steps_{os.getpid()}.log"
check("步骤日志已生成", steps.is_file())
if steps.is_file():
    body = steps.read_text(encoding="utf-8", errors="replace")
    check("步骤日志含退出码", "退出码 1" in body)
    check("步骤日志含命令行", "fake.mp4" in body)
    check("步骤日志含 stderr 尾部", "Invalid NAL unit" in body)

# 2. 主合并日志头部命令行、尾部退出码
A = WORK / "a.mp4"
B = WORK / "b.mp4"
make_clip(A, 2.0, "red")
make_clip(B, 2.0, "blue")
infos = [probe(str(A), FFPROBE), probe(str(B), FFPROBE)]
list_path = WORK / "concat.txt"
mc.write_concat_list([str(A), str(B)], str(list_path),
                     [i.video_duration for i in infos], infos=infos)
out = WORK / "merged.mp4"
cmd = mc.build_copy_cmd(str(out), FFMPEG, str(list_path))
log_path = str(WORK / "merge.log")
cancel = threading.Event()
ok, msg = mc.run_merge(cmd, sum(i.video_duration for i in infos), log_path,
                       lambda f, t: None, cancel)
check("合并执行成功", ok, msg)
log_body = Path(log_path).read_text(encoding="utf-8", errors="replace")
check("主日志头部记录命令行", "### 命令行" in log_body and "ffmpeg" in log_body)
check("主日志尾部记录退出码", "### 退出码 0" in log_body)

# 3. 错误日志过期回收：8 天前的删，当天的留
old = mc.error_log_dir() / "error_old_marker.log"
new = mc.error_log_dir() / "error_new_marker.log"
old.write_text("old", encoding="utf-8")
new.write_text("new", encoding="utf-8")
old_ts = time.time() - 8 * 86400
os.utime(old, (old_ts, old_ts))
mc.cleanup_stale_temp_files()
check("7 天前错误日志被回收", not old.exists())
check("当天错误日志保留", new.exists())
new.unlink(missing_ok=True)

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
