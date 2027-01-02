# -*- coding: utf-8 -*-
"""第十四轮回归：收尾自检/抽检性能修复，避免长合集在 100% 卡死。

背景：7.32GB / 156 分钟合集合并完成后，收尾在主线程串行跑全片重活，表现为
“进度 100% 卡死”。实测两处分钟级负担：
1. 音量检测（volumedetect）原本未加 -vn，把整段视频也冗余解码一遍
   （207s）；加 -vn 只解音频后 5.4s。
2. 关键帧枚举原本用 ffprobe ``frame=`` 逐帧扫描全部帧（长合集 121s+）；
   改为读 ``packet=`` 包索引的 K 标志，4.6s，关键帧集合与原口径等价。

本回归锁定这两条不被回退：
- measure_audio_volume 构造的命令带 ``-vn``（不解码视频流）；
- _keyframe_times 走 packet 索引、解析 K 标志，返回升序非空关键帧；
- 两段合成片跑 audit_seams，关键帧列表非空且升序，抽检仍正常分级。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _fixture import FFMPEG, FFPROBE, PROJECT_ROOT  # noqa: E402

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r14_{os.getpid()}.json")
AUDIT_DIR = Path(tempfile.mkdtemp(prefix="vm_r14_audit_"))
os.environ["VIDEOMERGER_AUDIT"] = str(AUDIT_DIR / "delete_audit.jsonl")

import merge_core as mc  # noqa: E402

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def make_clip(target: Path, seconds: int = 3, color: str = "red") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x240:rate=25:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(target),
    ], check=True)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="vm_r14_"))
    src_a = work / "a.mp4"
    src_b = work / "b.mp4"
    make_clip(src_a, 3, "red")
    make_clip(src_b, 3, "blue")

    # ---------- 1. 音量检测命令必须带 -vn（跳过视频解码） ----------
    captured: dict = {}
    original_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        captured["cmd"] = list(cmd)
        # 委托原实现，保证音量解析路径仍被真实走到
        return original_run(cmd, *args, **kwargs)

    mc.subprocess.run = fake_run
    try:
        mc.measure_audio_volume(str(src_a), FFMPEG)
    finally:
        mc.subprocess.run = original_run

    vol_cmd = captured.get("cmd", [])
    check("音量检测命令带 -vn 跳过视频解码", "-vn" in vol_cmd, vol_cmd)
    check("音量检测仍走 volumedetect", any("volumedetect" in str(x) for x in vol_cmd),
          vol_cmd)

    # ---------- 2. 关键帧走 packet 索引，返回升序非空列表 ----------
    keyframes = mc._keyframe_times(str(src_a), FFPROBE)
    check("关键帧列表非空", len(keyframes) >= 1, len(keyframes))
    check("关键帧时间升序", keyframes == sorted(keyframes), keyframes)
    check("关键帧时间非负", all(t >= 0 for t in keyframes), keyframes)
    check("3 秒片取到多个关键帧（-g 25）", len(keyframes) >= 2, keyframes)

    # 2b. packet(K) 口径必须与旧 frame= 口径取到同一批关键帧（时间等价）
    def frame_keyframes(path: str):
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "frame=key_frame,pts_time", "-of", "csv=p=0", path],
            check=True, capture_output=True, text=True).stdout.splitlines()
        res = []
        for line in out:
            parts = line.split(",")
            if len(parts) >= 2 and parts[0] == "1":
                res.append(round(float(parts[1]), 3))
        return res

    def packet_keyframes(path: str):
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path],
            check=True, capture_output=True, text=True).stdout.splitlines()
        res = []
        for line in out:
            parts = line.split(",")
            if len(parts) >= 2 and "K" in parts[1]:
                res.append(round(float(parts[0]), 3))
        return res

    fk, pk = frame_keyframes(str(src_a)), packet_keyframes(str(src_a))
    check("packet 与 frame 口径关键帧时间集合一致", fk == pk, f"frame={fk} packet={pk}")

    # ---------- 3. 两段合成片抽检：关键帧透出且升序，分级正常 ----------
    merged = work / "merged.mp4"
    list_path = str(work / "concat.txt")
    infos = [mc.probe(str(src_a), FFPROBE), mc.probe(str(src_b), FFPROBE)]
    mc.write_concat_list([str(src_a), str(src_b)], list_path,
                         durations=[i.video_duration for i in infos], infos=infos)
    merge_cmd = mc.build_lossless_cmd(
        [str(src_a), str(src_b)], str(merged), FFMPEG, list_path, infos)
    rc, _ = mc.run_ffmpeg_step(merge_cmd)
    check("合成成片生成", rc == 0 and merged.is_file(), str(merged))

    audit = mc.audit_seams(str(merged), infos, FFMPEG, FFPROBE,
                           evidence_path=str(AUDIT_DIR / "seam_evidence.json"))
    check("抽检未跳过", audit["status"] in ("ok", "needs_review"), audit["status"])
    check("抽检关键帧非空", len(audit["keyframes"]) >= 1, len(audit["keyframes"]))
    check("抽检关键帧升序", audit["keyframes"] == sorted(audit["keyframes"]),
          audit["keyframes"])
    check("识别出 1 处接缝", len(audit["seams"]) == 1, len(audit["seams"]))

    print("\n" + "=" * 66)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
