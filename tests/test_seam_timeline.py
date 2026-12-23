# -*- coding: utf-8 -*-
"""回归测试：素材中途换分辨率时，重编码不能把后段时间戳压扁。

背景（真实事故）：用户的 ``我的系统好像有点不正经1-13.mp4`` 是 13 集拼出来的
文件，前 45514 帧 1056x1888，之后是 704x1248、720x1280。FFmpeg 一看到画面
尺寸变了就会重建整条滤镜链，``setpts=PTS-STARTPTS`` 的 STARTPTS 和
``setpts=N/FRAME_RATE/TB`` 的 N 都会跟着重启，接缝之后每一帧的时间戳只剩
1/90000 秒，成片把 3487 秒报成 1517 秒，合并结果凭空少了 1970 秒。

这里用两段尺寸不同的合成素材拼成同样的"接缝文件"，验证：
1. 重编码命令不再含有任何 setpts（视频）；
2. 重编码后的时长和帧数与源一致（接缝之后没有被压扁）；
3. ``prepare_selective`` 遇到长度对不上的产物会当场报错，而不是放到成片里。
"""
import dataclasses
import subprocess
import sys
import tempfile
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import merge_core as mc

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{proc.stderr[-800:]}")
    return proc


WORK = Path(tempfile.mkdtemp(prefix="vm_seam_test_"))
print("工作目录:", WORK)


def make_clip(path, w, h, seconds, color):
    run([FFMPEG, "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:r=30:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)])


def build_seam(path, pieces):
    """把尺寸不同的几段用流复制拼成一个文件 —— 时间戳连续，但尺寸中途变。"""
    listing = WORK / "concat.txt"
    listing.write_text(
        "".join(f"file '{p.as_posix()}'\n" for p in pieces), encoding="utf-8")
    run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", str(path)])


a = WORK / "a.mp4"
b = WORK / "b.mp4"
c = WORK / "c.mp4"
make_clip(a, 640, 360, 2, "red")
make_clip(b, 480, 270, 2, "green")
make_clip(c, 640, 360, 2, "blue")
seam = WORK / "seam.mp4"
build_seam(seam, [a, b, c])

seam_info = mc.probe(str(seam), FFPROBE)
print(f"\n接缝素材：{seam_info.width}x{seam_info.height} "
      f"视频 {seam_info.video_duration:.2f}s 容器 {seam_info.format_duration:.2f}s")

print("\n[1] 重编码命令里不能有视频 setpts")
base = {
    "codec": "h264", "fps": 30.0, "pix_fmt": "yuv420p",
    "time_base": "1/90000", "width": 640, "height": 360,
}
cmd = mc.build_single_reencode_cmd(
    str(seam), str(WORK / "out.mp4"), FFMPEG, base, crf=28,
    preset="ultrafast", src_fps=30.0, scale_mode="canvas",
)
vf = cmd[cmd.index("-vf") + 1]
check("滤镜链里没有 setpts", "setpts" not in vf, vf)
check("滤镜链保留了 canvas 缩放+补边",
      "force_original_aspect_ratio=decrease" in vf and "pad=640:360" in vf, vf)
check("保留 passthrough 不重排帧", "-fps_mode" in cmd and "passthrough" in cmd)

print("\n[2] 重编码后的时长/帧数必须和源一致")
out = WORK / "out.mp4"
res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
check("重编码成功", res.returncode == 0, (res.stderr or "")[-400:])
if res.returncode == 0:
    out_info = mc.probe(str(out), FFPROBE)
    delta = abs(out_info.video_duration - seam_info.video_duration)
    print(f"  源 {seam_info.video_duration:.2f}s -> 出 {out_info.video_duration:.2f}s "
          f"(差 {delta:.2f}s)")
    check("时长没被压扁（差 < 0.2s）", delta < 0.2,
          f"差 {delta:.2f}s")
    src_frames = round(seam_info.video_duration * 30)
    out_frames = round(out_info.video_duration * 30)
    check("帧数一致", abs(out_frames - src_frames) <= 2,
          f"{src_frames} -> {out_frames}")

print("\n[3] prepare_selective 对长度不符的产物必须报错")
real_probe = mc.probe


def lying_probe(path, ffprobe):
    info = real_probe(path, ffprobe)
    if str(path).endswith("_fix.mp4"):
        # 模拟"时间轴被压扁"的产物：帧数还在，时长只剩三分之一
        return dataclasses.replace(info, video_duration=info.video_duration / 3)
    return info


mc.probe = lying_probe
try:
    try:
        mc.prepare_selective(
            [str(seam)], [seam_info], FFMPEG, FFPROBE, base,
            crf=28, preset="ultrafast", scale_mode="canvas", force_all=True,
        )
        check("长度不符时抛错", False, "没有抛错")
    except RuntimeError as exc:
        text = str(exc)
        check("长度不符时抛错", "长度不对" in text, text[:200])
        check("错误信息给出文件名", "seam.mp4" in text, text[:200])
finally:
    mc.probe = real_probe

print(f"\n结果：{PASS} 项通过，{FAIL} 项失败")
print("工作目录保留:", WORK)
if FAIL:
    sys.exit(1)
