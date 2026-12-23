# 视频无损合并工具（VideoMerger）

基于 Python + Tkinter + FFmpeg 的桌面视频合并工具，主打无损流复制拼接，
并提供重编码兜底、按集命名、片段裁剪与替换、队列调度、历史记录等功能。

## 功能

- **无损合并**：参数一致的素材直接流复制拼接（`-c copy`），无需重新编码、速度快。
- **重编码兜底**：编码/分辨率/帧率/时间基不一致时自动重编码，统一画面尺寸与比例。
- **队列调度**：多任务排队、并发执行、暂停/继续/取消，完成后可选删除源素材。
- **裁剪与替换**：按时间码（时:分:秒:帧）裁剪片段；可用另一段视频顶掉原片某一段。
- **命名与分组**：按「剧名 + 集数」自动命名，支持中文剧名提取与自动分组。
- **历史记录**：关键字 / 状态 / 时间筛选，批量清理与定位产物。
- **多选交互**：资源管理器式点选、Ctrl/Shift 多选与拉框圈选。

## 目录结构

```
VideoMerger/
├── video_merger.py        # Tkinter 界面与控制器（应用入口）
├── merge_core.py         # FFmpeg 引擎：探测、规格选择、命令构造、合并、自检
├── merger/
│   ├── constants.py       # 路径、扩展名、界面常量
│   ├── utils.py           # 格式化 / 时间码 / 文件名 / 大小等纯函数
│   ├── models.py          # 合并任务数据模型（MergeTask）
│   └── config.py          # 本地配置（config.json）读写
├── tests/                 # 功能与回归测试
└── VideoMerger.ico        # 应用图标
```

## 运行前提

- Python 3.10+（使用自带 tkinter 的安装包）。
- 系统已安装 FFmpeg，需要 `ffmpeg.exe` 与 `ffprobe.exe`，首次运行在界面中指定路径。

## 启动

```bash
python video_merger.py
```

## 测试

```bash
python tests/_run_all.py
```

测试在临时目录与隔离的队列文件上运行，不会污染真实队列；运行后汇总日志见
`tests/_all_tests.log`。

## 可选依赖

`tkinterdnd2` 提供窗口文件拖入支持，未安装时其余功能照常可用。
