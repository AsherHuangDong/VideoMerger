# -*- coding: utf-8 -*-
"""回归测试：兼容标签与轨 disposition 兜底。

容器建议纯函数、附加轨路径编码推断、混流 default disposition、HEVC MP4 hvc1 标记。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import merge_core as mc  # noqa: E402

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


# 1. 容器建议：常规 aac + srt 可进 MP4
ok_tracks = [
    {"kind": "audio", "codec": "aac"},
    {"kind": "subtitle", "codec": "subrip"},
]
res = mc.suggest_output_container(ok_tracks, "mp4")
check("常规轨保留 MP4", res["container"] == "mp4" and res["issues"] == [], res)

# 2. Opus 音频不宜流复制进 MP4 → 建议 MKV
opus_tracks = [{"kind": "audio", "codec": "opus"}]
res = mc.suggest_output_container(opus_tracks, "mp4")
check("Opus 建议 MKV", res["container"] == "mkv" and res["issues"], res)

# 3. 图片字幕不能进 MP4 → 建议 MKV
pgs_tracks = [{"kind": "subtitle", "codec": "pgssub"}]
res = mc.suggest_output_container(pgs_tracks, "mp4")
check("PGS 字幕建议 MKV", res["container"] == "mkv" and res["issues"], res)

# 4. 偏好已是 MKV 不再判
res = mc.suggest_output_container(opus_tracks, "mkv")
check("MKV 偏好直接保留", res["container"] == "mkv" and res["issues"] == [], res)

# 5. 路径后缀 → 轨编码推断
audio_paths = ["a.opus", "b.aac", "c.mp3", "d.flac"]
audio_tracks = mc.tracks_from_paths(audio_paths, "audio")
check("音频后缀映射",
      [t["codec"] for t in audio_tracks] == ["opus", "aac", "mp3", "flac"], audio_tracks)
sub_paths = ["x.srt", "y.ass", "z.pgs"]
sub_tracks = mc.tracks_from_paths(sub_paths, "subtitle")
check("字幕后缀映射",
      [t["codec"] for t in sub_tracks] == ["subrip", "ass", "pgssub"], sub_tracks)

# 6. 混流命令首轨 default disposition
mux = mc.build_mux_tracks_cmd(
    "v.mp4", "o.mp4", "ffmpeg",
    audio_extras=["a.m4a"], subtitle_extras=["s.srt"])
check("混流首音轨标 default", "-disposition:a:0" in mux and "default" in mux, mux)
check("混流首字幕标 default", "-disposition:s:0" in mux, mux)

mux_plain = mc.build_mux_tracks_cmd("v.mp4", "o.mp4", "ffmpeg")
check("无附加轨不标字幕 default", "-disposition:s:0" not in mux_plain, mux_plain)

# 7. HEVC 进 MP4 打 hvc1 兼容标记
base = {"codec": "hevc", "fps": 30.0, "pix_fmt": "yuv420p",
        "time_base": "1/90000", "width": 640, "height": 360}
hevc_mp4 = mc.build_single_reencode_cmd(
    "in.mp4", "out.mp4", "ffmpeg", base, crf=18, preset="medium",
    use_nvenc=False, src_fps=30.0, scale_mode="canvas")
check("HEVC MP4 带 hvc1 tag", "-tag:v" in hevc_mp4 and "hvc1" in hevc_mp4, hevc_mp4)

hevc_mkv = mc.build_single_reencode_cmd(
    "in.mp4", "out.mkv", "ffmpeg", base, crf=18, preset="medium",
    use_nvenc=False, src_fps=30.0, scale_mode="canvas")
check("HEVC MKV 不强加 hvc1 tag", "-tag:v" not in hevc_mkv, hevc_mkv)

# 8. H264 不打 hvc1
h264_base = dict(base, codec="h264")
h264_cmd = mc.build_single_reencode_cmd(
    "in.mp4", "out.mp4", "ffmpeg", h264_base, crf=18, preset="medium",
    use_nvenc=False, src_fps=30.0, scale_mode="canvas")
check("H264 无 hvc1 tag", "-tag:v" not in h264_cmd, h264_cmd)

print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
if FAIL:
    sys.exit(1)
