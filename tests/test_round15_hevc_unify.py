# -*- coding: utf-8 -*-
"""第十五轮回归：HEVC 混合批参数集不一致自动退统一重编码。

背景：零损失模式下，外部下载的 HEVC 段原样流复制，仓内 libx265 重编码段
参数集来源不同。MP4 只保留一份全局 extradata，concat 流复制拼接后解码器
进入第二段沿用错误参数集，找不到参考帧 / RPS 构造失败，接缝附近花屏、
画面定格，音频独立流不受影响。

判定口径（``merge_core.hevc_mixed_paramset_risk``）：
- 目标编码 HEVC、既有仓内重编码段、又有原样保留的外部源段 → 判风险批，
  放弃选择性流复制，整片统一重编码到同一套参数集；
- 全部合规（无重编码段）、全部已重编码（参数集同源）、非 HEVC 目标 → 不触发。

本回归锁定判定函数各分支不被回退。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["VIDEOMERGER_TASKS"] = os.path.join(
    tempfile.gettempdir(), f"vm_tasks_r15_{os.getpid()}.json")
os.environ["VIDEOMERGER_AUDIT"] = os.path.join(
    tempfile.gettempdir(), f"vm_audit_r15_{os.getpid()}.jsonl")

import merge_core as mc  # noqa: E402

OKS, FAILS = [], []


def check(label: str, cond: bool, detail: str = "") -> None:
    (OKS if cond else FAILS).append(label)
    print(f"{'OK ' if cond else '!! '}{label}{(' -> ' + str(detail)) if detail else ''}",
          flush=True)


def _info(codec: str, w: int = 320, h: int = 240) -> mc.MediaInfo:
    return mc.MediaInfo(
        path="dummy.mp4", duration=3.0, width=w, height=h,
        video_codec=codec, audio_codec="aac", fps=25.0,
        pix_fmt="yuv420p", sample_rate=48000, channels=2,
    )


def _base(codec: str) -> dict:
    return {"codec": codec, "fps": 25.0, "pix_fmt": "yuv420p", "time_base": "1/90000"}


def main() -> int:
    # 1. HEVC 混合：1 段重编码 + 1 段原始保留 → 触发风险
    hevc_mix = [_info("hevc"), _info("hevc")]
    risk, reason = mc.hevc_mixed_paramset_risk(hevc_mix, _base("hevc"), [0])
    check("HEVC 混合批判为参数集风险", risk is True, reason)
    check("风险原因非空", bool(reason), reason)

    # 2. HEVC 全部合规（无重编码段）→ 纯流复制，不触发
    risk, _ = mc.hevc_mixed_paramset_risk(hevc_mix, _base("hevc"), [])
    check("HEVC 全合规不触发退避", risk is False, risk)

    # 3. HEVC 全部段都已重编码（参数集同源）→ 不触发
    risk, _ = mc.hevc_mixed_paramset_risk(hevc_mix, _base("hevc"), [0, 1])
    check("HEVC 全重编码不触发退避", risk is False, risk)

    # 4. H264 混合批不做此退避（H264 参数集兼容性好）
    h264_mix = [_info("h264"), _info("h264")]
    risk, reason = mc.hevc_mixed_paramset_risk(h264_mix, _base("h264"), [0])
    check("H264 混合批不触发退避", risk is False, reason)

    # 5. 单段全覆盖：reencoded 覆盖唯一一段，不触发
    single = [_info("hevc")]
    risk, _ = mc.hevc_mixed_paramset_risk(single, _base("hevc"), [0])
    check("HEVC 单段全覆盖不触发退避", risk is False, risk)

    # 6. 编码名大小写容错：小写 hevc 同样识别
    risk, _ = mc.hevc_mixed_paramset_risk(hevc_mix, {"codec": "HEVC"}, [0])
    check("HEVC 大写编码名容错识别", risk is True, risk)

    # 7. 空批次 / 缺 base codec 不抛错、不触发
    risk, _ = mc.hevc_mixed_paramset_risk([], _base("hevc"), [])
    check("空批次不触发退避", risk is False, risk)
    risk, _ = mc.hevc_mixed_paramset_risk(hevc_mix, {}, [0])
    check("缺基准编码不触发退避", risk is False, risk)

    # 8. 重编码段索引为空但其余参数不同：纯外部源批不触发
    av1_mix = [_info("av1"), _info("av1")]
    risk, _ = mc.hevc_mixed_paramset_risk(av1_mix, _base("h264"), [])
    check("非 HEVC 目标空重编码不触发", risk is False, risk)

    print("\n" + "=" * 66)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：", FAILS)
    print("=" * 66)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
