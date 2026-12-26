# -*- coding: utf-8 -*-
"""回归测试：concat 清单显式 duration 钉死段尾，消除容器尾部挂尾累积。

背景（真实事故）：一批 20 段素材合并后，视频流比音频流长约 0.73 s，从头对齐后
声音逐步超前、越往后越不同步。根因是 concat 纯文件列表按容器时长铺段，而 MP4
容器尾部常比真实流多挂 12~33 ms 的尾帧/包，逐段拼接后这些挂尾在接缝处累积。
write_concat_list 为每段写入双流较长者的 duration，把段尾钉在真实流时长上；
流复制仍逐帧保留，不丢帧、不截断音频。

这里用两段带音频的合成素材端到端合并，断言：
1. 清单每段都带 duration，取值为该段视频/音频流较长者；
2. 成片视频时长贴合源视频流总和（不累积容器挂尾）；
3. 帧数守恒，接缝没有被拉大的间隙；
4. 成片音视频时长差保持在很小范围。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, r"D:\tools\VideoMerger")

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_concat_{os.getpid()}.json")

import merge_core as mc  # noqa: E402
from merge_core import probe  # noqa: E402

FFMPEG = r"D:\ffmpeg-8.0.1-full_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-8.0.1-full_build\bin\ffprobe.exe"
WORK = Path(tempfile.mkdtemp(prefix="vm_concat_dur_"))
OKS, FAILS = [], []


def check(label, cond, detail=""):
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("ffmpeg 失败：", " ".join(map(str, cmd)), r.stderr[-800:])
        raise SystemExit(1)


def make_clip(path, seconds, color, audio_seconds=None):
    a_sec = seconds if audio_seconds is None else audio_seconds
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-nostdin",
           "-f", "lavfi", "-i", f"color=c={color}:s=640x360:r=25:d={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={a_sec}",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k"]
    if audio_seconds is None:
        cmd.append("-shortest")
    cmd.append(str(path))
    run(cmd)


def pack_pts(stream_kind):
    o = subprocess.run([FFPROBE, "-v", "error", "-select_streams", f"{stream_kind}:0",
                        "-show_packets", "-of", "json", OUT],
                       capture_output=True, text=True, encoding="utf-8").stdout
    d = __import__("json").loads(o)
    return sorted(float(p["pts_time"]) for p in d["packets"] if "pts_time" in p)


A = WORK / "a.mp4"
B = WORK / "b.mp4"
make_clip(A, 3.0, "red")
make_clip(B, 3.0, "blue")
paths = [str(A), str(B)]
infos = [probe(p, FFPROBE) for p in paths]
src_v = sum(i.video_duration for i in infos)
src_a = sum(i.audio_duration or 0 for i in infos)
src_frames = sum(i.real_frames or i.frame_count or 0 for i in infos)

list_path = WORK / "concat.txt"
mc.write_concat_list(paths, str(list_path), [i.video_duration for i in infos], infos=infos)

listing = Path(list_path).read_text(encoding="utf-8")
dur_lines = [ln for ln in listing.splitlines() if ln.startswith("duration ")]
check("清单每段都写了 duration", len(dur_lines) == 2, dur_lines)

OUT = WORK / "merged.mp4"
run(mc.build_copy_cmd(str(OUT), FFMPEG, str(list_path)))
out = probe(str(OUT), FFPROBE, count_packets=True)

check("成片视频时长贴合源视频流总和（<0.15s）",
      abs(out.video_duration - src_v) < 0.15,
      f"成片 {out.video_duration:.3f} vs 源 {src_v:.3f}")
check("帧数守恒", (out.real_frames or out.frame_count) == src_frames,
      f"成片 {out.real_frames} vs 源 {src_frames}")
check("音视频时长差很小（<0.2s）",
      abs(out.video_duration - (out.audio_duration or 0)) < 0.2,
      f"V-A={out.video_duration - (out.audio_duration or 0):.3f}")

vpts = pack_pts("v")
gaps = [vpts[i + 1] - vpts[i] for i in range(len(vpts) - 1)]
max_gap = max(gaps) if gaps else 0.0
check("接缝没有被拉大的间隙（<50ms）", max_gap < 0.05, f"最大间隔 {max_gap * 1000:.1f}ms")

# 专项：音频流比视频流长时，清单 duration 必须钉在视频流时长上，
# 不能取 max(视频,音频)，否则视频段尾会被音频拖长挂空并逐段累积。
C = WORK / "c.mp4"
make_clip(C, 2.0, "green", audio_seconds=2.4)
cinfo = probe(str(C), FFPROBE)
clist = WORK / "concat_av.txt"
mc.write_concat_list([str(C)], str(clist), [cinfo.video_duration], infos=[cinfo])
clines = [ln.split()[1] for ln in Path(clist).read_text(encoding="utf-8").splitlines()
          if ln.startswith("duration ")]
c_dur = float(clines[0])
check("音频偏长时 duration 取视频流时长",
      abs(c_dur - cinfo.video_duration) < 0.05,
      f"duration={c_dur:.3f} 视频={cinfo.video_duration:.3f} 音频={cinfo.audio_duration:.3f}")
check("duration 未被音频时长拖长",
      c_dur < (cinfo.audio_duration or 0) - 0.05,
      f"duration={c_dur:.3f} 音频={cinfo.audio_duration:.3f}")

# 专项：预期时长不能拿容器声明时长求和。MP4 尾部常挂几十毫秒垫片/音频包，
# 完好段若按容器时长累计，20 段会把预期抬高 1 秒以上，帧数守恒的成片被误判
# “时长不符”。完好段按视频流真实时长求和；截断段才保留容器空档模型。
def make_info(video_dur, fmt_dur, audio_dur=0.0, truncated=False):
    info = mc.MediaInfo(
        path="x.mp4", duration=video_dur, width=640, height=360,
        video_codec="h264", audio_codec="aac", fps=30.0, pix_fmt="yuv420p",
        sample_rate=48000, channels=2, format_duration=fmt_dur,
        video_duration=video_dur, audio_duration=audio_dur, frame_count=0,
        avg_fps=30.0)
    info.truncated = truncated
    return info


good_a = make_info(396.17, 396.20)
good_b = make_info(430.03, 430.10)
exp_good = mc.expected_output_duration([good_a, good_b])
check("完好段预期按视频流时长求和",
      abs(exp_good - (396.17 + 430.03)) < 0.05, f"{exp_good:.3f}")
check("完好段预期未被容器垫片抬高",
      exp_good < (396.20 + 430.10) - 0.05, f"{exp_good:.3f}")
check("单段返回真实视频时长",
      abs(mc.expected_output_duration([good_a]) - 396.17) < 0.05,
      f"{mc.expected_output_duration([good_a]):.3f}")

broken = make_info(100.0, 120.0, truncated=True)
good_c = make_info(200.0, 200.10)
exp_broken = mc.expected_output_duration([broken, good_c])
check("截断段前 N-1 仍按容器时长留空档",
      abs(exp_broken - (120.0 + 200.0)) < 0.05, f"{exp_broken:.3f}")

print(f"\n结果：{len(OKS)} 通过 / {len(FAILS)} 失败；工作目录 {WORK}")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
