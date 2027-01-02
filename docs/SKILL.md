# VideoMerger 技能说明（docs 副本）

> 本文件是本地技能目录 `videomerger-tool/SKILL.md` 在仓库内的同步副本，便于在代码仓库里查阅护栏约定。
> 完整参考（架构、音画同步、测试发布清单）以本地技能目录 `references/` 为准。

## 定位

Windows 桌面批量视频工具：FFmpeg 流复制无损拼接优先，参数不合规自动重编码兜底；附带片段裁剪/替换、按剧名+集数命名、批量规整命名、多段裁剪导出、抽帧、转封装、音轨/字幕抽取、队列与历史记录。全部处理在本地，不上传服务器。

## 固定环境

- 项目根：`D:\tools\VideoMerger`
- Python 3.12 解释器（PATH 上的 python 不可用）：`C:\Users\黄东\AppData\Local\Programs\Python\Python312\python.exe`
- FFmpeg：`D:\ffmpeg-9.1-full_build\bin\ffmpeg.exe`，`ffprobe.exe` 同目录（旧版 `D:\ffmpeg-8.0.1-full_build` 保留作回退）
- Git：`https://github.com/AsherHuangDong/VideoMerger.git`，分支 `main`，public
- 依赖：核心仅标准库（tkinter）；`tkinterdnd2` 为可选拖入库

## 界面交互护栏（0.2.6 / 0.2.7 / 0.2.8 落地，勿回退）

- **配置持久化（0.2.8，F11）**：`sys.frozen` 单文件版基础目录必须是 `Path(sys.executable).parent`（exe 同级），`config.json`/`tasks.json`/窗口几何一律与 PyInstaller 解包临时目录 `_MEIPASS` 解耦；源码运行时才跟工程根（`__file__.parent.parent`）。旧版写进解包目录的配置在首次启动做一次迁移（目标不存在、旧文件存在则复制，找不到走默认），迁移逻辑只做文件复制、不报错。不得把可写状态文件再落到 `sys._MEIPASS`。
- **预检框披露（0.2.8，F12）**：合并前预检 `_show_precheck` 的 rows 必须含「源素材」一行：开自动删源=「合并自检通过后，源素材将移入回收站（可从回收站恢复）」，关闭=「保留源素材，不移入回收站」；删源行为不能只在设置页说明。
- **勾选选中态自绘**：clam 主题默认选中态画叉号，易误读为「关闭」。主题层重写 TCheckbutton layout + 自绘 image element：未选空心框、选中主色块+白勾、禁用淡灰勾；模块级计数器 `_CHECK_EL_COUNTER` 生成唯一 element 名 `check.ind.{n}`，同名二次 `element_create` 抛 TclError；图片挂实例 `self._check_imgs` 防 GC。单选按钮圆点未改。常规页与性能页（深度体检 / SSD 工作区 / 批次归档）共用同一套。
- **历史空态**：0 条记录时表格区居中引导文案；「清理已完成」「清空历史」等批量/清理按钮无历史时置灰。
- **破坏性操作护栏**：移除记录 / 清空历史 / 清理已完成二次确认，写明影响条数与不可撤销；已生成成片不删。
- **合并模式回显**：开始合并旁实时回显当前模式与取舍——零损失=不重编码最快；H264 兼容性好；H265 更小；AV1 更小但更慢；播放列表仅引用清单。
- **术语可读性**：「规整命名」→「按模板重命名」、「截图抽取」→「抽帧导出」；按钮补悬停 tooltip。
- **设置分组**：常规页按「路径 / 输出行为 / 画质与画面 / 命名 / 片头片尾」分组，包 Canvas 滚动容器。
- **按钮自适应宽度**：clam `TButton` 默认 `width=-11` 固定最小宽，窄窗口右端被裁；根因在主题层，须 `s.configure("TButton", ..., width=0)`，单实例 `width=0` 无效。
- **关窗取消挂起 after**：启动时登记的一次性 `after(200, ...)` 清理任务必须记下 id，`on_close` 在 `destroy` 前 `after_cancel`；否则窗口销毁后回调命中失效命令，刷 `invalid command name ...`。反复构造/销毁 App（启停冒烟）必须无此告警。

## 内核护栏（勿回退）

