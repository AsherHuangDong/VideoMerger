# -*- coding: utf-8 -*-
"""第十一轮发布回归：三档 DPI 主窗离屏截图取证（不进 mainloop、不占前台）。

对 1.0 / 1.25 / 1.5 三档 ``tk scaling`` 各建一次主窗，用 PrintWindow 把客户区
抓到 ``C:\\Users\\Public\\release-r11\\vm\\shot-<scale>.png``。窗口移到离屏坐标，
不抢用户桌面；本脚本不注册进全量回归（仅发布取证用）。
"""
import os
import sys
import tempfile
import ctypes
import tkinter as tk
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r11_shot_{os.getpid()}.json")

EVIDENCE = Path(r"C:\Users\Public\release-r11\vm")
EVIDENCE.mkdir(parents=True, exist_ok=True)

import video_merger as vm  # noqa: E402

try:
    import win32gui  # noqa: E402
    import win32ui  # noqa: E402
    from PIL import Image  # noqa: E402
except ImportError as exc:  # noqa: BLE001
    print(f"抓图依赖缺失：{exc}")
    sys.exit(2)


def stub_dialogs() -> None:
    vm.filedialog.askopenfilenames = lambda **k: ()
    vm.filedialog.askdirectory = lambda **k: ""
    vm.filedialog.asksaveasfilename = lambda **k: ""
    vm.messagebox.showinfo = lambda *a, **k: None
    vm.messagebox.showwarning = lambda *a, **k: None
    vm.messagebox.showerror = lambda *a, **k: None
    vm.messagebox.askyesno = lambda *a, **k: True
    vm.save_config = lambda *a, **k: None


def capture_window(hwnd: int, path: Path) -> tuple[int, int]:
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc_dc, w, h)
    save_dc.SelectObject(bmp)
    # PW_RENDERFULLCONTENT = 2：走 WM_PRINT 抓完整内容
    ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
    info = bmp.GetInfo()
    bits = bmp.GetBitmapBits(True)
    img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]),
                           bits, "raw", "BGRX", 0, 1)
    img.save(str(path))
    # 释放 GDI
    win32gui.DeleteObject(bmp.GetHandle())
    save_dc.DeleteDC()
    mfc_dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hwnd_dc)
    return w, h


def main() -> int:
    stub_dialogs()
    for scale in (1.0, 1.25, 1.5):
        root = tk.Tk()
        # 离屏定位，避免抢前台
        root.geometry("1196x760+3000+3000")
        root.withdraw()
        if scale != 1.0:
            root.tk.call("tk", "scaling", scale)
        app = vm.VideoMergerApp(root)
        root.deiconify()
        root.update_idletasks()
        root.update()
        root.update_idletasks()
        hwnd = int(root.winfo_id())
        out = EVIDENCE / f"shot-{scale}.png"
        w, h = capture_window(hwnd, out)
        size = out.stat().st_size
        print(f"scale={scale} -> {out.name} {w}x{h} {size}B", flush=True)
        app.on_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
