# 发布单元定义（交 TM-05 平台与运维）

> 面向打包、真机取证、版本台账、回滚的权威口径。本文件由 TM-04（VideoMerger 事业部）
> 维护，路径/行号均对应当前源码；版本号、发版、是否发 Release 由董事长拍板，TM-04 不自行打包发版。
> 最近复核：HEAD `2c4f5f1`，版本 `0.2.9`。

## 1. 发布单元标识

- 产品名：VideoMerger（本地 Windows 桌面视频合并工具，PyInstaller onefile）
- 源码仓库：`D:\tools\VideoMerger`，Git 远程 `https://github.com/AsherHuangDong/VideoMerger.git`，分支 `main`
- 运行时：Python 3.12 打包进 onefile；FFmpeg / ffprobe **外置**，不随包携带，由用户在界面配置路径（当前实测 `D:\ffmpeg-9.1-full_build\bin\`，旧版 8.0.1 目录保留作回退）
- 可重打包脚本：`scripts/build_release.ps1`（版本号从常量读取，脚本内不另写版本）

## 2. 发布物路径

打包产物落在工程根 `dist\`（`.gitignore` 排除，不入库）：

| 产物 | 路径 | 说明 |
| --- | --- | --- |
| 主交付物（版本化副本） | `dist\VideoMerger-<APP_VERSION>.exe` | 对外分发与台账登记的对象 |
| 同名产物副本 | `dist\VideoMerger.exe` | 脚本首产物，与版本化副本同内容、同哈希 |
| 完整性校验 | `dist\VideoMerger-<APP_VERSION>.exe.sha256` | 旁置 SHA256，文本行 `<sha256>  <文件名>` |
| 图标 | `VideoMerger.ico`（工程根） | 存在时脚本自动 `--icon` 打入 |

历史版本 exe（`0.2.7` / `0.2.8` / `0.2.9` 等）**保留在 `dist\` 不删**，作为回滚单元；清理旧产物需走总经办门禁，TM-04 不自行删除。

当前快照（0.2.9，HEAD `2c4f5f1`，仅供台账核对，发布时以实际构建产物为准）：

- 路径：`dist\VideoMerger-0.2.9.exe`
- 大小：13,313,750 字节
- SHA256：`46082f04ea558d8e1edee9d3760ebf99a12a35a2121aaca7af2e457ab1b75e92`
- 构建时间：2026-12-31 05:45:36
- 取证目录：`C:\Users\Public\release-r11\vm\`（`report.json` / `sha256.txt` / 三档 DPI 截图 / `cold-start.json`）

## 3. 版本号权威来源（唯一出处）

- **权威文件：`merger\constants.py` 第 8 行**
  ```python
  APP_VERSION = "0.2.9"
  ```
- 同文件第 7 行 `APP_NAME = "VideoMerger"`。
- 消费方均从该常量读取，不在别处复制一份：
  - 打包脚本 `scripts\build_release.ps1:36`：`from merger.constants import APP_VERSION` 取版本号命名版本化副本；
  - 界面标题栏、`docs/SKILL.md`、`CHANGELOG.md` 与该常量对齐。
- 升级版本号**只改 `merger\constants.py` 这一处**；改完由打包脚本自动带出副本名。禁止在脚本、文档、README 里另写版本号覆盖。

## 4. 数据目录（安装后可写位置）

### 4.1 状态 / 配置文件（随程序目录，可写）

基础目录 `BASE_DIR`（`merger\constants.py:11-24`）：

- 源码运行：`BASE_DIR = 工程根 D:\tools\VideoMerger`
- 打包成 onefile exe：`BASE_DIR = exe 所在目录`（与 PyInstaller 解包临时目录 `_MEIPASS` 解耦，重启后保留）

| 文件 | 路径（相对 BASE_DIR） | 权威来源 | 说明 |
| --- | --- | --- | --- |
| 用户配置 | `config.json` | `merger\constants.py:25` `CONFIG_PATH` | 出片参数、主题、并发、输出目录、窗口几何等；损坏/缺失回退默认值（`merger\config.py:144-151`） |
| 队列与历史 | `tasks.json` | `merger\constants.py:26` `TASKS_PATH`；读取处 `video_merger.py:243` | 队列/历史条目；最多保留 `MAX_SAVED_TASKS=200` |
| 删除决策审计 | `delete_audit.jsonl` | `merger\audit.py:17,24-27` `AUDIT_FILE` / `audit_path()` | 每次自动删源判定落一行 JSONL；写入失败静默跳过，不影响合并主流程 |

测试 / 便携隔离用环境变量覆盖，不碰真实文件：

- `VIDEOMERGER_TASKS`：覆盖 `tasks.json` 路径（`video_merger.py:243`）
- `VIDEOMERGER_AUDIT`：覆盖审计 JSONL 路径（`merger\audit.py:26`）

> `config.json` / `tasks.json` 均被 `.gitignore` 排除，不进版本库；审计 JSONL 属运行期数据，不随包分发。

### 4.2 成片输出目录（不随安装目录）

- 配置项 `output_dir`（`merger\config.py:38` 默认空串）。
- 为空时落到**首条素材所在父目录**（`video_merger.py:2123`；裁剪/抽帧/GIF/转封装同口径，见 `video_merger.py:2786 / 3022 / 3206 / 3384`）。
- 临时 SSD 工作区 `ssd_dir` 默认 `D:\vmerge_work`（`merger\config.py:37`），仅在开启 SSD 工作区时使用。

### 4.3 不随包携带的外部依赖

- FFmpeg / ffprobe：外置，路径由 `config.json` 的 `ffmpeg` 键配置；未配置时界面提示手动选择，不静默卡死。
- 可选拖入库 `tkinterdnd2`：已装则打包时隐藏导入并收集数据，缺失不影响打包与其余功能（`build_release.ps1:40-46`）。

## 5. 回滚单元

- 回滚对象：`dist\` 内保留的上一版本 `VideoMerger-<旧版本>.exe`。
- 数据兼容：单文件版 `config.json` / `tasks.json` 落在 exe 同级目录；新旧版本同目录并存时各自读取同级文件，旧版不写 `_MEIPASS`。旧版读取新版配置时，未知键保留、合法值校验失败回退默认（`merger\config.py:85-118`），不报错。
- 回滚前应由 TM-05 核对旧版本可启动、配置/历史可解析；数据目录备份随回滚方案执行。

## 6. 边界与待 TM-05 知悉

- 本文件只定义「发布物在哪、版本号以谁为准、数据写到哪」；不做验收判定，验收结论见 `CHANGELOG.md` 0.2.9 节与 `C:\Users\Public\release-r11\vm\report.json`。
- 0.2.9 按董事长拍板**暂缓发布**：不重新打包、不发 Release；当前 `dist\` 内 0.2.9 产物仅为回归取证快照。
- 若后续发布，TM-05 需在干净机复核：冷启动、三档 DPI 越界、核心合并、失败重试（清单见 `docs\RELEASE_CHECKLIST.md`）。
- 下次发版门禁（2027-01-03 验收补录）：必须对 `dist\VideoMerger-<APP_VERSION>.exe` 版本化副本做冷启动回执（标题版本号 + 退出码 + 启动耗时，证据落 release 目录 `cold-start.json`）；临时目录冒烟出包只用于打包链自检，不计为正式发版回执。
