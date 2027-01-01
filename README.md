# 视频无损合并工具（VideoMerger）

基于 Python + Tkinter + FFmpeg 的 Windows 桌面视频合并工具，主打无损流复制拼接，
并提供重编码兜底、按集命名、片段裁剪与替换、队列调度、历史记录、批量规整与多段导出等能力。
全部处理在本地完成，不上传任何服务器。

## 功能

- **无损合并**：参数一致的素材直接流复制拼接（`-c copy`），无需重新编码、速度快。
- **重编码兜底**：编码/分辨率/帧率/时间基不一致时自动重编码，统一画面尺寸与比例。
- **队列调度**：多任务排队、并发执行、暂停/继续/取消，完成后可选删除源素材。
- **裁剪与替换**：按时间码（时:分:秒:帧）裁剪片段，区间为闭区间——起止两帧都保留；可用另一段视频顶掉原片某一段。
- **命名与分组**：按「剧名 + 集数」自动命名，支持中文剧名提取、自动分组与自定义命名模板；出片前可预览整批成片名，标注重名与非法字符。
- **按模板重命名**：合并前按集号规则批量重命名素材，先 dry-run 对照表、确认后落盘，冲突/非法项标红禁改。
- **片段裁剪（多源多段）**：一个或多个视频各裁多段；命名模板批量生成（`{name}/{seg}/{index}/{date}`），清单内逐段微调改名；可独立导出 MP4，也可把产物加回合并队列；支持帧级重编码与无损对齐关键帧两种精度。
- **抽帧导出**：批量给素材抽取单帧 JPG，可按片长比例或固定时刻取帧，独立于合并队列、不改动源文件。
- **容器转封装**：批量流复制换容器（MP4/MKV/MOV/AVI/WebM），不重编码；与原容器相同或不受支持时自动跳过。
- **片段清单 CSV**：把裁剪区间导出为 CSV 表格，或从 CSV 按文件名匹配回写区间，非法行逐项标注不中断整批。
- **音轨/字幕抽取**：枚举素材中的音频轨与字幕轨，流复制抽取为独立文件；图片型字幕标注不可抽取。
- **素材缩略图**：列表可开关缩略图，后台线程 FFmpeg 抽帧懒加载，默认关闭以保护性能。
- **历史记录**：关键字 / 状态 / 时间筛选，批量清理与定位产物；失败原因可回看。
- **多选交互**：资源管理器式点选、Ctrl/Shift 多选与拉框圈选。

## 目录结构

```
VideoMerger/
├── video_merger.py        # Tkinter 界面与控制器（应用入口）
├── merge_core.py          # FFmpeg 引擎门面：探测、规格选择、命令构造、合并、自检、规划
├── merger/
│   ├── constants.py       # 路径、应用版本号、扩展名、界面常量
│   ├── ui_constants.py    # 界面文案、分组与占位符常量
│   ├── utils.py           # 格式化 / 时间码 / 文件名 / 大小等纯函数
│   ├── naming.py          # 集号识别、剧名归组与成片/规整命名规划
│   ├── models.py          # 合并任务数据模型（MergeTask）
│   └── config.py          # 本地配置默认值、归一化校验与读写
├── scripts/
│   └── build_release.ps1  # PyInstaller 单文件打包脚本
├── docs/                  # 产品 PRD 与技术架构文档
├── tests/                 # 功能与回归测试
├── CHANGELOG.md           # 变更日志
└── VideoMerger.ico        # 应用图标
```

## 环境要求

- **操作系统**：Windows 10 / 11（64 位）。
- **FFmpeg**：需要 `ffmpeg.exe` 与 `ffprobe.exe`。程序会按以下顺序探测：
  1. 界面设置里手动指定的 FFmpeg 路径；
  2. 系统 `PATH` 中可执行的 `ffmpeg` / `ffprobe`；
  3. 内置的常见 FFmpeg 安装目录。
  `ffprobe` 自动从 `ffmpeg` 同目录识别。
- **仅从源码运行时**：Python 3.10+（安装包需自带 tkinter，CPython 官方安装包默认包含）；
  打包成 exe 后运行无需安装 Python。

## 三种跑法

### 跑法 A：下载 Release 的 exe（普通用户，最简单）

1. 在 GitHub Releases 页面下载 `VideoMerger-<版本号>.exe`；
2. 双击即可运行，无需安装 Python；
3. 首次运行若未自动探测到 FFmpeg，在「设置 → 路径」中浏览指定 `ffmpeg.exe`
   （`ffprobe.exe` 需与它同目录）。

> 同目录附带的 `.sha256` 文件用于校验下载完整性：`Get-FileHash VideoMerger-<版本号>.exe` 与文件内比对。

### 跑法 B：克隆源码后用 Python 启动（开发者）

```powershell
git clone https://github.com/AsherHuangDong/VideoMerger.git
cd VideoMerger
# 可选：安装文件/文件夹拖入支持（缺库时其余功能照常可用）
pip install -r requirements.txt
python video_merger.py
```

### 跑法 C：自己打包 exe（分发 / 复现产物）

```powershell
git clone https://github.com/AsherHuangDong/VideoMerger.git
cd VideoMerger
pip install pyinstaller
pwsh scripts/build_release.ps1
```

打包产物在 `dist/` 下：`VideoMerger.exe` 与按版本号命名的副本
`VideoMerger-<版本号>.exe`；版本号唯一出处为 `merger/constants.py` 的 `APP_VERSION`。
`build/`、`dist/`、`*.spec` 均已在 `.gitignore` 中排除，不进入版本库。
发布物路径、数据目录与版本号权威口径见 [docs/release-unit.md](docs/release-unit.md)。

## 测试

```powershell
python tests/_run_all.py
```

测试在临时目录与隔离的队列文件上运行，不会污染真实队列；汇总日志见
`tests/_all_tests.log`。静态门禁：

```powershell
python tests/_static_check.py
```

## 常见问题

- **启动后提示找不到 FFmpeg**：在「设置 → 路径」浏览指定 `ffmpeg.exe`，并确保
  `ffprobe.exe` 在同一目录；也可把 FFmpeg 的 `bin` 目录加入系统 `PATH`。
- **双击 exe 被 SmartScreen 或杀毒软件拦截**：产物为 PyInstaller 单文件打包、未做商业签名，
  可在弹窗中选择「仍要运行」或将其加入信任；如需可审计，按跑法 B/C 从源码运行或自行打包。
- **拖入文件不生效**：未安装可选依赖 `tkinterdnd2`；改用「添加视频 / 添加文件夹」按钮即可。
- **合并后音画不同步**：先确认素材本身是否同步；工具按视频流真实时长逐段锚定，
  段间不引入时间戳重标定。问题复现时可在历史记录里查看失败原因与日志。
- **配置和队列记录保存在哪**：`config.json`、`tasks.json` 位于程序目录，均不入库；
  删除这两个文件可恢复默认配置。
- **设置项在哪改**：一次性的路径、输出行为、画质、命名、片头片尾等配置都收在
  「设置」对话框的各分组页签中，主界面只保留当前任务相关操作。

## 版本与许可

- 版本历史见 [CHANGELOG.md](CHANGELOG.md)；当前版本号以 `merger/constants.py` 为准。
- 技能说明与操作约束见 [docs/SKILL.md](docs/SKILL.md)。
- 本工具用于个人本地媒体处理，全部数据不出本机；仓库未附带独立开源许可证文件，
  二次使用前请自行确认授权范围。
