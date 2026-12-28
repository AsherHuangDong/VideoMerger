# -*- coding: utf-8 -*-
"""素材列表的编辑能力测试。

覆盖：
1. 工具条精简：移除选中 / 上移 / 下移 / 复制文件名 / 取消选中 都不再摆在上方
2. 右键菜单：复制文件名 / 移除 / 打开所在文件夹，且对多选同样生效
3. 排序方向：文件名升序、修改时间新的在前
4. 行内改名：真的把硬盘上的文件改名，列表与体检缓存同步迁移
5. 拖动行调整顺序（含多选整块拖）
6. 自动分组的空间统计只算真正要合成的内容
"""
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _fixture import FFMPEG  # noqa: E402
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import video_merger as vm
from merge_core import MediaInfo


DIALOGS = []
vm.filedialog.askopenfilenames = lambda *k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: DIALOGS.append(("info",) + a)
vm.messagebox.showwarning = lambda *a, **k: DIALOGS.append(("warn",) + a)
vm.messagebox.showerror = lambda *a, **k: DIALOGS.append(("error",) + a)
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True

OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def menu_labels(menu):
    """取菜单里所有有文字的条目（分隔线没有 label）。"""
    out = []
    for i in range(menu.index("end") + 1):
        try:
            out.append(menu.entrycget(i, "label"))
        except tk.TclError:
            continue
    return out


def fake_info(path):
    return MediaInfo(
        path=path, duration=1.0, width=320, height=240, video_codec="h264",
        audio_codec="aac", fps=25.0, pix_fmt="yuv420p", sample_rate=44100, channels=2,
        format_duration=1.0, video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25,
    )


def make_video(path: Path, seconds: int = 1) -> None:
    subprocess.run(
        [FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         f"testsrc=size=320x240:rate=25:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", str(path)],
        capture_output=True, timeout=180, check=True,
    )


WORK = Path(tempfile.mkdtemp(prefix="vm_listedit_"))
SRC = WORK / "src"
SRC.mkdir(parents=True, exist_ok=True)

files = []
for name in ["剧名第01集.mp4", "剧名第02集.mp4", "剧名第03集.mp4", "独苗.mp4"]:
    p = SRC / name
    make_video(p)
    files.append(str(p))

root = tk.Tk()
root.geometry("1200x800+0+0")
root.update()

app = vm.VideoMergerApp(root)
app.ffmpeg_var.set(FFMPEG)
app.paths[:] = list(files)
app.refresh_list()
root.update()

print("\n=== 1. 工具条精简 ===")
toolbar_texts = []
for parent in root.winfo_children():
    for child in parent.winfo_children():
        try:
            texts = child.winfo_children()
        except tk.TclError:
            texts = []
        for widget in (child,) + tuple(texts):
            try:
                t = widget.cget("text")
            except tk.TclError:
                continue
            if isinstance(t, str) and t:
                toolbar_texts.append(t)
all_text = " | ".join(toolbar_texts)
for gone in ["移除选中", "↑ 上移", "↓ 下移", "复制文件名", "取消选中"]:
    check_true(f"工具条不再显示「{gone}」", gone not in all_text, all_text[:160])
check_true("列表区仍保留「复制文件名」右键项", "复制文件名" in menu_labels(app.context_menu))

print("\n=== 2. 右键菜单 ===")
labels = menu_labels(app.context_menu)
check("右键菜单顺序", labels, [
    "播放（默认播放器）", "设置裁剪区间…", "清除裁剪", "片段裁剪…", "封面/截图抽取…", "容器转封装…", "导出 GIF…", "抽取音轨/字幕…", "混流音轨/字幕…", "复制文件名",
    "重命名（同步改硬盘文件）", "打开所在文件夹",
    "移除（仅列表）", "删除文件（移到回收站）",
])

# 右键点在已选中的行上：保留整个多选
# 注意：tk_popup 在 Windows 上会进入模态菜单循环，脚本里必须打桩，否则测试会卡住
app.context_menu.tk_popup = lambda *a, **k: None
app.tree.selection_set("1", "2", "3")
app.on_tree_right_click(type("E", (), {"x": 10, "y": 10, "x_root": 10, "y_root": 10})())
check("右键已选中行：保留多选", sorted(app.tree.selection()), ["1", "2", "3"])

# 右键点在未选中的行上：只选它
row4_box = app.tree.bbox("4")
check_true("第 4 行有可见位置", bool(row4_box))
if row4_box:
    app.on_tree_right_click(type("E", (), {
        "x": 10, "y": row4_box[1] + 3, "x_root": 10, "y_root": row4_box[1] + 3})())
check("右键未选中行：只选它一个", list(app.tree.selection()), ["4"])

