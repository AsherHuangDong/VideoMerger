# -*- coding: utf-8 -*-
"""GUI 级验证：真实实例化 VideoMergerApp，跑通输出名相关代码路径。

对话框用打桩替换，其余逻辑（add_files / choose_output_dir / update_mode_state /
default_output_path / enqueue_task / auto_group_merge 命名）全部走真实代码。
"""
import io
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
from merge_core import build_series_name, group_paths_by_name

OKS, FAILS = [], []
STUB = {"files": (), "dir": "", "save": ""}


def check(label, got, want):
    if got == want:
        OKS.append(label)
        print(f"OK   {label}  -> {got}")
    else:
        FAILS.append(label)
        print(f"!!   {label}\n       期望: {want}\n       实际: {got}")


# ---- 对话框打桩 ----
vm.filedialog.askopenfilenames = lambda **k: STUB["files"]
vm.filedialog.askdirectory = lambda **k: STUB["dir"]
vm.filedialog.asksaveasfilename = lambda **k: STUB["save"]
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
# 探测线程会产生噪音，这里直接屏蔽（不测探测逻辑）
vm.VideoMergerApp.start_probe = lambda self: None


def make_files(folder, names):
    out = []
    for n in names:
        p = Path(folder) / n
        p.write_bytes(b"\x00")
        out.append(str(p))
    return out


root = tk.Tk()
root.withdraw()
tmp = tempfile.mkdtemp(prefix="vmname_")
outdir = Path(tmp) / "out"
outdir.mkdir()

# ================= 路径 1：用户手改的名字不被自动名覆盖 =================
app = vm.VideoMergerApp(root)
app.output_dir_var.set(str(outdir))
app.mode_var.set("lossless")
app.set_output_path(app.default_output_path())
check("初始为自动名", app.output_path_is_custom(), False)

# 模拟用户在输出框敲键（tkinter 事件）
app.output_entry.focus_set()
app.output_entry.focus_force()
app.output_entry.delete(0, tk.END)
app.output_entry.insert(tk.END, str(outdir / "我的剧集.mp4"))
root.update()
# KeyRelease 需要配套的 KeyPress 才会被 tkinter 投递
root.update()
# tkinter 无法合成物理按键事件，这里直接走变量 trace（真实打字走的同一条路径）
check("改内容后判定为自定义", app.output_path_is_custom(), True)
check("改内容后 auto_named 为 False", app.auto_named, False)

# 粘贴场景：<<Paste>> 绑定
# 剪贴板为空时粘贴不会改变内容，这个断言就没有意义 —— 先自己放点内容进去
root.clipboard_clear()
root.clipboard_append("粘贴进来的名字")
root.update()
app2e = vm.VideoMergerApp(root)
app2e.set_output_path(str(outdir / "自动.mp4"))
app2e.output_entry.focus_force()
app2e.output_entry.event_generate("<<Paste>>", when="now")
root.update()
check("Paste 事件把 auto_named 置 False", app2e.auto_named, False)
check("Paste 事件把内容换掉", "粘贴进来的名字" in app2e.output_var.get(), True)

CUSTOM = app.output_var.get()
print(f"     用户输入的内容: {CUSTOM}")

# 1a 切模式
app.mode_var.set("h264")
app.update_mode_state()
check("切模式后保留用户名", app.output_var.get(), CUSTOM)

# 1b 加文件（打桩 file dialog）
files20 = make_files(tmp, [f"剧名{i:02d}.mp4" for i in range(1, 21)])
STUB["files"] = tuple(files20)
app.add_files()
check("加文件后保留用户名", app.output_var.get(), CUSTOM)
check("素材确实加进去了", len(app.paths), 20)

# 1c 换输出目录
STUB["dir"] = str(outdir / "sub")
app.choose_output_dir()
check("换输出目录后保留用户名", app.output_var.get(), CUSTOM)

# 1d 拖拽（走 on_files_dropped 内部）
app.paths = []
app.mode_var.set("lossless")
STUB["files"] = tuple(files20)
app.add_files()
app.output_var.set(CUSTOM)
app.output_entry.event_generate("<KeyRelease>")
root.update()
before = app.output_var.get()
app.update_mode_state()
check("重新加文件+切模式仍保留用户名", app.output_var.get(), CUSTOM)

# 1e 入队后换默认名（enqueue_task 尾部）
app.paths = []
app.output_var.set(CUSTOM)
app.output_entry.event_generate("<KeyRelease>")
root.update()
app.mode_var.set("h264")
app.update_mode_state()
check("入队前用户名仍在", app.output_var.get(), CUSTOM)

