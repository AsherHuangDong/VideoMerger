# -*- coding: utf-8 -*-
"""第八轮：无头布局边界复核 + 异常文案纯函数断言。

布局（不抢桌面、withdraw 建窗）：
- 1.0 / 1.25 / 1.5 三档 Tk scaling 各建一次主窗，遍历全部已映射控件，
  断言每个控件右/下边缘不超出主窗客户区；越界清单 0 条为通过。
- 覆盖主窗、队列区、历史页所在主容器；未映射（尺寸 <=1）的惰性控件跳过。

文案（纯函数，无界面依赖）：
- build_error_text 四类：FFmpeg 缺失 / 素材损坏 / 自检失败 / 输出盘满，
  各断言关键短语与具体补充信息落进文案。
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 队列持久化隔离：不碰真实 tasks.json
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_layout_{os.getpid()}.json")

import video_merger as vm  # noqa: E402
from merger.utils import (  # noqa: E402
    build_error_text,
    ERR_FFMPEG_MISSING, ERR_SOURCE_BROKEN, ERR_VERIFY_FAILED, ERR_DISK_FULL,
)

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: None
    vm.messagebox.askyesno = lambda *a, **k: True
    # 隔离配置落盘：走完退出/取消 after 路径，但不写真实 config.json
    vm.save_config = lambda *a, **k: None


def _walk(w: tk.Widget):
    yield w
    for child in w.winfo_children():
        yield from _walk(child)


def layout_violations(root: tk.Tk) -> list[tuple]:
    """返回越界控件清单：(类别, 路径, 右边缘, 下边缘, 窗宽, 窗高)。"""
    root.update_idletasks()
    root.update()
    W, H = root.winfo_width(), root.winfo_height()
    rx, ry = root.winfo_rootx(), root.winfo_rooty()
    bad: list[tuple] = []
    for w in _walk(root):
        try:
            if not w.winfo_exists():
                continue
            ww, hh = w.winfo_width(), w.winfo_height()
            # 未映射 / 惰性控件尺寸 <=1，跳过，不参与越界判定
            if ww <= 1 or hh <= 1:
                continue
            x = w.winfo_rootx() - rx
            y = w.winfo_rooty() - ry
            if x + ww > W + 1 or y + hh > H + 1:
                bad.append((w.winfo_class(), w.winfo_pathname(w),
                            x + ww, y + hh, W, H))
        except tk.TclError:
            continue
    return bad


def test_layout_bounds() -> None:
    print("\n--- 布局边界：1.0 / 1.25 / 1.5 三档 ---", flush=True)
    for scale in (1.0, 1.25, 1.5):
        root = tk.Tk()
        root.withdraw()
        if scale != 1.0:
            root.tk.call("tk", "scaling", scale)
        app = vm.VideoMergerApp(root)
        bad = layout_violations(root)
        check(f"scale={scale} 越界 0 条", len(bad) == 0,
              f"bad={len(bad)}" + (f" 首条={bad[0]}" if bad else ""))
        # 走真实关窗路径：取消挂起 after，on_close 内部已销毁 root
        app.on_close()


def test_error_texts() -> None:
    print("\n--- 异常文案纯函数：四类 ---", flush=True)

    t_ffmpeg = build_error_text(ERR_FFMPEG_MISSING)
    check("FFmpeg 缺失含关键词", "找不到 FFmpeg" in t_ffmpeg and "ffmpeg.exe" in t_ffmpeg,
          t_ffmpeg)

    t_broken = build_error_text(ERR_SOURCE_BROKEN, "第 03 集.mp4：无法解码")
    check("素材损坏含关键词与文件名",
          "素材无法读取" in t_broken and "第 03 集.mp4" in t_broken, t_broken)

    t_verify = build_error_text(ERR_VERIFY_FAILED, "输出时长 8.00s 与预期 2.00s 不符")
    check("自检失败含关键词与详情",
          "自检未通过" in t_verify and "8.00s" in t_verify, t_verify)

    t_disk = build_error_text(ERR_DISK_FULL,
                              "目标盘空间不足：约需 1.2 GB，当前仅剩 0.3 GB。请更换输出目录或清理空间。")
    check("盘满含关键词与处置提示",
          "空间不足" in t_disk and "更换输出目录" in t_disk, t_disk)

    t_disk_empty = build_error_text(ERR_DISK_FULL)
    check("盘满兜底文案可用", "空间不足" in t_disk_empty and "更换输出目录" in t_disk_empty,
          t_disk_empty)


def main() -> int:
    stub_dialogs()
    test_layout_bounds()
    test_error_texts()
    print("\n" + "=" * 66)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
