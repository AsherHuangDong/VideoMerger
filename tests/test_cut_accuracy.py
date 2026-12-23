# -*- coding: utf-8 -*-
"""逐帧核对：精确（重编码）模式到底切在第几帧，和剪映的帧级对齐差多少。

做法：源视频每一帧都带唯一灰度值（第 N 帧 = N*3），切割后逐帧解码灰度，
反推出每一帧原本是第几帧。这样能直接看到：
  - 输出第一帧是不是请求的起始帧
  - 输出帧数是不是等于请求长度
  - 接缝处有没有重复帧 / 丢帧
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_cutacc_{os.getpid()}.json")
TASKS_FILE = Path(os.environ["VIDEOMERGER_TASKS"])
if TASKS_FILE.exists():
    TASKS_FILE.unlink()

import merge_core as mc  # noqa: E402
from merge_core import probe  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
FPS = 25
SIZE = 96
STEP = 3  # 每帧灰度 = 帧号 * 3，最多 85 帧可唯一标识

WORK = Path(tempfile.mkdtemp(prefix="vm_cutacc_"))
OKS, FAILS = [], []


def check(label, got, want):
    (OKS if got == want else FAILS).append(label)
    print(f"{'OK ' if got == want else '!! '}{label}: {got!r} (期望 {want!r})")


def check_true(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(cmd), r.stderr[-600:])
        raise SystemExit(1)
    return r


def make_indexed(path, seconds=3.0):
    """每帧灰度 = 帧号*3，用它当"帧号条形码"。"""
    run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c=black:s={SIZE}x{SIZE}:r={FPS}:d={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-vf", f"format=gray,geq=lum='N*{STEP}'",
        "-c:v", "libx264", "-qp", "0", "-pix_fmt", "gray",
        "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
        "-c:a", "aac", "-shortest", str(path),
    ])
    return str(path)


def frame_indices(path):
    """按真实显示时间轴解码每一帧的中心灰度 → 反推原帧号。

    必须带 ``-fps_mode passthrough``：默认模式下 ffmpeg 会按恒定帧率把空档
    "补帧"，接缝处的时间空洞会被它复制成两帧，测出来的重复帧其实是测量工具
    自己造的。这里要的是文件里真实的帧序列。
    """
    r = subprocess.run(
        [FFMPEG, "-y", "-loglevel", "error", "-nostdin", "-i", str(path),
         "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
    )
    data = r.stdout
    frame_size = SIZE * SIZE
    center = (SIZE // 2) * SIZE + SIZE // 2
    out = []
    for offset in range(0, len(data) - frame_size + 1, frame_size):
        value = data[offset + center]
        out.append(round(value / STEP))
    return out


print("--- 生成带帧号标记的源视频（3 秒 / 25fps / 75 帧） ---")
ORIG = make_indexed(WORK / "原片.mp4", 3.0)
info = probe(ORIG, FFPROBE, count_packets=True)
print(f"源：{info.size_label} {info.fps}fps {info.video_duration:.3f}s "
      f"{info.real_frames} 帧")
base = mc.select_base_spec([info])
base["width"], base["height"] = info.width, info.height
src_idx = frame_indices(ORIG)
print(f"源帧号序列前 8 个：{src_idx[:8]}，共 {len(src_idx)} 帧")
check("源文件帧号可读", src_idx[:5], [0, 1, 2, 3, 4])

print("\n--- A. 精确模式：切 1.00 - 2.00 秒（应正好 25 帧：第 25-49 帧） ---")
paths, infos, workdir, reencoded_idx, note = mc.prepare_selective(
    [ORIG], [info], FFMPEG, FFPROBE, base, crf=16, preset="veryfast",
    trims=[(1.0, 2.0)],
)
cut_idx = frame_indices(paths[0])
print(f"输出：{infos[0].video_duration:.3f}s，{len(cut_idx)} 帧，帧号 {cut_idx[:3]}…{cut_idx[-3:]}")
check("精确模式：第一帧就是请求的起始帧（25）", cut_idx[0] if cut_idx else None, 25)
check("精确模式：帧数 = 25（1 秒 × 25fps）", len(cut_idx), 25)
check("精确模式：最后一帧是 49", cut_idx[-1] if cut_idx else None, 49)
check("精确模式：中间没有跳帧/重复帧", cut_idx, list(range(25, 50)))

print("\n--- B. 快速模式（无损切割）：同样切 1.00 - 2.00 秒 ---")
cp, ci, cdir, ccount, cnote = mc.trim_segments(
    [ORIG], [info], [(1.0, 2.0)], FFMPEG, FFPROBE)
copy_idx = frame_indices(cp[0])
print(f"输出：{ci[0].video_duration:.3f}s，{len(copy_idx)} 帧，帧号 {copy_idx[:3]}…{copy_idx[-3:]}")
check("快速模式：切口对齐关键帧（从第 25 帧开始，因为关键帧每 25 帧一个）",
      copy_idx[0] if copy_idx else None, 25)
check_true("快速模式：帧号和请求一致时也无重复", copy_idx == list(range(25, 50)),
           f"首帧 {copy_idx[0] if copy_idx else None}，共 {len(copy_idx)} 帧")

print("\n--- C. 关键帧很稀（每 2 秒一个）时，快速模式会偏多少 ---")
SPARSE = str(WORK / "稀有关键帧.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", f"color=c=black:s={SIZE}x{SIZE}:r={FPS}:d=4",
    "-f", "lavfi", "-i", f"sine=frequency=440:duration=4",
    "-vf", f"format=gray,geq=lum='N*{STEP}'",
    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "gray",
    "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
    "-c:a", "aac", "-shortest", SPARSE,
])
sparse_info = probe(SPARSE, FFPROBE, count_packets=True)
sp_paths, sp_infos, _, _, _ = mc.trim_segments(
    [SPARSE], [sparse_info], [(1.2, 2.4)], FFMPEG, FFPROBE)
sp_idx = frame_indices(sp_paths[0])
print(f"请求第 30-59 帧；实际得到第 {sp_idx[0]} 帧起，共 {len(sp_idx)} 帧")
check_true("快速模式：稀有 keyframe 时首帧被前移（这正是需要精确模式的原因）",
           sp_idx and sp_idx[0] < 30, sp_idx[:3])

print("\n--- D. 精确模式在稀有关键帧的片子上是否仍然准 ---")
sp_base = mc.select_base_spec([sparse_info])
sp_base["width"], sp_base["height"] = sparse_info.width, sparse_info.height
e_paths, e_infos, _, _, _ = mc.prepare_selective(
    [SPARSE], [sparse_info], FFMPEG, FFPROBE, sp_base, crf=16, preset="veryfast",
    trims=[(1.2, 2.4)],
)
e_idx = frame_indices(e_paths[0])
print(f"输出 {e_infos[0].video_duration:.3f}s，{len(e_idx)} 帧，帧号 {e_idx[:3]}…{e_idx[-3:]}")
check("精确模式（稀有 keyframe）：首帧 = 30", e_idx[0] if e_idx else None, 30)
check("精确模式（稀有 keyframe）：帧数 = 30", len(e_idx), 30)
check("精确模式（稀有 keyframe）：连续无缺口", e_idx, list(range(30, 60)))

print("\n--- D2. 闭区间：终点帧也要保留（1.00-2.00 → 第 25-50 帧，共 26 帧） ---")
c_paths, c_infos, _, _, _ = mc.prepare_selective(
    [ORIG], [info], FFMPEG, FFPROBE, base, crf=16, preset="veryfast",
    trims=[(1.0, 2.0)], closed_interval=True,
)
c_idx = frame_indices(c_paths[0])
print(f"输出 {c_infos[0].video_duration:.3f}s，{len(c_idx)} 帧，帧号 {c_idx[:3]}…{c_idx[-3:]}")
check("闭区间：首帧仍是 25（起点帧保留）", c_idx[0] if c_idx else None, 25)
check("闭区间：帧数 = 26（终点帧 +1）", len(c_idx), 26)
check("闭区间：最后一帧是 50（终点帧保留）", c_idx[-1] if c_idx else None, 50)
check("闭区间：连续无缺口", c_idx, list(range(25, 51)))

# ============ E. 走完整「片段替换」链路，逐帧核对接缝 ============
print("\n--- E. 端到端片段替换（精确模式）：第 25-34 帧换成片段 ---")
import tkinter as tk  # noqa: E402

import video_merger as vm  # noqa: E402

vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askopenfilename = lambda **k: ""
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: None
vm.messagebox.showwarning = lambda *a, **k: None
vm.messagebox.showerror = lambda *a, **k: None
vm.messagebox.askyesno = lambda *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

CLIP = str(WORK / "替换片段.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", f"color=c=black:s={SIZE}x{SIZE}:r={FPS}:d=0.4",
    "-f", "lavfi", "-i", "sine=frequency=880:duration=0.4",
    "-vf", "format=gray,geq=lum='255'",
    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "gray",
    "-g", str(FPS), "-c:a", "aac", "-shortest", CLIP,
])
clip_mark = frame_indices(CLIP)[0]
print(f"替换片段标记值：{clip_mark}（共 {len(frame_indices(CLIP))} 帧）")

root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.start_probe = lambda: None
app.open_folder_var.set(False)
app.archive_var.set(False)
app.mode_var.set("lossless")
app.output_dir_var.set(str(WORK))
app.unify_output_var.set(True)
app.paths = [ORIG]
app.infos = {ORIG: info}
app.probe_pending = set()
app.probe_running = False
app.refresh_list()

OUT = str(WORK / "替换成片.mp4")
plan = app.build_replace_plan(ORIG, CLIP, "00:00:01:00", "00:00:01:10", OUT, mode="exact")
dummy = []
app._launch_task = lambda t, single=True, background=True: dummy.append(t)
task = app.start_replace(plan)
app._launch_task = vm.VideoMergerApp._launch_task.__get__(app)
app._launch_task(task, single=True, background=False)
deadline = time.time() + 180
while time.time() < deadline:
    root.update()
    if task.status in ("完成", "完成·自检异常", "失败", "已取消"):
        break
    time.sleep(0.05)
for _ in range(5):
    root.update()
    time.sleep(0.02)

check("替换成片：完成", task.status, "完成")
if task.status != "完成":
    print("失败原因：", task.error)
out_idx = frame_indices(task.output)
print(f"成片：{len(out_idx)} 帧 → 前 26 帧 {out_idx[:26]}")
print(f"     接缝处 {out_idx[23:37]}")

expect = list(range(0, 25)) + [clip_mark] * 10 + list(range(35, 75))
check("替换成片：逐帧与预期完全一致（无重复帧、无丢帧）", out_idx, expect)
check("替换成片：总帧数 75（等于原片，因为替换长度相同）", len(out_idx), 75)
check("替换成片：接缝前一帧是原片第 24 帧", out_idx[24] if len(out_idx) > 24 else None, 24)
check("替换成片：接缝后一帧是原片第 35 帧（不是 34，没有重复）",
      out_idx[35] if len(out_idx) > 35 else None, 35)


def frame_times(path):
    r = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return [float(x.strip().strip(",")) for x in r.stdout.splitlines() if x.strip().strip(",")]


# 真正的"重复帧"判据：每一帧的显示时间间隔都必须是一帧（1/25 秒）。只要接缝
# 处有一个 20ms 以上的空洞，播放器就会把前一帧多显示一帧的时间 —— 用户看到
# 的就是"帧重复了"。帧号序列对得上、但时间轴有洞，同样是错。
times = frame_times(task.output)
steps = [round((times[i] - times[i - 1]) * 1000) for i in range(1, len(times))]
odd = [(i, s) for i, s in enumerate(steps, start=1) if abs(s - 40) > 2]
check("替换成片：每一帧间隔都是 40ms（没有拉长的重复帧）", odd, [])

print("\n--- F. 端到端替换（换成长度不同的片段）：第 25-34 帧换成 15 帧片段 ---")
CLIP2 = str(WORK / "长替换片段.mp4")
run([
    FFMPEG, "-y", "-loglevel", "error", "-nostdin",
    "-f", "lavfi", "-i", f"color=c=black:s={SIZE}x{SIZE}:r={FPS}:d=0.6",
    "-f", "lavfi", "-i", "sine=frequency=660:duration=0.6",
    "-vf", "format=gray,geq=lum='171'",
    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "gray",
    "-g", str(FPS), "-c:a", "aac", "-shortest", CLIP2,
])
mark2 = frame_indices(CLIP2)[0]
OUT2 = str(WORK / "替换成片2.mp4")
plan2 = app.build_replace_plan(ORIG, CLIP2, "00:00:01:00", "00:00:01:10", OUT2, mode="exact")
dummy2 = []
app._launch_task = lambda t, single=True, background=True: dummy2.append(t)
task2 = app.start_replace(plan2)
app._launch_task = vm.VideoMergerApp._launch_task.__get__(app)
app._launch_task(task2, single=True, background=False)
deadline = time.time() + 180
while time.time() < deadline:
    root.update()
    if task2.status in ("完成", "完成·自检异常", "失败", "已取消"):
        break
    time.sleep(0.05)
for _ in range(5):
    root.update()
    time.sleep(0.02)

check("长片段替换：完成", task2.status, "完成")
if task2.status != "完成":
    print("失败原因：", task2.error)
out2 = frame_indices(task2.output)
expect2 = list(range(0, 25)) + [mark2] * 15 + list(range(35, 75))
print(f"成片：{len(out2)} 帧 → 22-42 {out2[22:42]}")
check("长片段替换：逐帧与预期一致", out2, expect2)
check("长片段替换：总帧数 80（原来 75 帧，换掉 10 帧、塞进 15 帧）", len(out2), 80)
times2 = frame_times(task2.output)
steps2 = [round((times2[i] - times2[i - 1]) * 1000) for i in range(1, len(times2))]
check("长片段替换：每一帧间隔都是 40ms",
      [(i, s) for i, s in enumerate(steps2, start=1) if abs(s - 40) > 2], [])

print("\n" + "=" * 50)
print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
