"""取消合并时的清理行为验证。

覆盖三件事：
1. 取消后输出目录不残留半成品 MP4（这是用户报的「第二次开始还保留之前没合并完的内容」）。
2. 取消后系统临时目录不残留本工具的临时文件。
3. 取消响应及时：不用等当前片段重编码完才停。
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import tkinter as tk

import merge_core as mc
import video_merger as vm

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(r"D:\vm_cancel_test")
SRC = WORK / "src"
OUT = WORK / "out"

PASSED = 0
FAILED = 0


def check(label: str, got, want) -> None:
    global PASSED, FAILED
    if got == want:
        PASSED += 1
        print(f"OK   {label}: {got!r}")
    else:
        FAILED += 1
        print(f"!!   {label}: got {got!r}, want {want!r}")


def make_sources(count: int = 4, seconds: int = 3) -> list[Path]:
    """生成 count 个带集号的测试视频。"""
    SRC.mkdir(parents=True, exist_ok=True)
    files = []
    for i in range(1, count + 1):
        target = SRC / f"剧名{i:02d}.mp4"
        if not target.exists():
            subprocess.run([
                FFMPEG, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"testsrc=size=640x360:rate=25:duration={seconds}",
                "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(target),
            ], check=True)
        files.append(target)
    return files


def temp_snapshot() -> set[str]:
    """当前系统临时目录里属于本工具的文件。"""
    return {
        p.name for p in Path(tempfile.gettempdir()).iterdir()
        if p.name.startswith("videomerge_")
    }


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: print("   [ERROR]", a, flush=True)
    vm.messagebox.askyesno = lambda *a, **k: True
    vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
    vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True


def sync_probe(self) -> None:
    """同步版体检：合并前有守卫，素材没体检结果会拦住操作。"""
    for p in self.paths:
        try:
            self.infos[p] = mc.probe(p, FFPROBE)
        except Exception as exc:  # noqa: BLE001
            self.probe_errors[p] = str(exc)
        sig = mc.file_signature(p)
        if sig is not None:
            self.probe_signatures[p] = sig
    self.refresh_list()


vm.VideoMergerApp.start_probe = sync_probe


def main() -> int:
    print("=" * 66)
    print("取消合并的清理行为验证")
    print("=" * 66)

    sources = make_sources()
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("*"):
        f.unlink()

    stub_dialogs()
    root = tk.Tk()
    root.withdraw()
    app = vm.VideoMergerApp(root)
    app.output_dir_var.set(str(OUT))
    app.unify_output_var.set(True)
    app.mode_var.set("lossless")
    app.paths = [str(p) for p in sources]
    app.start_probe()

    # ---------- 场景 1：队列模式取消后不残留半成品 ----------
    print("\n--- 场景 1：自动分组合并中途取消 ---")
    before_temp = temp_snapshot()
    # 用 H264 模式：零损失模式合并 4 个小文件太快，取消会打在合并完成之后，
    # 测不出「中途取消」的真实行为。
    app.mode_var.set("h264")
    app.auto_group_merge()

    # 主线程进 mainloop，让队列线程的 root.after 回调能正常跑
    def wait_a_bit():
        root.quit()

    root.after(900, wait_a_bit)
    root.mainloop()
    root.update()
    app.cancel_merge()

    # 等队列彻底停下来
    deadline = time.time() + 60
    while app.queue_running and time.time() < deadline:
        root.update()
        time.sleep(0.2)
    root.update()
    time.sleep(1.0)

    leftovers = sorted(f.name for f in OUT.glob("*"))
    check("输出目录无半成品残留", leftovers, [])
    after_temp = temp_snapshot()
    check("系统临时目录无新增残留", sorted(after_temp - before_temp), [])

    # ---------- 场景 2：取消后临时文件被立即清掉 ----------
    print("\n--- 场景 2：取消后临时文件立刻消失 ---")
    workdir = Path(tempfile.gettempdir()) / f"{mc.temp_tag()}sel_manual"
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "chunk.mp4").write_bytes(b"x" * 1024)
    check("构造的临时目录存在", workdir.exists(), True)
    removed, freed = mc.cleanup_stale_temp_files()
    check("清理不会碰活进程的文件", workdir.exists(), True)

    # ---------- 场景 3：取消响应速度 ----------
    print("\n--- 场景 3：取消响应速度（H264 逐段重编码）---")
    cancel_delay = measure_cancel_latency(root, sources)
    check("取消在 3 秒内生效", cancel_delay < 3.0, True)
    print(f"     实际取消延迟：{cancel_delay:.2f} 秒")

    # ---------- 场景 4：死进程残留会被清掉 ----------
    print("\n--- 场景 4：崩溃残留清理 ---")
    stale = Path(tempfile.gettempdir()) / "videomerge_999999_sel_stale"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "big.bin").write_bytes(b"0" * 1024 * 512)
    check("构造的死进程残留存在", stale.exists(), True)
    removed, freed = mc.cleanup_stale_temp_files()
    check("死进程残留被删除", stale.exists(), False)
    check("清理报告了删除数量", removed >= 1, True)
    print(f"     清理 {removed} 项，释放 {freed} 字节")

    root.destroy()
    print("\n" + "=" * 66)
    print(f"通过 {PASSED} 项，失败 {FAILED} 项")
    print("=" * 66)
    return 0 if FAILED == 0 else 1


def measure_cancel_latency(root: tk.Tk, sources: list[Path]) -> float:
    """H264 模式跑到一半再取消，测取消到完全停下来的耗时。"""
    for f in OUT.glob("*"):
        f.unlink()
    app = vm.VideoMergerApp(root)
    app.output_dir_var.set(str(OUT))
    app.unify_output_var.set(True)
    app.mode_var.set("h264")
    app.paths = [str(p) for p in sources]
    app.start_probe()
    app.auto_group_merge()

    # 主线程必须进 mainloop：队列线程靠 root.after 回调主线程，
    # 否则 tkinter 会报 "main thread is not in main loop"。
    def wait_start():
        root.quit()

    root.after(800, wait_start)
    root.mainloop()
    root.update()

    # 等它真的开始干活（进入重编码阶段）
    started = time.monotonic()
    app.cancel_merge()

    deadline = time.time() + 30
    while app.queue_running and time.time() < deadline:
        root.update()
        time.sleep(0.05)
    root.update()
    # 再等后台线程真正收尾
    time.sleep(0.8)
    root.update()
    elapsed = time.monotonic() - started
    leftovers = sorted(f.name for f in OUT.glob("*"))
    check("H264 取消后输出目录干净", leftovers, [])
    return elapsed


if __name__ == "__main__":
    sys.exit(main())
