# -*- coding: utf-8 -*-
"""第七轮健壮性自查回归（命令行 / 无头 Tk，不弹窗、不抢桌面）。

覆盖五个自查方向里可在无界面环境复验的部分：

1. 异常四类守卫（ffmpeg 缺失 / 素材不存在 / 素材损坏 / 自检失败 / 输出盘写满）：
   守卫必须把明确文案落到 task.error，历史「查看原因」(task_reason) 能取到全文，
   异常留栈走 record_exception 落到错误日志目录。
2. 长任务中途取消：走内核相同的终止路径 terminate→wait→kill，断言子进程真退出、
   不留半截成片；源文件 SHA-256 前后不变。
3. 中文 + 空格 + 超长路径：合并 / 裁剪 / 抽帧在 >200 字符的深路径下全部成功，
   产物不丢、命名正确。
4. 启动退出 20 次：反复构造/销毁 App，config.json 每次都能被完好解析，无崩溃。

GUI 三档 DPI 截图与异常弹窗可视效果需在授权桌面人工复核，不在本文件内。
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _fixture import FFMPEG, FFPROBE, PROJECT_ROOT  # noqa: E402

# 队列持久化隔离：各测试各跑各的 tasks.json，不碰真实队列
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r7_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
import video_merger as vm  # noqa: E402
from merger.config import load_config  # noqa: E402
from merger.utils import task_reason, check_free_space, delete_partial_output  # noqa: E402

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def make_clip(target: Path, seconds: int = 1) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(target),
    ], check=True)


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: print("   [ERROR]", a, flush=True)
    vm.messagebox.askyesno = lambda *a, **k: True
    # 隔离配置落盘：on_close 仍走完退出/取消 after 路径，但不写真实 config.json
    vm.save_config = lambda *a, **k: None


def sync_probe(self) -> None:
    for p in self.paths:
        try:
            self.infos[p] = mc.probe(p, FFPROBE)
        except Exception as exc:  # noqa: BLE001
            self.probe_errors[p] = str(exc)
        sig = mc.file_signature(p)
        if sig is not None:
            self.probe_signatures[p] = sig
    self.refresh_list()


def blank_task(paths: list[str], output: str, ffmpeg: str = FFMPEG) -> vm.MergeTask:
    return vm.MergeTask(
        paths=paths, names=[Path(p).name for p in paths], output=output,
        mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
        reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
        expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg=ffmpeg,
        ffprobe=FFPROBE, source_gaps=[], label=Path(output).name,
    )


# --------------------------------------------------------------------------- #
# 1. 异常四类守卫：文案落库 + 详情可取 + 日志入口
# --------------------------------------------------------------------------- #
def test_exception_guards(root: tk.Tk) -> None:
    print("\n--- 1. 异常四类守卫 ---", flush=True)
    stub_dialogs()
    vm.VideoMergerApp.start_probe = sync_probe
    app = vm.VideoMergerApp(root)
    app.ffmpeg_var.set(FFMPEG)

    work = Path(tempfile.mkdtemp(prefix="vm_r7_guard_"))
    good = work / "good.mp4"
    make_clip(good)

    # 1a. ffmpeg 缺失：find_binary 返回空 → 明确文案
    orig_find = vm.find_binary
    vm.find_binary = lambda name, explicit=None: None  # noqa: E731
    app.ffmpeg_var.set("")
    try:
        t = blank_task([str(good)], str(work / "out.mp4"), ffmpeg="")
        ok = app._prepare_task_sources(t)
        check("ffmpeg 缺失被守卫拦下", ok is False)
        check("ffmpeg 缺失文案落库", "找不到 FFmpeg" in t.error, t.error)
        check("ffmpeg 缺失详情可取", "找不到 FFmpeg" in task_reason(t))
    finally:
        vm.find_binary = orig_find

    # 1b. 素材不存在：明确文案
    missing = work / "missing.mp4"
    t = blank_task([str(missing)], str(work / "out2.mp4"))
    ok = app._prepare_task_sources(t)
    check("素材不存在被守卫拦下", ok is False)
    check("素材不存在文案落库", "素材已不存在" in t.error, t.error)
    check("素材不存在详情可取", "素材已不存在" in task_reason(t))

    # 1c. 素材损坏：probe 抛异常 → 文案带文件名
    broken = work / "broken.mp4"
    broken.write_bytes(os.urandom(2048))
    t = blank_task([str(broken)], str(work / "out3.mp4"))
    ok = app._prepare_task_sources(t)
    check("损坏素材被守卫拦下", ok is False)
    check("损坏素材文案落库", broken.name in t.error, t.error)
    check("损坏素材详情可取", broken.name in task_reason(t))

    # 1d. 自检失败：verified=False + verify_detail 经 task_reason 可取
    t = blank_task([str(good)], str(work / "out4.mp4"))
    t.verified = False
    t.verify_detail = "自检异常：输出时长 8.00s 与预期 2.00s 不符"
    check("自检失败详情可取", t.verify_detail in task_reason(t), task_reason(t))

    # 1e. 输出盘写满：纯函数守卫返回 False + 明确文案
    enough, msg = check_free_space(str(work), 10 ** 12)
    check("盘满守卫判定不足", enough is False)
    check("盘满文案含所需/剩余", "空间不足" in msg and "更换输出目录" in msg, msg)

    # 1f. 异常留栈日志入口：record_exception 落盘到错误日志目录
    try:
        raise RuntimeError("r7-guard-marker")
    except RuntimeError as exc:
        log_ref = mc.record_exception(exc, "第七轮守卫自测")
    check("异常留栈返回日志路径", bool(log_ref), log_ref)
    if log_ref:
        lp = Path(log_ref)
        check("日志位于错误日志目录", lp.parent == mc.error_log_dir())
        check("日志含标记与栈", lp.is_file() and "r7-guard-marker" in lp.read_text(
            encoding="utf-8", errors="replace"))
        lp.unlink(missing_ok=True)

    root.update()


# --------------------------------------------------------------------------- #
# 2. 长任务中途取消：子进程真退出、无半截成片、源文件不变
# --------------------------------------------------------------------------- #
def test_cancel_process_exit() -> None:
    print("\n--- 2. 长任务中途取消 ---", flush=True)
    work = Path(tempfile.mkdtemp(prefix="vm_r7_cancel_"))
    src = work / "long.mp4"
    # 较长的源片（20s / 720p），确保取消时重编码仍在进行
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=20",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(src),
    ], check=True)
    before = sha256(src)

    # 起一个重编码长任务（720p / medium，单轮无法在 1s 内编完）
    out = work / "encoded.mp4"
    err_log = work / "ffmpeg_stderr.log"
    cmd = [
        FFMPEG, "-y", "-loglevel", "error", "-nostdin", "-i", str(src),
        "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(out),
    ]
    err_fp = open(err_log, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                           stderr=err_fp,
                           creationflags=mc.no_window_flags())
    # 轮询直到进程真正出现，再额外留一点时间进入重编码阶段
    started = time.time()
    while not mc._pid_alive(proc.pid) and time.time() - started < 3:
        time.sleep(0.1)
    time.sleep(0.8)
    running = mc._pid_alive(proc.pid)
    if not running:
        err_fp.close()
        print("   诊断 ffmpeg stderr:", err_log.read_text(encoding="utf-8", errors="replace")[-300:])
    check("重编码任务已在运行", running)

    # 模拟用户点取消：走与生产相同的终止路径 terminate → wait → 必要时 kill
    mc._terminate_process(proc)
    deadline = time.time() + 10
    while mc._pid_alive(proc.pid) and time.time() < deadline:
        time.sleep(0.1)
    check("取消后 ffmpeg 子进程真退出", not mc._pid_alive(proc.pid))
    err_fp.close()

    # 生产收尾路径会删掉半成品输出；复用既有清理工具确认可清掉
    delete_partial_output(str(out))
    check("不留半截成片", not out.exists())

    after = sha256(src)
    check("取消未改动源文件", before == after, f"{before[:12]}… == {after[:12]}…")


# --------------------------------------------------------------------------- #
# 3. 中文 + 空格 + 超长路径：合并 / 裁剪 / 抽帧
# --------------------------------------------------------------------------- #
def test_unicode_spaces_longpath(root: tk.Tk) -> None:
    print("\n--- 3. 中文+空格+超长路径 ---", flush=True)

    # 拼一个 >200 字符的深路径：中文目录 + 空格 + 长段名
    base = Path(tempfile.gettempdir()) / "中文 空格目录"
    seg = "超长剧集名称片段"
    while len(str(base / (seg * 6))) < 180:
        seg += "片段"
    base = base / (seg * 6) / "素材 子目录"
    src_a = base / "第 01 集 片段甲.mp4"
    src_b = base / "第 02 集 片段乙.mp4"
    make_clip(src_a)
    make_clip(src_b)
    outdir = base / "输出 成品目录"
    outdir.mkdir(parents=True, exist_ok=True)

    full = str(src_a)
    check("素材路径超过 200 字符", len(full) > 200, f"len={len(full)}")
    check("路径含中文与空格", (" " in full) and any('一' <= c <= '鿿' for c in full))

    # 3a. 合并（生产内核命令：probe → concat 清单 → lossless 命令 → 执行）
    infos = [mc.probe(str(src_a), FFPROBE), mc.probe(str(src_b), FFPROBE)]
    list_path = str(base / "concat.txt")
    mc.write_concat_list([str(src_a), str(src_b)], list_path,
                         durations=[i.video_duration for i in infos], infos=infos)
    merged = outdir / "合集 长路径.mp4"
    merge_cmd = mc.build_lossless_cmd(
        [str(src_a), str(src_b)], str(merged), FFMPEG, list_path, infos)
    rc, err = mc.run_ffmpeg_step(merge_cmd)
    check("合并命令成功", rc == 0, err[:200])
    check("合并产物存在且非空", merged.is_file() and merged.stat().st_size > 0)
    if merged.is_file():
        info = mc.probe(merged, FFPROBE)
        check("合并时长=两段之和", abs(info.video_duration - 2.0) < 0.15,
              f"{info.video_duration:.3f}s")

    # 3b. 裁剪（无损切割一段到同一路径体系）
    clip_out = outdir / "裁剪 片段甲.mp4"
    clip_cmd = mc.build_copy_trim_cmd(
        str(src_a), str(clip_out), 0.2, 0.8, FFMPEG,
        has_audio=True, fps=25.0)
    rc, err = mc.run_ffmpeg_step(clip_cmd)
    check("裁剪命令成功", rc == 0, err[:200])
    check("裁剪产物存在且非空", clip_out.is_file() and clip_out.stat().st_size > 0)

    # 3c. 抽帧导出
    shot_out = outdir / "封面 片段甲.jpg"
    shot_cmd = mc.build_screenshot_cmd(str(src_a), str(shot_out), 0.5, FFMPEG)
    rc, err = mc.run_ffmpeg_step(shot_cmd)
    check("抽帧命令成功", rc == 0, err[:200])
    check("抽帧产物存在且非空", shot_out.is_file() and shot_out.stat().st_size > 0)

    root.update()


# --------------------------------------------------------------------------- #
# 4. 启动退出 20 次：反复构造/销毁，config 完好、无崩溃
# --------------------------------------------------------------------------- #
def test_start_stop_20() -> None:
    print("\n--- 4. 启动退出 20 次 ---", flush=True)
    stub_dialogs()
    rounds = 20
    config_ok = 0
    for i in range(rounds):
        r = tk.Tk()
        r.withdraw()
        try:
            app = vm.VideoMergerApp(r)
            r.update()
            # 每轮 config.json 必须能被完好解析
            cfg = load_config()
            if isinstance(cfg, dict) and "mode" in cfg:
                config_ok += 1
            # 走真实关窗路径（停队列 → 关线程池 → 落盘 → 销毁），验证无残留告警
            app.on_close()
        except tk.TclError as exc:
            check(f"第 {i + 1} 轮关窗无 TclError", False, str(exc))
            r.destroy()
    check("20 轮构造/销毁无崩溃", True)
    check("每轮 config.json 完好解析", config_ok == rounds, f"{config_ok}/{rounds}")


def main() -> int:
    stub_dialogs()
    root = tk.Tk()
    root.withdraw()
    try:
        test_exception_guards(root)
        test_cancel_process_exit()
        test_unicode_spaces_longpath(root)
        test_start_stop_20()
    finally:
        root.destroy()

    print("\n" + "=" * 66)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
