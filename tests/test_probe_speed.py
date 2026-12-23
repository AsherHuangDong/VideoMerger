"""探测速度优化回归测试。

覆盖：
- 坏文件（没有 moov）不再被反复重试拖成十几秒
- 体检等待不再空转到 300 秒
- 尾部快速预检能正确区分「完整」和「已截断」
- 完整文件走快速路径，不必逐包读完整个文件
- GUI 层：内容未变化的文件沿用上次结果，不重复探测
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import merge_core as mc  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

PASS = 0
FAIL = 0


def check(label: str, ok: bool, extra: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"OK   {label}" + (f"  {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"FAIL {label}  {extra}")


def make_sample(path: Path, seconds: int = 3) -> None:
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
        capture_output=True, timeout=180, check=True,
    )


def main() -> int:
    if not (Path(FFMPEG).is_file() and Path(FFPROBE).is_file()):
        print("找不到 ffmpeg/ffprobe，跳过")
        return 0

    work = Path(tempfile.mkdtemp(prefix="vm_probe_speed_"))
    try:
        good = work / "good.mp4"
        make_sample(good)

        # faststart 版（moov 在前），截断后表现为"索引完整但数据不足"
        fast = work / "fast.mp4"
        subprocess.run([FFMPEG, "-y", "-i", str(good), "-c", "copy", "-movflags", "+faststart", str(fast)],
                       capture_output=True, timeout=180, check=True)
        blob = fast.read_bytes()
        (work / "trunc.mp4").write_bytes(blob[: int(len(blob) * 0.5)])

        # 普通 mp4（moov 在尾）截掉尾巴 -> 真的没有 moov
        blob2 = good.read_bytes()
        (work / "nomoov.mp4").write_bytes(blob2[: int(len(blob2) * 0.5)])

        print("=== 坏文件不再被反复重试 ===")
        t0 = time.perf_counter()
        report = mc.check_file_health(str(work / "nomoov.mp4"), FFPROBE)
        elapsed = time.perf_counter() - t0
        check("没有 moov 的文件判定为未写完", report.status == mc.HealthStatus.INCOMPLETE,
              f"-> {report.status} / {report.detail}")
        check("没有 moov 的文件探测 < 3 秒", elapsed < 3.0, f"耗时 {elapsed:.2f} 秒")

        print("\n=== 体检等待不再空转 ===")
        t0 = time.perf_counter()
        report = mc.wait_for_file_ready(str(work / "nomoov.mp4"), FFPROBE, timeout=300.0, interval=2.0)
        elapsed = time.perf_counter() - t0
        check("坏文件的等待 < 15 秒（旧逻辑空转到 300 秒）", elapsed < 15.0, f"耗时 {elapsed:.2f} 秒")
        check("坏文件最终仍报未写完", report.status == mc.HealthStatus.INCOMPLETE,
              f"-> {report.status} / {report.detail}")

        t0 = time.perf_counter()
        report = mc.wait_for_file_ready(str(work / "trunc.mp4"), FFPROBE, timeout=300.0, interval=2.0)
        elapsed = time.perf_counter() - t0
        check("已截断文件 < 15 秒内定性（旧逻辑空转到 300 秒）", elapsed < 15.0, f"耗时 {elapsed:.2f} 秒")
        check("已截断文件被识别为截断", report.status == mc.HealthStatus.TRUNCATED,
              f"-> {report.status} / {report.detail}")

        print("\n=== 尾部快速预检 ===")
        # 尾窗只对足够长的文件有意义，短文件会退回全量统计
        long_sample = work / "long.mp4"
        make_sample(long_sample, seconds=40)
        long_fast = work / "long_fast.mp4"
        subprocess.run([FFMPEG, "-y", "-i", str(long_sample), "-c", "copy", "-movflags", "+faststart", str(long_fast)],
                       capture_output=True, timeout=180, check=True)
        long_blob = long_fast.read_bytes()
        long_trunc = work / "long_trunc.mp4"
        long_trunc.write_bytes(long_blob[: int(len(long_blob) * 0.5)])

        info = mc.probe(str(long_sample), FFPROBE)
        duration = info.video_duration or info.format_duration
        tail = mc.tail_readable(str(long_sample), FFPROBE, duration)
        check("长文件的尾部可读（走快速路径）", tail is True, f"-> {tail}，时长 {duration:.1f}s")

        trunc_info = mc.probe(str(long_trunc), FFPROBE)
        trunc_duration = trunc_info.video_duration or trunc_info.format_duration
        tail = mc.tail_readable(str(long_trunc), FFPROBE, trunc_duration)
        check("长文件被截断时尾部读不到", tail is False, f"-> {tail}")

        short_info = mc.probe(str(good), FFPROBE)
        tail = mc.tail_readable(str(good), FFPROBE, short_info.video_duration or short_info.format_duration)
        check("太短的文件无法用尾窗判断（退回全量）", tail is None, f"-> {tail}")

        print("\n=== 体检结论仍准确 ===")
        t0 = time.perf_counter()
        report = mc.check_file_health(str(good), FFPROBE)
        check("完整文件判定正常", report.status == mc.HealthStatus.OK,
              f"{time.perf_counter() - t0:.2f} 秒 -> {report.status}")
        report = mc.check_file_health(str(work / "trunc.mp4"), FFPROBE)
        check("截断文件判定为已截断", report.status == mc.HealthStatus.TRUNCATED,
              f"-> {report.status} / {report.detail}")
        report = mc.check_file_health(str(work / "trunc.mp4"), FFPROBE, deep=True)
        check("深度体检同样判定为已截断", report.status == mc.HealthStatus.TRUNCATED,
              f"-> {report.status} / {report.detail}")
        report = mc.check_file_health(str(long_trunc), FFPROBE)
        check("长文件截断判定为已截断", report.status == mc.HealthStatus.TRUNCATED,
              f"-> {report.status} / {report.detail}")
        report = mc.check_file_health(str(long_sample), FFPROBE)
        check("长文件完整判定正常", report.status == mc.HealthStatus.OK,
              f"-> {report.status} / {report.detail}")

        print("\n=== GUI：内容未变化则沿用上次结果 ===")
        import tkinter as tk  # noqa: E402
        import video_merger as vm

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
        vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

        root = tk.Tk()
        root.withdraw()
        app = vm.VideoMergerApp(root)
        try:
            app.paths[:] = [str(good)]
            app.start_probe()
            deadline = time.time() + 30
            while time.time() < deadline and not app.infos:
                root.update()
                time.sleep(0.05)
            check("第一次探测拿到结果", app.infos.get(str(good)) is not None)
            check("记录了文件签名", str(good) in app.probe_signatures)

            calls: list[str] = []
            original = mc.probe
            try:
                mc.probe = lambda *a, **k: (calls.append(a[0]), original(*a, **k))[1]
                app.start_probe()
                root.update()
                time.sleep(0.2)
                root.update()
                check("内容未变化时不再重复探测", not calls, f"重复探测 {len(calls)} 次")
            finally:
                mc.probe = original

            calls.clear()
            try:
                mc.probe = lambda *a, **k: (calls.append(a[0]), original(*a, **k))[1]
                app.start_probe(force=True)
                deadline = time.time() + 30
                while time.time() < deadline and len(calls) < 1:
                    root.update()
                    time.sleep(0.05)
                check("强制重新体检会重新探测", len(calls) >= 1, f"探测 {len(calls)} 次")
            finally:
                mc.probe = original
        finally:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
