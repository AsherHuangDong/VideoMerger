"""界面层纯数据与纯函数（不含控件、不含 Tkinter 依赖）。

从控制器 video_merger.py 下沉的批次 0 拆分产物：模块级常量与状态标签纯函数，
控制器再导出同名符号，保持既有引用与测试兼容。
"""

# 输出命名模板预设：(界面标签, 模板串)；模板串为空 = 沿用既有自动命名。
# 占位符：{name} 剧名、{range} 集数范围、{index} 批次序号、{date} 日期、{suffix} 后缀。
NAME_TEMPLATE_CHOICES: list[tuple[str, str]] = [
    ("自动（默认）", ""),
    ("剧名", "{name}"),
    ("剧名_日期", "{name}_{date}"),
    ("剧名_后缀", "{name}_{suffix}"),
    ("日期前缀", "合并_{date}"),
]

# 任务状态语义色（设计 token：完成=ok 绿、失败/异常=bad 红、执行中=accent 青、其余=idle 灰）。
# Treeview 标签只能整行着色，这里用分组标签把同色系状态归到一处。
STATUS_TAG_COLORS = {
    "st_ok": "#2C7A62",
    "st_bad": "#C0453C",
    "st_run": "#176C6B",
    "st_idle": "#6B7D7C",
}

STATUS_TAG_BY_STATUS: dict[str, str] = {
    "完成": "st_ok",
    "完成·自检异常": "st_bad",
    "失败": "st_bad",
    "已中断": "st_bad",
    "执行中": "st_run",
    "取消中": "st_run",
    "排队中": "st_idle",
    "暂停中": "st_idle",
    "已暂停": "st_idle",
    "已取消": "st_idle",
}


def status_tag(status: str) -> str:
    return STATUS_TAG_BY_STATUS.get(status, "st_idle")


# 强制全量重编码的出片模式：模式值 -> 内核目标编码 / 界面标签。
REENCODE_MODES = ("h264", "h265", "av1")
MODE_CODEC = {"h264": "h264", "h265": "hevc", "av1": "av1"}
MODE_CODEC_LABEL = {"h264": "H264", "h265": "H265", "av1": "AV1"}