- concat 清单段时长锚定**视频流真实时长**，不取 `max(视频,音频)`，不让 demuxer 按容器时长铺段；视频链与音频链同一套段时长基准。
- 裁剪闭区间 `[start, end]`，起止两帧都保留；拼接/替换内部切片仍用半开区间保接缝。起止可只填一侧。
- 复制视频流保持 `-fps_mode passthrough`，不走 CFR 重采样；重编码/remux 产物重新 probe 时长与帧数。
- 测试用临时目录 + `VIDEOMERGER_TASKS` 隔离队列文件；`config.json`、`tasks.json` 不入库。
- 健壮性回归 `test_round7_robustness.py` 无头命令行复验：ffmpeg 缺失/素材不存在/损坏/自检失败/盘满五类守卫文案与详情（`task_reason`）+ 留栈日志入口；长任务取消后子进程真退出、无半截成片、源片 SHA-256 不变；中文+空格+>200 字符路径下合并/裁剪/抽帧成功；启停 20 轮 config 完好、无 after 告警。
- 布局边界回归 `test_layout_bounds.py`：1.0/1.25/1.5 三档 `tk scaling` 各建 withdraw 主窗，遍历已映射控件断言右/下边缘不越界（越界清单 0 条）；`build_error_text(kind, detail)` 纯函数统一四类异常文案（ffmpeg_missing/source_broken/verify_failed/disk_full），守卫与盘满/自检弹窗均走该口径。启动参数 `--ui-scale <float>` 只调 Tk 字号缩放，默认 1.0 不变，供三档无头复核。
- **失败重试与去重（第九轮）**：可重试状态仅 `失败 / 已中断 / 已取消`（`RETRYABLE_STATUSES`），经 `retry_task(task)` 回退到「排队中」；同一输出名只允许一条活跃任务，`active_duplicate(tasks, output, exclude)` 命中同 output 的其它活跃任务即拒绝重试、不新增条目；`完成 / 完成·自检异常` 不可重试。状态链路必须可断言：`失败 → 排队中 → 执行中 → 完成`。重试按钮文案随是否存在可重试任务切换「重试此次 / 重试失败」，`_refresh_task_rows` 末尾刷新按钮时用 `getattr` 兜底，兼容只挂部分方法的轻量壳测试。
- 重试回归 `test_round9_retry.py`：无头断言状态序列、同输出活跃计数=1、重复重试不新增条目、完成态不可重试；收尾后 `tasks.json` 可解析、顶层键 `{version, saved_at, tasks}` 不变、每条任务键集合与 `task_to_dict` 一致；`config.json` 重试前后均可解析、键集合一致。
- **端到端回归（第十轮）** `test_round10_e2e.py`：全程命令行直调 `merge_core`，不起 Tk 窗。10 条用例分三类分开计数——5 条 lavfi 合成（含 1 条三段、1 条中文+空格 >200 字符路径）、3 条真实素材（从 `F:\girls` 只读复制后各裁两段拼接，源片缺失则记 `skipped` 跳过、不计失败）、2 条失败注入（损坏文件/缺失文件）后换合法素材重试成功。每条取证：素材清单 → 命令参数 → 成片路径 → 校验（时长=Σ素材、帧数差≤2、ffprobe 可读、`verify_output` verified）→ 回收站记录（决策/通道/可还原/文件清单/失败项）→ 耗时秒。判据：成片可播、自检通过、删源走 `recycle_bin` 且 `restorable=True`、目录无半成品残留。首次探测失败落一条 `keep / not_verified` 审计并留 `probe_error`，不拉起 ffmpeg、不写半成品。证据落 `C:\Users\Public\e2e-vm-r10\`（`report.json`/`report.md`、审计导出 `audit-export.json`/`.csv`、`audit/delete_audit.jsonl`）；队列/审计路径经 `VIDEOMERGER_TASKS`/`VIDEOMERGER_AUDIT` 环境变量隔离，不碰真实 `tasks.json`。
- **HEVC 混合批拼接兼容（0.2.9，第十五轮）**：零损失模式下，外部 HEVC 段原样流复制与仓内 libx265 重编码段参数集来源不同；MP4 只留一份全局 extradata，接缝处解码器沿用错误参数集 → 参考帧 / RPS 错乱，花屏定格（音频独立流不受影响）。`hevc_mixed_paramset_risk` 判定：目标编码 HEVC、既有仓内重编码段又有外部原始段时，放弃选择性流复制，整片 `force_all` 统一重编码到同一套参数集；全合规、全重编码（同源）、非 HEVC 目标不触发退避。回归 `test_round15_hevc_unify.py` 锁定判定各分支。
- **发布回归（第十一轮，0.2.9）** `test_round11_release.py`：无头命令行复验打包产物链路，无功能改动。断言版本号 `APP_VERSION=0.2.9`；1.0/1.25/1.5 三档 `tk scaling` 各建 withdraw 主窗越界 0 条；3 段素材（含中文+空格长路径）合并一次，时长差 0、帧数差 0、ffprobe 可读并报时长；坏素材入队失败态可重试，状态序列 `失败 → 排队中 → 执行中 → 完成`，同输出活跃任务仅一条、不重复入队。发布取证辅助（不注册进全量回归）：`shot_release.py` 离屏 `PrintWindow` 抓三档主窗 PNG；`cold_start_check.py` 起 onefile exe 枚举窗口核对标题栏 `v0.2.9`。证据落 `C:\Users\Public\release-r11\vm\`（`report.json`、`sha256.txt`、三张 DPI 截图、`cold-start.json`）。

## 发版与分发

- 打包：`pwsh scripts/build_release.ps1`，PyInstaller onefile + windowed；版本号唯一出处 `merger/constants.py` 的 `APP_VERSION`。
- `dist/`、`build/`、`*.spec`、`config.json`、`tasks.json` 均 gitignore，**exe 不进 git**。
- 分发入口为 GitHub Release：上传 `VideoMerger-<version>.exe` 与同名 `.sha256`；说明写明 Windows 10+、需 ffmpeg/ffprobe（或设置里指定路径）。
- 正式发版必须对 `dist/VideoMerger-<version>.exe` 版本化副本冷启动取证（标题含版本号、退出码、启动耗时，证据落 release 目录 `cold-start.json`）；临时目录（`$env:TEMP`）冒烟出包只能自检打包链，不能替代正式 dist 版本化副本与冷启动回执。
- 发版前在临时目录新 clone 一份，照 README 三条跑法从零实测并贴命令输出；README 跑不通先改 README 或补脚本。
