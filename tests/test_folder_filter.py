# -*- coding: utf-8 -*-
"""「添加文件夹」智能筛选测试。

覆盖：
1. 只扫描一级目录，不递归子文件夹
2. 孤立文件（没有同组伙伴）不进列表、不触发体检
3. 能和列表里已有素材配对（补一集的情况）
4. 手动「添加视频」/ 拖拽文件仍可加入被跳过的单文件
5. 拖入文件夹与按钮行为一致，拖入文件不受筛选影响
"""
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import video_merger as vm

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
from merge_core import count_subfolders, scan_folder_videos, select_mergeable_paths

DIALOGS = []
vm.filedialog.askdirectory = lambda **k: CURRENT_FOLDER.get("value", "")
vm.filedialog.askopenfilenames = lambda *k, **kw: tuple(CURRENT_FILES.get("value", []))
vm.messagebox.showinfo = lambda *a, **k: DIALOGS.append(("info",) + a)

OKS, FAILS = [], []
CURRENT_FOLDER = {"value": ""}
CURRENT_FILES = {"value": ()}


def check(label, got, want):
    ok = got == want
    (OKS if ok else FAILS).append(label)
    print(f"{'OK ' if ok else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


WORK = Path(tempfile.mkdtemp(prefix="vm_folderfilter_"))
FOLDER = WORK / "剧名素材"
FOLDER.mkdir()
SUB = FOLDER / "子目录"
SUB.mkdir()

names = [
    "剧名第01集.mp4", "剧名第02集.mp4",
    "独苗.mp4", "另一个.mp4", "封面.jpg",
]
for name in names:
    (FOLDER / name).write_bytes(b"")
for name in ["子目录第01集.mp4", "子目录第02集.mp4"]:
    (SUB / name).write_bytes(b"")

print("=== 1. 纯函数：一级目录扫描 ===")
found = scan_folder_videos(FOLDER)
check("只扫一级目录", [Path(p).name for p in found],
      ["独苗.mp4", "剧名第01集.mp4", "剧名第02集.mp4", "另一个.mp4"])
check("子文件夹计数", count_subfolders(FOLDER), 1)
check("非视频文件被忽略", "封面.jpg" not in [Path(p).name for p in found], True)

print("\n=== 2. 纯函数：需要合并的筛选 ===")
kept, skipped = select_mergeable_paths(found)
check("保留同剧两集", [Path(p).name for p in kept], ["剧名第01集.mp4", "剧名第02集.mp4"])
check("跳过两个孤立文件", [Path(p).name for p in skipped], ["独苗.mp4", "另一个.mp4"])

third = FOLDER / "剧名第03集.mp4"
third.write_bytes(b"")
kept2, skipped2 = select_mergeable_paths([str(third)], kept)
check("补一集：能和已有列表配对", [Path(p).name for p in kept2], ["剧名第03集.mp4"])
check("补一集：没有跳过项", skipped2, [])
kept3, _ = select_mergeable_paths([str(third)])
check("没有伙伴时第三集也会被跳过", kept3, [])

print("\n=== 3. GUI：按钮添加文件夹 ===")
root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
probes = []
app.start_probe = lambda: probes.append(1)
CURRENT_FOLDER["value"] = str(FOLDER)

app.add_folder()
check("列表只收同剧三集，孤立文件不进列表", [Path(p).name for p in app.paths],
      ["剧名第01集.mp4", "剧名第02集.mp4", "剧名第03集.mp4"])
check("触发了一次体检", len(probes), 1)
log = app.log_text.get("1.0", "end")
check_true("日志提示跳过的单文件", "跳过不需要合并的单文件 2 个" in log, log[-300:])
check_true("日志提示子文件夹未扫描", "子文件夹未扫描" in log)
check("输出名采用文件夹名", app.folder_source, "剧名素材")

print("\n=== 4. GUI：重复添加 / 全是单文件 ===")
app.add_folder()
check("重复添加不再触发体检", len(probes), 1)

SINGLES = WORK / "单文件夹"
SINGLES.mkdir()
for name in ["甲.mp4", "乙.mkv"]:
    (SINGLES / name).write_bytes(b"")
CURRENT_FOLDER["value"] = str(SINGLES)
before = list(app.paths)
app.add_folder()
check("全是单文件时列表不变", app.paths, before)
check("全是单文件时不触发体检", len(probes), 1)

print("\n=== 5. GUI：手动添加仍可加入被跳过的文件 ===")
CURRENT_FILES["value"] = (str(FOLDER / "独苗.mp4"),)
app.add_files()
check_true("单文件可通过「添加视频」加入", str(FOLDER / "独苗.mp4") in app.paths, app.paths)
check("手动添加会触发体检", len(probes), 2)

print("\n=== 6. GUI：拖入文件夹 / 拖入文件 ===")
FOLDER2 = WORK / "新剧素材"
FOLDER2.mkdir()
for name in ["新剧第01集.mp4", "新剧第02集.mp4", "孤星.mp4"]:
    (FOLDER2 / name).write_bytes(b"")
event = type("E", (), {"data": "{" + str(FOLDER2) + "}"})()
app.on_files_dropped(event)
check_true("拖入文件夹只收配对的两集",
           all(str(FOLDER2 / n) in app.paths for n in ["新剧第01集.mp4", "新剧第02集.mp4"]), app.paths)
check_true("拖入文件夹跳过孤立文件",
           str(FOLDER2 / "孤星.mp4") not in app.paths, app.paths)

event = type("E", (), {"data": "{" + str(FOLDER2 / "孤星.mp4") + "}"})()
app.on_files_dropped(event)
check_true("拖入单个文件总能加入", str(FOLDER2 / "孤星.mp4") in app.paths, app.paths)

root.destroy()
print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    print("失败项：")
    for label in FAILS:
        print("  -", label)
    sys.exit(1)
