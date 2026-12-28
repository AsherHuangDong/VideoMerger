# -*- coding: utf-8 -*-
"""P1-4 命名预览：批量候选名的重名 / 非法字符预检 + 窗口冒烟。

纯函数 ``scan_name_candidates`` 落在 merge_core；``_name_preview_candidates``
取数与 ``open_name_preview`` 窗口在下方 GUI 冒烟用例里走真实代码。
"""
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_preview_{os.getpid()}.json")

from merge_core import scan_name_candidates  # noqa: E402

bad = 0


def check(label: str, got, expect) -> None:
    global bad
    ok = got == expect
    bad += 0 if ok else 1
    print(f"{'OK ' if ok else '!! '}{label:34} -> {got!r}  (期望 {expect!r})")


print("=== 重名标注（去扩展名、不区分大小写） ===")
res = scan_name_candidates([
    "F:/girls/小姨你好香1-20.mp4",
    "F:/girls/小姨你好香1-20.mp4",
    "F:/girls/小姨你好香21-40.mp4",
])
check("项数与入参一致", len(res), 3)
check("同名两项标重名", [r["duplicate"] for r in res], [True, True, False])
check("stem 不含扩展名", [r["stem"] for r in res],
      ["小姨你好香1-20", "小姨你好香1-20", "小姨你好香21-40"])

res_ci = scan_name_candidates([
    "F:/girls/Series1.mp4", "F:/girls/series1.mp4", "F:/girls/Series2.mp4"])
check("大小写不同也算重名", [r["duplicate"] for r in res_ci], [True, True, False])

print()
print("=== 非法字符标注 ===")
res_il = scan_name_candidates([
    "F:/girls/正常.mp4", "F:/girls/剧<名>:A.mp4", "F:/girls/a|b?.mp4"])
check("非法字符被识别", [r["illegal"] for r in res_il], [False, True, True])
check("合法名不报错", [r["duplicate"] for r in res_il], [False, False, False])

print()
print("=== 空列表与空名 ===")
check("空列表返回空", scan_name_candidates([]), [])
res_empty = scan_name_candidates(["F:/girls/.mp4"])
check("空 stem 不算重名也不算非法",
      (res_empty[0]["duplicate"], res_empty[0]["illegal"]), (False, False))

# ---------------- GUI 冒烟 ----------------
import video_merger as vm  # noqa: E402

vm.filedialog.askopenfilenames = lambda **k: ()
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
WORK = Path(tempfile.mkdtemp(prefix="vm_preview_"))
OUT = WORK / "out"
OUT.mkdir()


def make(name):
    p = WORK / name
    p.write_bytes(b"\0")
    return str(p)


app = vm.VideoMergerApp(root)
app.output_dir_var.set(str(OUT))
app.mode_var.set("lossless")
app.archive_var.set(False)

# 两组素材：A 组、B 组，外加一个已入队任务，构成可对照的候选集
a = [make(f"A{i:02d}.mp4") for i in range(1, 4)]
b = [make(f"B{i:02d}.mp4") for i in range(1, 3)]
app.paths = a + b
cands = app._name_preview_candidates()
print(f"     候选: {[c[1] for c in cands]}")
check("两组素材拆成 2 个当前候选", len(cands), 2)

# 手动造一个与 A 组候选同名的队列任务，应被标为重名
fake = vm.MergeTask(
    paths=[a[0]], names=[Path(a[0]).name], output=str(OUT / "A1-3.mp4"),
    mode="lossless", crf=0, preset="medium", use_nvenc=False, base_spec={},
    reencoded=[], flags=[], infos=[], source_size=0, expected_duration=0.0,
    expected_frames=0, ssd_enabled=False, ssd_dir="", ffmpeg="", ffprobe="",
    label="A1-3.mp4")
app.tasks.append(fake)
cands = app._name_preview_candidates()
check("队列任务并入候选", len(cands), 3)

app.open_name_preview()
root.update_idletasks()
check("预览窗口已创建", app.name_preview_win is not None, True)
# 找到树控件
def find_tree(w):
    for c in w.winfo_children():
        if c.winfo_class() == "Treeview":
            return c
        found = find_tree(c)
        if found:
            return found
    return None

ptree = find_tree(app.name_preview_win)
check("预览表已生成 3 行", len(ptree.get_children()), 3)
statuses = [ptree.set(iid, "status") for iid in ptree.get_children()]
print(f"     状态: {statuses}")
check("重名项被标出", statuses.count("重名"), 2)
check("其余候选正常", len([s for s in statuses if s == "正常"]), 1)

app.name_preview_win.destroy()
app.name_preview_win = None
root.destroy()

print()
print(f"失败 {bad} 项")
sys.exit(1 if bad else 0)
