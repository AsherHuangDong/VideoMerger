# -*- coding: utf-8 -*-
"""任务队列 / 历史记录都按「最新的在上面」排序。

不启动完整 app（避免写坏用户 config.json）：只用一个带真实 Treeview 的
轻量壳子调用 VideoMergerApp 上的排序与刷新方法。
"""
import os
import sys
import tempfile
import types
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_order_{os.getpid()}.json")
TASKS = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS.exists():
    TASKS.unlink()

import tkinter as tk  # noqa: E402
from tkinter import ttk  # noqa: E402
import video_merger as vm  # noqa: E402

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def task(label, created, status="排队中"):
    return vm.MergeTask(
        paths=[f"D:/x/{label}"], names=[label], output=f"D:/out/{label}",
        mode="lossless", crf=16, preset="medium", use_nvenc=False, base_spec={},
        reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
        expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
        label=label, status=status, created=created,
    )


root = tk.Tk()
root.withdraw()
tree = ttk.Treeview(root, columns=("#", "task", "output", "status", "progress"))
for column in ("#", "task", "output", "status", "progress"):
    tree.heading(column, text=column)

shell = types.SimpleNamespace(tasks=[], task_tree=tree,
                              HISTORY_STATUSES=vm.VideoMergerApp.HISTORY_STATUSES)
shell._is_history = types.MethodType(vm.VideoMergerApp._is_history, shell)
shell._visible_task_indices = types.MethodType(vm.VideoMergerApp._visible_task_indices, shell)
shell._newest_first = types.MethodType(vm.VideoMergerApp._newest_first, shell)
shell._refresh_task_rows = types.MethodType(vm.VideoMergerApp._refresh_task_rows, shell)

print("--- A. 首页：最新入队的排最上面 ---")
shell.tasks = [task("最早.mp4", 100.0), task("中间.mp4", 200.0), task("最新.mp4", 300.0)]
shell._refresh_task_rows()
rows = list(tree.get_children())
check("行 iid 顺序（新→旧）", rows, ["2", "1", "0"])
check("第一行是最新的任务", tree.set("2", "task"), "最新.mp4")
check("最后一行是最早的任务", tree.set("0", "task"), "最早.mp4")
check("序号按显示顺序从 1 开始", [tree.set(i, "#") for i in rows], ["1", "2", "3"])

print("\n--- B. 收工的任务不占首页，但排序规则同样适用 ---")
shell.tasks.insert(1, task("已完成.mp4", 250.0, status="完成"))
shell.tasks.append(task("最后加的.mp4", 400.0))
shell._refresh_task_rows()
rows = list(tree.get_children())
check("跳过历史任务", [tree.set(i, "task") for i in rows],
      ["最后加的.mp4", "最新.mp4", "中间.mp4", "最早.mp4"])
check("仍是新→旧", [tree.set(i, "#") for i in rows], ["1", "2", "3", "4"])

print("\n--- C. 时间相同（老队列文件没有 created）时按入队顺序倒排 ---")
shell.tasks = [task("a.mp4", 0.0), task("b.mp4", 0.0), task("c.mp4", 0.0)]
shell._refresh_task_rows()
check("同时间：后加的在上", [tree.set(i, "task") for i in tree.get_children()],
      ["c.mp4", "b.mp4", "a.mp4"])

print("\n--- D. 历史记录同样新在上 ---")
shell.tasks = [
    task("h1.mp4", 100.0, status="完成"),
    task("h2.mp4", 300.0, status="失败"),
    task("h3.mp4", 200.0, status="已取消"),
    task("在跑.mp4", 400.0),
]
order = shell._newest_first([i for i, t in enumerate(shell.tasks) if shell._is_history(t)])
check("历史顺序（新→旧）", [shell.tasks[i].label for i in order], ["h2.mp4", "h3.mp4", "h1.mp4"])
check("在跑的任务不进历史", "在跑.mp4" in [shell.tasks[i].label for i in order], False)

# 历史窗口用的就是这个顺序：模拟历史树刷新
htree = ttk.Treeview(root, columns=("time", "task", "status", "output"))
for index in order:
    item = shell.tasks[index]
    htree.insert("", "end", iid=str(index), values=("", item.label, item.status, item.output))
check("历史窗口第一行也是最新的",
      htree.set(htree.get_children()[0], "task"), "h2.mp4")

root.destroy()
print(f"\n===== {len(OKS)} 通过 / {len(FAILS)} 失败 =====")
if FAILS:
    raise SystemExit(1)
