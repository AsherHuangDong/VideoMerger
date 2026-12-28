# -*- coding: utf-8 -*-
"""P1-1 缩略图开关 / P1-2 规整命名 / P1-3 多段导出 / P2-1 截图抽取：界面冒烟。

纯规划逻辑在 test_regularize_export.py；这里只走真实对话框构造与取数，
不触发真实 FFmpeg 导出。
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_p1_{os.getpid()}.json")

import video_merger as vm  # noqa: E402

bad = 0


def check(label: str, got, expect) -> None:
    global bad
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{label:36} -> {got!r}  (期望 {expect!r})")


vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askopenfilename = lambda **k: ""
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp.start_probe = lambda self: None
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

root = tk.Tk()
root.withdraw()
WORK = Path(tempfile.mkdtemp(prefix="vm_p1_"))


def make(name):
    p = WORK / name
    p.write_bytes(b"\0")
    return str(p)


app = vm.VideoMergerApp(root)
files = [make("小姨你好香1.mp4"), make("小姨你好香2.mp4"), make("无集号.mp4")]
app.paths = files

# ---------------- P1-2 规整命名对话框 ----------------
print("=== P1-2 批量规整命名 ===")
app.open_regularize_names()
root.update_idletasks()
check("规整窗口已创建", app.regularize_win is not None, True)


def find_tree(w):
    for c in w.winfo_children():
        if c.winfo_class() == "Treeview":
            return c
        found = find_tree(c)
        if found:
            return found
    return None


rtree = find_tree(app.regularize_win)
check("对照表 3 行", len(rtree.get_children()), 3)
statuses = [rtree.set(iid, "status") for iid in rtree.get_children()]
print(f"     状态: {statuses}")
check("两个补零项可规整", statuses.count("rename"), 2)
check("无集号保持", statuses.count("keep"), 1)
app.regularize_win.destroy()
app.regularize_win = None

# ---------------- P3-1 片段裁剪页（独立列表 + 导航切换） ----------------
print()
print("=== P3-1 片段裁剪页 ===")
app.crop_paths = list(files)
app.open_segment_export()
root.update_idletasks()
check("裁剪页已构建", app.crop_built, True)


def _all_trees(w):
    out = []

    def walk(node):
        for c in node.winfo_children():
            if c.winfo_class() == "Treeview":
                out.append(c)
            walk(c)
    walk(w)
    return out


clip_trees = _all_trees(app.crop_page)
check("源列表 + 清单表两张", len(clip_trees), 2)
check("源列表载入 3 个素材", len(clip_trees[0].get_children()), 3)
check("裁剪列表与合并列表独立", app.crop_paths is not app.paths, True)
app._show_page("merge")
root.update_idletasks()
check("切回后当前页为合并", app.current_page, "merge")
check("合并列表未被裁剪页清空", len(app.paths), 3)

# ---------------- P1-1 缩略图开关 ----------------
print()
print("=== P1-1 缩略图懒加载 ===")
app.thumbs_enabled.set(True)
app.toggle_thumbs()
root.update_idletasks()
check("worker 已启动", app._thumb_worker_started, True)
check("待处理队列 = 3", len(app._thumb_pending), 3)
app.thumbs_enabled.set(False)
app.toggle_thumbs()
root.update_idletasks()
check("关闭后队列清空", len(app._thumb_pending), 0)
check("关闭后图片引用清空", len(app._thumbs), 0)

# ---------------- P2-1 截图抽取对话框 ----------------
print()
print("=== P2-1 封面/截图抽取 ===")


def all_trees(w):
    out: list = []

    def walk(node):
        for c in node.winfo_children():
            if c.winfo_class() == "Treeview":
                out.append(c)
            walk(c)
    walk(w)
    return out


app.open_screenshot_export()
root.update_idletasks()
check("截图窗口已创建", app.screenshot_win is not None, True)
trees = all_trees(app.screenshot_win)
check("素材表 + 结果表两张", len(trees), 2)
check("素材表 3 行", len(trees[0].get_children()), 3)
app.screenshot_win.destroy()
app.screenshot_win = None

# ---------------- P2-2 容器转封装对话框 ----------------
print()
print("=== P2-2 容器转封装 ===")
app.open_remux_export()
root.update_idletasks()
check("转封装窗口已创建", app.remux_win is not None, True)
check("素材表 + 结果表两张", len(all_trees(app.remux_win)), 2)
app.remux_win.destroy()
app.remux_win = None

# ---------------- P2-4 音轨/字幕抽取对话框 ----------------
print()
print("=== P2-4 音轨/字幕抽取 ===")
app.open_track_extract()
root.update_idletasks()
check("轨抽取窗口已创建", app.track_win is not None, True)
check("素材表 + 结果表两张", len(all_trees(app.track_win)), 2)
app.track_win.destroy()
app.track_win = None

# ---------------- P2-3 CSV 导入导出（守卫路径） ----------------
print()
print("=== P2-3 片段清单 CSV ===")
app.export_trim_csv()  # 无裁剪区间 → 弹信息框后返回
root.update_idletasks()
app.import_trim_csv()  # 未选文件 → 直接返回
root.update_idletasks()
check("CSV 处理器无异常退出", True, True)

root.destroy()
print()
print(f"失败 {bad} 项")
sys.exit(1 if bad else 0)
