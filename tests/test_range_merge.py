# -*- coding: utf-8 -*-
"""区间集号文件的归组、筛选与合并命名测试。

场景（用户实测）：
  「妈妈，你逃不出我的手掌心1-13.mp4」本身已含 1～13 集，
  拖入「妈妈，你逃不出我的手掌心14.mp4」后：
  - 两个文件必须被认定为同一部剧、都需要合并；
  - 合并产物名必须是「妈妈，你逃不出我的手掌心1-14」而不是旧范围或剧名。
"""
import sys
import tempfile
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

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None
from merge_core import (
    MediaInfo,
    build_series_name,
    group_key_for,
    parse_episode_number,
    select_mergeable_paths,
)

OKS, FAILS = [], []
STUB = {"files": (), "dir": ""}
vm.filedialog.askopenfilenames = lambda **k: STUB["files"]
vm.filedialog.askdirectory = lambda **k: STUB["dir"]
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp.start_probe = lambda self: None
vm.save_config = lambda *a, **k: None
vm.has_nvenc = lambda *a, **k: False


def check(label, got, want):
    ok = got == want
    (OKS if ok else FAILS).append(label)
    print(f"{'OK ' if ok else '!! '}{label}: {got!r} (期望 {want!r})")


print("=== 1. 区间集号解析 ===")
for stem, base, num, end in [
    ("妈妈，你逃不出我的手掌心1-13", "妈妈，你逃不出我的手掌心", 1, 13),
    ("剧名1-6", "剧名", 1, 6),
    ("剧名第1-13集", "剧名", 1, 13),
    ("剧名1~13", "剧名", 1, 13),
    ("剧名13至14", "剧名", 13, 14),
    ("剧名05", "剧名", 5, None),
    ("2024年的电影", "2024年的电影", None, None),
]:
    info = parse_episode_number(stem)
    check(f"解析 {stem}", (info.series_base, info.number, info.number_end), (base, num, end))

print("\n=== 2. 分组键 ===")
for name, want in [
    ("妈妈，你逃不出我的手掌心1-13.mp4", "妈妈，你逃不出我的手掌心"),
    ("妈妈，你逃不出我的手掌心14.mp4", "妈妈，你逃不出我的手掌心"),
    ("剧名1-6.mp4", "剧名"),
    ("剧名7.mp4", "剧名"),
]:
    check(f"分组 {name}", group_key_for(name), want)

print("\n=== 3. 合并命名 ===")
for names, want in [
    (["妈妈，你逃不出我的手掌心1-13.mp4", "妈妈，你逃不出我的手掌心14.mp4"],
     "妈妈，你逃不出我的手掌心1-14"),
    (["剧名1-6.mp4", "剧名7.mp4"], "剧名1-7"),
    (["剧名1-13.mp4", "剧名14.mp4", "剧名15.mp4"], "剧名1-15"),
    (["剧名5-10.mp4", "剧名12.mp4"], "剧名5-12"),
    (["剧名1-13.mp4"], "剧名1-13"),
]:
    check("/".join(names), build_series_name(names), want)

print("\n=== 4. 文件夹筛选：区间文件不再被当成孤立单文件 ===")
pair = ["妈妈，你逃不出我的手掌心1-13.mp4", "妈妈，你逃不出我的手掌心14.mp4"]
kept, skipped = select_mergeable_paths(pair)
check("两个都保留", sorted(kept), sorted(pair))
check("没有跳过项", skipped, [])

print("\n=== 5. GUI：添加文件夹与点击合并时的输出名 ===")
root = tk.Tk()
root.withdraw()
tmp = Path(tempfile.mkdtemp(prefix="vmrange_"))
folder = tmp / "妈妈系列"
folder.mkdir()
outdir = tmp / "out"
outdir.mkdir()
for name in pair:
    (folder / name).write_bytes(b"")


def fake_info(path):
    return MediaInfo(
        path=path, duration=1.0, width=320, height=240,
        video_codec="h264", audio_codec="aac", fps=25.0, pix_fmt="yuv420p",
        sample_rate=44100, channels=2, format_duration=1.0,
        video_duration=1.0, audio_duration=1.0,
        frame_count=25, real_frame_count=25, declared_frame_count=25,
    )


app = vm.VideoMergerApp(root)
app.output_dir_var.set(str(outdir))
app.unify_output_var.set(True)
app.ffmpeg_var.set(FFMPEG)
STUB["dir"] = str(folder)
app.add_folder()
check("文件夹添加了两个素材", len(app.paths), 2)
check("添加后默认名已覆盖 1-14", Path(app.output_var.get()).name,
      "妈妈，你逃不出我的手掌心1-14.mp4")

# 模拟「添加时名字还是旧的」：点击合并前必须按最终列表重算
app.set_output_path(str(outdir / "妈妈，你逃不出我的手掌心1-13.mp4"))
check("已造出旧的自动名", Path(app.output_var.get()).name,
      "妈妈，你逃不出我的手掌心1-13.mp4")

app.ensure_probe_ready = lambda action: True
app.collect_infos = lambda ffprobe: [fake_info(p) for p in app.paths]
app.check_free_space = lambda output, size: (True, "")
captured = {}


def fake_precheck(*args, **kwargs):
    captured["output"] = app.output_var.get()
    return False  # 不真的启动合并线程


app._show_precheck = fake_precheck
app.start_merge()
check("点击合并时刷新为 1-14", Path(captured.get("output", "")).name,
      "妈妈，你逃不出我的手掌心1-14.mp4")

# 用户手改过的名字不能被覆盖
app2 = vm.VideoMergerApp(root)
app2.output_dir_var.set(str(outdir))
app2.unify_output_var.set(True)
app2.ffmpeg_var.set(FFMPEG)
app2.paths[:] = list(app.paths)
app2.infos = {p: fake_info(p) for p in app2.paths}
app2.set_output_path(str(outdir / "工具自动名.mp4"))
app2.output_var.set(str(outdir / "我的合集.mp4"))
root.update()
app2.ensure_probe_ready = lambda action: True
app2.collect_infos = lambda ffprobe: [fake_info(p) for p in app2.paths]
app2.check_free_space = lambda output, size: (True, "")
captured2 = {}


def fake_precheck2(*args, **kwargs):
    captured2["output"] = app2.output_var.get()
    return False


app2._show_precheck = fake_precheck2
app2.start_merge()
check("自定义名不被覆盖", Path(captured2.get("output", "")).name, "我的合集.mp4")

root.destroy()
print()
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
if FAILS:
    print("失败项：")
    for label in FAILS:
        print("  -", label)
    sys.exit(1)