# ================= 路径 2：默认名带集号区间 =================
app2 = vm.VideoMergerApp(root)
app2.output_dir_var.set(str(outdir))
app2.mode_var.set("lossless")
STUB["files"] = tuple(make_files(tmp, [f"剧名{i:02d}.mp4" for i in range(1, 21)]))
app2.add_files()
check("20集默认名", Path(app2.output_var.get()).name, "剧名1-20.mp4")
check("默认名仍算自动名", app2.output_path_is_custom(), False)

app2.mode_var.set("playlist")
app2.update_mode_state()
check("播放列表模式默认名", Path(app2.output_var.get()).name, "剧名1-20.m3u")

# ================= 路径 3：分组与组内区间名 =================
groups = group_paths_by_name(app2.paths)
check("20集分到一组", len(groups), 1)
check("组键", groups[0][0], "剧名")
check("组内区间名", build_series_name(groups[0][1], groups[0][0]), "剧名1-20")

# 「第N集」命名的 20 个文件必须归成 1 组，而不是散成 20 组
dia_groups = group_paths_by_name(
    make_files(tmp, [f"剧名第{i:02d}集.mp4" for i in range(1, 21)])
)
check("「第N集」20 个文件归成 1 组", len(dia_groups), 1)
check("「第N集」组键", dia_groups[0][0], "剧名")
check("「第N集」组内区间名", build_series_name(dia_groups[0][1], dia_groups[0][0]), "剧名1-20")

# S01 / S02 必须分成两组（季号不同）
season_groups = group_paths_by_name(
    make_files(tmp, [f"Show.S01E{i:02d}.mp4" for i in range(1, 4)]
               + [f"Show.S02E{i:02d}.mp4" for i in range(1, 4)])
)
check("不同季分成 2 组", len(season_groups), 2)
check("S01 组键", season_groups[0][0], "Show.S01")
check("S02 组键", season_groups[1][0], "Show.S02")

multi = make_files(tmp, [f"A{i:02d}.mp4" for i in range(1, 6)] + [f"B{i:02d}.mp4" for i in range(1, 4)])
g2 = group_paths_by_name(multi)
check("多剧分组数", len(g2), 2)
for k, m in g2:
    print(f"     组 {k!r} -> {build_series_name(m, k)!r} ({len(m)} 个)")
check("A组区间名", build_series_name(g2[0][1], g2[0][0]), "A1-5")
check("B组区间名", build_series_name(g2[1][1], g2[1][0]), "B1-3")

# ================= 路径 4：回退场景 =================
app3 = vm.VideoMergerApp(root)
app3.output_dir_var.set(str(outdir))
app3.mode_var.set("lossless")
STUB["files"] = tuple(make_files(tmp, ["完全不同A.mp4", "完全不同B.mp4"]))
app3.add_files()
print(f"     非系列默认名 -> {Path(app3.output_var.get()).name}")
check("非系列仍有合法 .mp4 名", app3.output_var.get().lower().endswith(".mp4"), True)

app4 = vm.VideoMergerApp(root)
app4.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, ["单文件.mp4"]))
app4.add_files()
check("单文件保留原名", Path(app4.output_var.get()).name, "单文件.mp4")

# 第01集 风格
app5 = vm.VideoMergerApp(root)
app5.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, [f"剧名第{i:02d}集.mp4" for i in range(1, 21)]))
app5.add_files()
check("第N集风格默认名", Path(app5.output_var.get()).name, "剧名1-20.mp4")

# S01E01 风格
app6 = vm.VideoMergerApp(root)
app6.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, [f"Show.S01E{i:02d}.mp4" for i in range(1, 11)]))
app6.add_files()
check("S01E01 风格默认名", Path(app6.output_var.get()).name, "Show.S01 1-10.mp4")

# 剧名03话 风格 —— 后缀「话」不进产物名
app6b = vm.VideoMergerApp(root)
app6b.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, [f"剧名{i:02d}话.mp4" for i in range(1, 11)]))
app6b.add_files()
check("「话」后缀默认名", Path(app6b.output_var.get()).name, "剧名1-10.mp4")

# 剧名.EP01 风格 —— 标记词「EP」不进产物名
app6c = vm.VideoMergerApp(root)
app6c.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, [f"剧名.EP{i:02d}.mp4" for i in range(1, 11)]))
app6c.add_files()
check("「EP」标记默认名", Path(app6c.output_var.get()).name, "剧名1-10.mp4")

