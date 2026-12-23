# -*- coding: utf-8 -*-
"""端到端验证：真 ffmpeg + 真视频，跑完整合并流程，检查最终产物文件名。"""
import sys
import time
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")
# 队列持久化隔离：测试各跑各的 tasks.json，不碰真实队列
import os
import tempfile
os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_test_{os.getpid()}.json")

import video_merger as vm

# 自动删素材会连测试素材一起删掉（还影响下一轮），测试里一律关掉
vm.VideoMergerApp._auto_delete_sources = lambda self, task, verified: None

SRC = Path(r"D:\vm_e2e\src")
OUT = Path(r"D:\vm_e2e\out")
OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob("*"):
    f.unlink()

# 测试素材自备：没有就现造 3 个 1 秒的小视频
if not list(SRC.glob("*.mp4")):
    import subprocess
    SRC.mkdir(parents=True, exist_ok=True)
    ff = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
    for i in (1, 2, 3):
        subprocess.run([
            ff, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(SRC / f"剧名0{i}.mp4"),
        ], check=True)
    print("已生成测试素材:", [f.name for f in SRC.glob("*.mp4")], flush=True)

vm.filedialog.askopenfilenames = lambda **k: ()
vm.filedialog.askdirectory = lambda **k: ""
vm.filedialog.asksaveasfilename = lambda **k: ""
vm.messagebox.showinfo = lambda *a, **k: print("   [INFO]", a, flush=True)
vm.messagebox.showwarning = lambda *a, **k: print("   [WARN]", a, flush=True)
vm.messagebox.showerror = lambda *a, **k: print("   [ERROR]", a, flush=True)
vm.messagebox.askyesno = lambda *a, **k: True
# 探测必须真实完成：合并前有守卫，素材没体检结果会拦住操作。
# 这里用同步版替换异步的 start_probe（测试不跑事件循环）。
import merge_core as _mc

FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"


def _sync_probe(self):
    for p in self.paths:
        try:
            self.infos[p] = _mc.probe(p, FFPROBE)
        except Exception as exc:  # noqa: BLE001
            self.probe_errors[p] = str(exc)
        sig = _mc.file_signature(p)
        if sig is not None:
            self.probe_signatures[p] = sig
    self.refresh_list()


vm.VideoMergerApp.start_probe = _sync_probe
vm.VideoMergerApp._show_precheck = lambda self, *a, **k: True
vm.VideoMergerApp.confirm_truncated_sources = lambda self, *a, **k: True

root = tk.Tk()
root.withdraw()
app = vm.VideoMergerApp(root)
app.output_dir_var.set(str(OUT))
app.unify_output_var.set(True)
app.mode_var.set("lossless")

videos = sorted(str(p) for p in SRC.glob("*.mp4"))
app.paths = list(videos)
app.start_probe()
app.set_output_path(app.default_output_path())
print("默认输出名:", Path(app.output_var.get()).name, flush=True)

app.start_merge()
print("start_merge 已返回, busy =", getattr(app, "busy", None), flush=True)

# 必须让主线程真正进入 mainloop：worker 线程要靠 root.after() 回调主线程，
# 否则 tkinter 会报 "main thread is not in main loop"。
deadline = time.time() + 180


def poll():
    if getattr(app, "busy", False) and time.time() < deadline:
        root.after(300, poll)
        return
    root.quit()


root.after(300, poll)
root.mainloop()
root.update()

# 取应用内日志
try:
    log_text = app.log_text.get("1.0", tk.END) if hasattr(app, "log_text") else ""
except Exception:
    log_text = ""
if log_text:
    print("--- 应用日志 ---")
    print(log_text.strip())

print("--- 输出目录 ---")
for f in sorted(OUT.glob("*")):
    print(f"  {f.name}  ({f.stat().st_size} 字节)", flush=True)

target = OUT / "剧名1-3.mp4"
rc = 0
if target.exists():
    print(f"\n结果: OK  产物 {target.name}，{target.stat().st_size} 字节")