# 多选 + 复制文件名
app.tree.selection_set("1", "3")
app.copy_selected_names()
check("多选复制文件名", app.root.clipboard_get().splitlines(),
      ["剧名第01集.mp4", "剧名第03集.mp4"])

# 多选 + 移除
app.tree.selection_set("1", "3")
app.remove_selected()
check("多选移除：删掉 2 个", len(app.paths), 2)
check("多选移除：剩下的是第02集和独苗",
      [Path(p).name for p in app.paths], ["剧名第02集.mp4", "独苗.mp4"])

# 恢复完整列表
app.paths[:] = list(files)
app.refresh_list()
root.update()

print("\n=== 3. 排序方向 ===")
app.sort_by_name()
names = [Path(p).name for p in app.paths]
# 中文按拼音排（和资源管理器一致）：独苗(d) 排在 剧名(j) 前面
check("按文件名升序", names,
      ["独苗.mp4", "剧名第01集.mp4", "剧名第02集.mp4", "剧名第03集.mp4"])

# 扩展名里的数字不能影响主名排序（用户报的 bug）
bug = ["从地狱归来：深渊调试1-21.mp4", "从地狱归来：深渊调试.mp4"]
check("扩展名里的数字不影响排序",
      sorted(bug, key=functools.cmp_to_key(vm.natural_cmp)),
      ["从地狱归来：深渊调试.mp4", "从地狱归来：深渊调试1-21.mp4"])
check("数字按数值排序（1 → 2 → 10）",
      sorted(["a10.mp4", "a2.mp4", "a1.mp4"], key=functools.cmp_to_key(vm.natural_cmp)),
      ["a1.mp4", "a2.mp4", "a10.mp4"])

# 修改时间：新的在前
now = time.time()
for offset, path in enumerate(app.paths):
    stamp = now - offset * 3600  # 第 0 个最新
    os.utime(path, (stamp, stamp))
app.sort_by_mtime()
check("按修改时间：新的在前", [Path(p).name for p in app.paths],
      ["独苗.mp4", "剧名第01集.mp4", "剧名第02集.mp4", "剧名第03集.mp4"])

print("\n=== 4. 行内改名（同步到硬盘）===")
# 改名的目标按文件名找，不依赖列表顺序
rename_index = next(i for i, p in enumerate(app.paths) if Path(p).name == "剧名第01集.mp4")
target = Path(app.paths[rename_index])
old_name = target.name
new_stem = "改过名的剧名01"
app.infos[str(target)] = fake_info(str(target))
app.probe_signatures[str(target)] = vm.file_signature(str(target))
app.begin_rename(rename_index)
check_true("双击后出现输入框", app._rename_entry is not None)
if app._rename_entry is not None:
    app._rename_entry.delete(0, tk.END)
    app._rename_entry.insert(0, new_stem)
    app.commit_rename()
new_path = SRC / f"{new_stem}.mp4"
check_true("硬盘文件真的改名了", new_path.is_file(), sorted(x.name for x in SRC.iterdir()))
check_true("旧文件没了", not target.is_file())
check("列表同步到新名字", Path(app.paths[rename_index]).name, f"{new_stem}.mp4")
check_true("体检缓存迁到新路径", str(new_path) in app.infos)
check_true("旧路径的缓存已清掉", str(target) not in app.infos)
check_true("签名缓存也迁移了", str(new_path) in app.probe_signatures)

# 改名到已存在的名字 → 拒绝
other_index = next(i for i, p in enumerate(app.paths) if Path(p).name == "剧名第02集.mp4")
app.begin_rename(other_index)
if app._rename_entry is not None:
    app._rename_entry.delete(0, tk.END)
    app._rename_entry.insert(0, new_stem)
    DIALOGS.clear()
    app.commit_rename()
check_true("重名时拒绝并提示", any(d[0] == "error" for d in DIALOGS), DIALOGS)

print("\n=== 5. 拖动排序 ===")
app.paths[:] = list(files)
app.refresh_list()
root.update()
before = [Path(p).name for p in app.paths]


class Ev:
    def __init__(self, x, y):
        self.x, self.y = x, y


bbox_top = app.tree.bbox("1")
bbox_bottom = app.tree.bbox("4")
check_true("列表有可见行（拖动测试前提）", bool(bbox_top) and bool(bbox_bottom))
if bbox_top and bbox_bottom:
    x = bbox_top[0] + 10
    y1 = bbox_top[1] + 5
    y4 = bbox_bottom[1] + bbox_bottom[3] - 3
    # 已选中的行上拖动 = 整块换顺序（先选中第 1 行再拖）
    app.tree.selection_set("1")
    app.on_tree_press(Ev(x, y1))
    app.on_tree_motion(Ev(x, y4))
    app.on_tree_release(Ev(x, y4))
    after = [Path(p).name for p in app.paths]
    check_true("拖动后顺序变了", after != before, f"{before} -> {after}")
    check_true("拖动后素材没有丢", len(app.paths) == 4 and set(after) == set(before))
    check("拖到末尾：第一项变成最后一个", after[-1], before[0])