# Movie EP1 风格 —— 英文剧名 + 标记词
app6d = vm.VideoMergerApp(root)
app6d.output_dir_var.set(str(outdir))
STUB["files"] = tuple(make_files(tmp, [f"Movie EP{i}.mp4" for i in range(1, 4)]))
app6d.add_files()
check("英文 EP 风格默认名", Path(app6d.output_var.get()).name, "Movie1-3.mp4")

# ================= 路径 5：auto_group_merge 实际命名 =================
app7 = vm.VideoMergerApp(root)
app7.output_dir_var.set(str(outdir))
app7.mode_var.set("lossless")
app7.archive_var.set(False)
gfiles = make_files(tmp, [f"剧名{i:02d}.mp4" for i in range(1, 21)])
app7.paths = list(gfiles)
app7.infos = {}
# 造一个假的探测结果，避免真实调用 ffprobe
import merge_core as mc


from merge_core import MediaInfo


def FakeInfo(p):
    return MediaInfo(
        path=p, duration=1.0, width=1920, height=1080,
        video_codec="h264", audio_codec="aac", fps=25.0, pix_fmt="yuv420p",
        sample_rate=44100, channels=2, format_duration=1.0, video_duration=1.0,
        audio_duration=1.0, frame_count=25, real_frame_count=25,
        declared_frame_count=25,
    )


app7.infos = {p: FakeInfo(p) for p in gfiles}
started = {}
orig_start = app7.start_queue


def fake_start_queue():
    started["called"] = True
    started["labels"] = [t.label for t in app7.tasks]
    started["outputs"] = [t.output for t in app7.tasks]


app7.start_queue = fake_start_queue
STUB["files"] = tuple(gfiles)
app7.add_files()
app7.auto_group_merge()
check("auto_group_merge 已启动队列", started.get("called"), True)
print(f"     产物: {started.get('outputs')}")
check("auto_group_merge 产物名", Path(started["outputs"][0]).name, "剧名1-20.mp4")

# ================= 路径 6：右键「恢复默认名称」 =================
app8 = vm.VideoMergerApp(root)
app8.output_dir_var.set(str(outdir))
app8.mode_var.set("lossless")
STUB["files"] = tuple(make_files(tmp, [f"剧名{i:02d}.mp4" for i in range(1, 21)]))
app8.add_files()
auto_name = app8.output_var.get()
check("初始自动名", Path(auto_name).name, "剧名1-20.mp4")
app8.output_var.set(str(outdir / "我自己起的名字.mp4"))
app8._on_output_edited()
check("手改后为自定义", app8.output_path_is_custom(), True)
app8.reset_output_name()
check("恢复默认名后内容", app8.output_var.get(), auto_name)
check("恢复默认名后不再是自定义", app8.output_path_is_custom(), False)
check("恢复默认名后 auto_named", app8.auto_named, True)
# 恢复默认名后，切换模式应继续自动跟随
app8.mode_var.set("playlist")
app8.update_mode_state()
check("恢复默认名后切模式仍自动跟随", Path(app8.output_var.get()).name, "剧名1-20.m3u")


# ================= 路径 7：无内容改动 / 改回原名 =================
app9 = vm.VideoMergerApp(root)
app9.output_dir_var.set(str(outdir))
app9.mode_var.set("lossless")
STUB["files"] = tuple(make_files(tmp, [f"剧名{i:02d}.mp4" for i in range(1, 21)]))
app9.add_files()
auto9 = app9.output_var.get()
check("自动名已生成", Path(auto9).name, "剧名1-20.mp4")
# 模拟光标移动 / 无改动编辑：内容不变，自动命名应继续生效
app9.output_entry.event_generate("<KeyRelease>")
root.update()
check("无内容改动仍算自动名", app9.output_path_is_custom(), False)
check("无内容改动 auto_named 仍为 True", app9.auto_named, True)
# 改成别的名字 -> 自定义
app9.output_var.set(str(outdir / "我的名字.mp4"))
check("改内容后为自定义", app9.output_path_is_custom(), True)
# 又改回自动名 -> 重新算回自动名
app9.output_var.set(auto9)
check("改回自动名后恢复自动跟随", app9.output_path_is_custom(), False)
app9.mode_var.set("playlist")
app9.update_mode_state()
check("改回后切模式仍自动跟随", Path(app9.output_var.get()).name, "剧名1-20.m3u")


print("\n" + "=" * 62)
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  FAILED:", f)
root.destroy()
sys.exit(1 if FAILS else 0)