else:
    print("\n结果: FAIL  产物不存在，实际产物：", [f.name for f in OUT.glob("*")])
    rc = 1

# ================= 第二轮：用户手动改名后合并，产物必须用用户名字 =================
print("\n===== 第二轮：用户手动改输出名 =====", flush=True)
for f in OUT.glob("*"):
    f.unlink()

app2 = vm.VideoMergerApp(root)
app2.output_dir_var.set(str(OUT))
app2.unify_output_var.set(True)
app2.mode_var.set("lossless")
app2.paths = list(videos)
app2.start_probe()
app2.set_output_path(app2.default_output_path())
print("自动名:", Path(app2.output_var.get()).name, flush=True)

# 用户在输出框里亲手改成自己的名字
app2.output_var.set(str(OUT / "我的剧集合集.mp4"))
app2._on_output_edited()
print("用户改为:", Path(app2.output_var.get()).name,
      "| 是否自定义:", app2.output_path_is_custom(), flush=True)

# 加文件 / 切模式 / 换目录都不该覆盖它
app2.paths = []
app2.add_files.__self__  # noqa
STUB_FILES = list(videos)
vm.filedialog.askopenfilenames = lambda **k: tuple(STUB_FILES)
app2.add_files()
app2.mode_var.set("h264")
app2.update_mode_state()
print("加文件+切模式后:", Path(app2.output_var.get()).name,
      "| 是否自定义:", app2.output_path_is_custom(), flush=True)

app2.mode_var.set("lossless")
app2.update_mode_state()
app2.start_merge()

deadline2 = time.time() + 180


def poll2():
    if getattr(app2, "busy", False) and time.time() < deadline2:
        root.after(300, poll2)
        return
    root.quit()


root.after(300, poll2)
root.mainloop()
root.update()

print("--- 输出目录 ---")
for f in sorted(OUT.glob("*")):
    print(f"  {f.name}  ({f.stat().st_size} 字节)", flush=True)

custom = OUT / "我的剧集合集.mp4"
if custom.exists():
    print(f"\n结果: OK  用户自定义名生效，产物 {custom.name}")
else:
    print("\n结果: FAIL  产物没有使用用户自定义名，实际产物：",
          [f.name for f in OUT.glob("*")])
    rc = 1

# ================= 第三轮：「第N集」命名，产物名同样统一为 剧名xx-xx =================
print("\n===== 第三轮：第N集 命名 =====", flush=True)
for f in OUT.glob("*"):
    f.unlink()

dia_src = SRC / "dia"
dia_src.mkdir(parents=True, exist_ok=True)
if not list(dia_src.glob("*.mp4")):
    import subprocess
    ff = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
    for i in (1, 2, 3):
        subprocess.run([
            ff, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(dia_src / f"剧名第{i:02d}集.mp4"),
        ], check=True)

dia_videos = sorted(str(p) for p in dia_src.glob("*.mp4"))
app3 = vm.VideoMergerApp(root)
app3.output_dir_var.set(str(OUT))
app3.unify_output_var.set(True)
app3.mode_var.set("lossless")
app3.paths = list(dia_videos)
app3.start_probe()
app3.set_output_path(app3.default_output_path())
print("自动名:", Path(app3.output_var.get()).name, flush=True)
app3.start_merge()

deadline3 = time.time() + 180


def poll3():
    if getattr(app3, "busy", False) and time.time() < deadline3:
        root.after(300, poll3)
        return
    root.quit()


root.after(300, poll3)
root.mainloop()
root.update()

print("--- 输出目录 ---")
for f in sorted(OUT.glob("*")):
    print(f"  {f.name}  ({f.stat().st_size} 字节)", flush=True)

dia_target = OUT / "剧名1-3.mp4"
if dia_target.exists():
    print(f"\n结果: OK  「第N集」产物统一为 {dia_target.name}")
else:
    print("\n结果: FAIL  实际产物：", [f.name for f in OUT.glob("*")])
    rc = 1

root.destroy()
sys.exit(rc)