# 未选中行上按住上下拖动 = 区间多选，不改顺序
app.paths[:] = list(files)
app.refresh_list()
root.update()
app.tree.selection_set()
if bbox_top and bbox_bottom:
    app.on_tree_press(Ev(x, y1))
    app.on_tree_motion(Ev(x, y4))
    app.on_tree_release(Ev(x, y4))
    check("拖拽多选覆盖 1~4 行", sorted(app.tree.selection()), ["1", "2", "3", "4"])
    check("拖拽多选没有改素材顺序", [Path(p).name for p in app.paths], before)

# 多选整块拖动
app.paths[:] = list(files)
app.refresh_list()
root.update()
app.tree.selection_set("1", "2")
before = [Path(p).name for p in app.paths]
if bbox_top and bbox_bottom:
    x = bbox_top[0] + 10
    y1 = bbox_top[1] + 5
    y4 = bbox_bottom[1] + bbox_bottom[3] - 3
    app.on_tree_press(Ev(x, y1))
    app.on_tree_motion(Ev(x, y4))
    app.on_tree_release(Ev(x, y4))
    after = [Path(p).name for p in app.paths]
    check_true("多选整块拖动：两个一起挪", after[-2:] == before[:2], f"{before} -> {after}")
    check("多选整块拖动：其余顺序不变", after[:-2], before[2:])

print("\n=== 6. 自动分组的空间统计 ===")
# 3 个同组 + 1 个单文件（独苗），独苗要被跳过，不该算进空间需求
# 先把上一节改过的名字改回来，保证还是 3+1 的分组结构
renamed = SRC / "改过名的剧名01.mp4"
if renamed.exists():
    renamed.rename(SRC / "剧名第01集.mp4")
app.paths[:] = list(files)
app.infos = {p: fake_info(p) for p in app.paths}
app.probe_errors.clear()
app.health.clear()
app.refresh_list()
app.output_dir_var.set(str(WORK / "out"))
app.unify_output_var.set(True)
captured = {}
real_check = vm.VideoMergerApp.check_free_space


def fake_check(target, needed):
    captured["target"] = target
    captured["needed"] = needed
    return True, ""


vm.VideoMergerApp.check_free_space = staticmethod(fake_check)
app.start_queue = lambda: None
before_paths = list(app.paths)
try:
    app.auto_group_merge()
finally:
    vm.VideoMergerApp.check_free_space = real_check

group_size = 0
single_size = 0
for key, members in vm.group_paths_by_name(before_paths):
    size = sum(os.path.getsize(p) for p in members)
    if len(members) >= 2:
        group_size += size
    else:
        single_size += size
check("空间需求只算真正要合成的 3 个", captured.get("needed"), group_size)
check_true("跳过的单文件没被算进去", captured.get("needed") != group_size + single_size,
           f"needed={captured.get('needed')} 全部={group_size + single_size}")
log = app.log_text.get("1.0", tk.END)
check_true("日志里说明了排除了单文件", "不需要合并" in log, log[-400:])

print("\n=== 7. 打开所在文件夹 ===")
app.tree.selection_set("1")
app.open_selected_folder()
check_true("定位文件后状态栏有反馈", "已定位" in app.status_var.get(), app.status_var.get())

print("\n=== 8. 体检过程中仍可选中 / 移除素材 ===")
app.paths[:] = list(files)
app.refresh_list()
root.update()
app.tree.selection_set("1", "3")
picked = list(app.tree.selection())
# 体检进行中：每出一个结果就会重绘一次列表
app.probe_running = True
app.probe_pending = set(files)
app.infos[str(files[0])] = fake_info(str(files[0]))
app.refresh_list()
check("体检重绘后仍保持选中", list(app.tree.selection()), picked)
app.refresh_list()
check("连续重绘仍保持选中", list(app.tree.selection()), picked)
# 体检中照样可以移除选中的素材
app.remove_selected()
check("体检中可移除素材", len(app.paths), len(files) - 2)
check("移除的是选中的两个", sorted(Path(p).name for p in app.paths),
      sorted(["剧名第02集.mp4", "独苗.mp4"]))
# 排序之后选中项跟着文件走
app.tree.selection_set("1")
app.sort_by_name()
check("排序后仍选中同一个文件",
      Path(app.paths[int(app.tree.selection()[0]) - 1]).name, "独苗.mp4")
app.probe_running = False
app.probe_pending.clear()

root.destroy()
shutil.rmtree(WORK, ignore_errors=True)

print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    print("失败项：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
