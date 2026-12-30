# -*- coding: utf-8 -*-
"""第十一轮发布回归：冷启动新 exe，核对标题栏版本号（不进 mainloop 取证）。

启动 ``dist\\VideoMerger.exe``，轮询枚举顶层窗口匹配标题含 ``0.2.9``，
记录窗口标题与启动耗时；取证后结束进程树。结果写入
``C:\\Users\\Public\\release-r11\\vm\\cold-start.json``。
"""
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "VideoMerger.exe"
EVIDENCE = Path(r"C:\Users\Public\release-r11\vm")
EVIDENCE.mkdir(parents=True, exist_ok=True)

user32 = ctypes.windll.user32
EnumWindows = user32.EnumWindows
GetWindowTextW = user32.GetWindowTextW
GetWindowTextLengthW = user32.GetWindowTextLengthW
IsWindowVisible = user32.IsWindowVisible
GetWindowThreadProcessId = user32.GetWindowThreadProcessId


def _enum_hwnds() -> list[int]:
    hwnds: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)

    def _cb(hwnd, _lparam):
        hwnds.append(hwnd)
        return True

    EnumWindows(WNDENUMPROC(_cb), 0)
    return hwnds


def all_titles() -> list[str]:
    out: list[str] = []
    for hwnd in _enum_hwnds():
        buf_len = GetWindowTextLengthW(hwnd)
        if buf_len <= 0:
            continue
        buf = ctypes.create_unicode_buffer(buf_len + 1)
        GetWindowTextW(hwnd, buf, buf_len + 1)
        if buf.value:
            out.append(buf.value)
    return out


def main() -> int:
    if not EXE.is_file():
        print(f"找不到 exe：{EXE}")
        return 2

    proc = subprocess.Popen([str(EXE)], cwd=str(EXE.parent))
    started = time.monotonic()
    matched: str | None = None
    titles: list[str] = []
    deadline = started + 20.0
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            titles = all_titles()
            matched = next((t for t in titles if "0.2.9" in t), None)
            if matched:
                break
            time.sleep(0.4)
    finally:
        # 结束整棵进程树（bootloader + 应用子进程）
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True)
        try:
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()

    elapsed = round(time.monotonic() - started, 3)
    result = {
        "exe": str(EXE),
        "pid": proc.pid,
        "matched_title": matched,
        "all_titles": titles,
        "startup_elapsed_s": elapsed,
        "version_ok": matched is not None and "0.2.9" in (matched or ""),
    }
    (EVIDENCE / "cold-start.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["version_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
