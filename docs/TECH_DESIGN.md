# VideoMerger 技术架构文档

> 配套文档：`docs/PRD.md`。本文描述当前代码的真实结构、边界、并发与持久化模型，并给出后续 P0 改动的落位与约束。
> 最近梳理：2026-12-24。运行环境：Windows 桌面，Python 3.12（带 tkinter），FFmpeg 为外部二进制，不随程序分发。

## 1. 总体形态

- **形态**：单机桌面 GUI 程序，Tkinter 主线程跑界面，后台线程执行 FFmpeg 子进程。
- **入口**：`video_merger.py` 的 `main()`，构造 `VideoMergerApp` 后进入 `mainloop()`。
- **外部依赖**：本机 `ffmpeg.exe` / `ffprobe.exe`（路径可在设置里指定，缺省走 PATH 与通用回退目录）；`tkinterdnd2` 为可选拖拽增强，缺库时其余功能可用。
- **不依赖**：数据库、网络服务、第三方 Python 包（标准库为主）。

## 2. 模块分层

| 模块 / 文件 | 职责 | 对外契约 | 依赖方向 |
|---|---|---|---|
| `video_merger.py` | Tkinter 界面、状态变量、交互编排、队列调度、任务持久化、历史窗口；应用控制器 `VideoMergerApp` | 被测试以 `import video_merger as vm` 访问类与部分模块级函数 | → `merge_core`、`merger.*` |
| `merge_core.py` | FFmpeg 引擎：探测、规格选择、命令构造、合并执行、自检、临时文件与回收站清理、命名/分组/排序规则 | 纯函数 + 数据类，不持有 Tkinter 状态；被 `video_merger` 与测试直接导入 | 标准库；不反向依赖界面层 |
| `merger/constants.py` | 路径、扩展名、界面常量、比例菜单 | `BASE_DIR/CONFIG_PATH/TASKS_PATH/ICON_PATH/FILE_PATTERNS/MAX_SAVED_TASKS/CANVAS_RATIO_CHOICES` | `pathlib` |
| `merger/utils.py` | 格式化、时间码、文件名提取、大小统计等纯函数 | `ratio_label/ratio_spec_from_label/extract_chinese_name/format_time/format_clock/parse_clock/frames_per_second/format_timecode/timecode_hint/parse_timecode/format_size/total_source_size` | `merger.constants` |
| `merger/models.py` | 任务数据模型 `MergeTask` | dataclass，字段见第 4 节 | `threading/time/dataclasses` |
| `merger/config.py` | 本地配置读写 | `load_config()/save_config(data)` | `merger.constants` |
| `tests/` | 功能与回归测试，`_run_all.py` 批量入口 | 以 `video_merger`、`merge_core` 为被测对象 | — |

**依赖约束**：`merge_core` 与 `merger` 不得 import `video_merger`；界面编排只留在 `video_merger.py`，引擎能力只通过 `merge_core` 暴露。

## 3. 关键数据流

### 3.1 单批合并主路径

1. **导入**：文件选择 / 文件夹扫描 / 拖拽 → 过滤扩展名与坏文件 → 进入 `self.paths` 列表。
2. **探测**：`probe()` 经 ffprobe 读取 `MediaInfo`；文件签名缓存避免重复探测；体检判定尾部可读、损坏、是否仍在写入。
3. **任务构造**：预检通过后，组装 `MergeTask`（路径、规格、裁剪区间、画布设置、FFmpeg 路径等）。
4. **入队 / 启动**：
   - 单任务：`_launch_task(single=True, background=True)`；
   - 队列：`enqueue_task()` 入 `self.tasks`，调度器派发。
5. **执行**：worker 线程调引擎命令构造与 `run_merge()`；进度经回调回到主线程刷新 UI。
6. **自检**：`verify_output()` 对比时长 / 帧数；结果写入 `task.verified` / `task.verify_detail`。
7. **收尾**：通过自检才允许自动删源素材（回收站）；临时文件清理；结果摘要与归档目录处理。

### 3.2 队列调度流

- 调度循环 `_queue_scheduler(generation)`：按并发数把 `排队中` 任务派给 `ThreadPoolExecutor`；`暂停中/已暂停/执行中/取消中` 占名额。
- 每个任务在 worker 线程 `_run_queued_task()` → `_prepare_task_sources()`（开工前按当前硬盘状态重读素材）→ `_launch_task()`。
- 异常经 `root.after(0, ...)` 回到主线程统一收尾（`on_prepare_error` / `on_task_done`）。

### 3.3 持久化

| 文件 | 内容 | 写入时机 | 隔离口径 |
|---|---|---|---|
| `config.json` | 界面与设置项（FFmpeg 路径、模式、CRF、并发、主题、画布、裁剪精度等） | 设置变更、关闭窗口时 | 固定读 `CONFIG_PATH` |
| `tasks.json` | 队列与历史任务快照（`MergeTask` 可序列化字段） | 任务入队 / 状态变更 / 收尾 | 测试用环境变量 `VIDEOMERGER_TASKS` 指向临时文件，不碰真实队列 |

> 探测结果（`infos`）不落盘：恢复出的任务在开工前重新探测，避免沿用旧硬盘状态的结论。

## 4. 核心模型

### 4.1 MergeTask（`merger/models.py`）

- **素材与输出**：`paths / names / output / mode / crf / preset / use_nvenc / base_spec / reencoded / flags / infos / source_size`。
- **预期校验**：`expected_duration / expected_frames / source_gaps`。
- **运行环境**：`ssd_enabled / ssd_dir / ffmpeg / ffprobe`。
- **界面与持久化**：`label / status / progress / cancel_event / pause_event / error / abandoned / created / verified / verify_detail / via_single / started / paused`。
- **裁剪与画面**：`trims / trim_mode / effective_duration / effective_frames / is_replace / scale_mode / unify_canvas / canvas_ratio / trim_drift`。
- **事件**：`cancel_event`、`pause_event` 为 `threading.Event`；暂停 = 挂起 FFmpeg 进程，继续后原地接上。

### 4.2 任务状态词表

`排队中 / 执行中 / 暂停中 / 已暂停 / 取消中 / 已取消 / 已中断 / 完成 / 完成·自检异常 / 失败`。

历史终态集合用于历史窗口筛选；在跑任务不进历史。

### 4.3 引擎数据类（`merge_core.py`）

- `MediaInfo`：编码、分辨率、帧率、时间基、时长、包数等探测结果。
- `HealthReport / HealthStatus`：体检结论与分级。
- `EpisodeInfo`：剧名与集数解析结果，供自动命名与分组。

## 5. 引擎契约（`merge_core.py` 函数分组）

| 分组 | 代表函数 | 职责 |
|---|---|---|
| 二进制定位 | `find_binary / has_nvenc` | 定位 ffmpeg/ffprobe；探测 NVENC 可用性 |
| 命名与分组 | `split_name / parse_episode_number / build_series_name / group_key_for / group_paths_by_name / scan_folder_videos / select_mergeable_paths` | 集数解析、剧名提取、分组、文件夹扫描 |
| 批量规划 | `plan_regularize_names / plan_segment_exports / plan_clip_exports / plan_screenshot_exports / plan_remux_exports` | 规整命名 dry-run、单文件多段导出、多源多段裁剪（模板命名 + 逐段微调 + 重名校验）、截图/转封装计划，纯规划不落盘 |
| 排序 | `natural_key / natural_cmp / natural_cmp_paths / sort_paths_naturally` | 自然序排序，列表与分组共用同一套规则 |
| 探测与体检 | `probe / probe_chapters / probe_track_streams / check_file_health / file_is_still_writing / wait_for_file_ready / collect_source_gaps / file_signature / count_video_packets` | 信息读取、健康判定、就绪等待、音轨/字幕轨枚举 |
| 规格选择 | `can_stream_copy / audio_params_match / select_base_spec / select_h264_spec / needs_reencode / pick_canvas_size / parse_canvas_ratio / canvas_size_for_ratio` | 判定能否无损、选重编码规格与画布 |
| 命令构造 | `build_single_reencode_cmd / build_copy_cmd / build_lossless_cmd / trim_range / build_copy_trim_cmd / build_screenshot_cmd / build_remux_cmd / build_track_extract_cmd / trim_segments / prepare_selective / normalize_timescales / write_concat_list / write_playlist` | 生成 FFmpeg 命令与中间列表 |
| 执行与自检 | `run_merge / verify_output / expected_output_duration / estimate_output / transfer_file_with_progress` | 跑合并、进度回调、成片自检与预估 |
| 章节与封装 | `build_chapter_list / write_mp4_chapters / probe_chapters` | 章节写入 MP4 |
| 清理与回收 | `cleanup_stale_temp_files / delete_files_to_recycle_bin / send_to_recycle_bin / make_temp_path` | 临时文件清理、回收站删除 |

## 6. 并发与线程模型

- **UI 线程**：Tkinter 主线程；所有控件读写只在主线程进行，worker 通过 `root.after(0, ...)` 回传。
- **执行线程**：`ThreadPoolExecutor` 跑队列任务；`run_merge()` 内部再起守护线程读取 FFmpeg stdout，主线程轮询取消 / 暂停标志（0.2s 间隔），避免阻塞在 read() 上。
- **暂停**：`pause_event` 置位后挂起子进程（Windows API），CPU/磁盘停下；继续后原地恢复。
- **取消**：`cancel_event` 置位后终止进程并返回失败；中途失败读取日志尾部作为错误原因。
- **代际隔离**：队列停止时用 `queue_generation` 让旧调度循环退出，避免旧线程继续派发。

## 7. 测试体系

- **批量入口**：`tests/_run_all.py`，逐个以子进程运行测试文件并汇总日志到 `tests/_all_tests.log`。
- **隔离口径**：队列文件用 `VIDEOMERGER_TASKS` 环境变量指向临时文件；测试不污染真实 `tasks.json`。
- **被测对象与兼容约束**：
  - 测试以 `import video_merger as vm` 访问 `VideoMergerApp / MergeTask` 及部分模块级函数；
  - 被测试 monkeypatch 的模块级函数必须仍解析到 `video_merger` 命名空间（当前为 `save_config / delete_files_to_recycle_bin / has_nvenc`），因此这些符号要继续由 `video_merger` 重新导出；
  - `VideoMergerApp` 类必须留在 `video_merger.py`：其方法裸调用的全局查找走该模块命名空间。
- **内核回归重点**：无损切点、帧级精确、时间基归一化、`-fps_mode passthrough`、`prepare_selective` 长度校验等既有行为，测试已覆盖；改动这些路径必须先跑对应用例。

## 8. 技术债与重构空间

| 项 | 现状 | 建议方向 | 风险 |
|---|---|---|---|
| 控制器体量 | `video_merger.py` 仍约 5500 行，界面构造、交互、队列、历史、持久化混在一个类 | 后续按 UI 面板 / 队列服务 / 持久化逐步拆分；先抽纯逻辑与数据，再动控件 | 拆分受测试命名空间约束，需保留兼容导出 |
| 测试硬编码路径 | 多个测试写死本机 FFmpeg 与项目目录绝对路径 | 提取为测试公共夹具，按环境变量 / 探测定位 | 不影响运行时，仅可移植性 |
| 命名/分组规则位置 | 在 `merge_core.py`，与引擎命令逻辑同文件 | 稳定后可抽到独立命名模块，便于扩展模板规则 | 列表与分组必须共用同一套规则，勿重复实现 |
| 错误原因展示 | 任务 `error` 字段已落盘，历史展示较简略 | 在历史/队列行补错误摘要展示，复用现有重试链路 | 注意列宽与长文本截断 |

## 9. P0 改动落位映射（对应 PRD 第 5 节）

### P0-1 输出命名模板

- **命名规则**：在 `merge_core` 命名分组（`build_series_name` 等）旁补模板渲染纯函数；占位符至少 `剧名 / 集数范围 / 序号 / 日期 / 自定义后缀`。
- **界面**：`video_merger.py` 输出命名处加模板选择/填写与候选预览；未填模板时走现有自动命名（向后兼容）。
- **落盘**：模板结果继续走现有重名检测与去重（`_output_taken / _unique_output_path`）。
- **测试**：复用 `test_naming_gui.py / test_naming_e2e.py / test_series_name.py` 口径，补模板渲染与回退用例。
- **已落地**：`build_series_parts`（剧名/范围分段，与 `build_series_name` 共用集号解析）+ `render_name_template`（占位符 `{name}/{range}/{index}/{date}/{suffix}`，空值清连接符、剔非法字符）；配置键 `name_template`（预设模板串，空=默认）、`name_suffix`（自定义后缀）；预设表 `NAME_TEMPLATE_CHOICES`，设置「常规」页下拉+后缀输入；渲染为空串时回退既有自动命名。测试 `test_name_template.py`。

### P0-2 失败原因回看与重试

- **模型**：`MergeTask.error / verify_detail` 已具备，无需改字段；补历史行错误摘要取数。
- **界面**：历史/队列失败行展示一行错误摘要；重试动作复用现有 `retry_failed_tasks` 链路。
- **边界**：原因缺失显示"未知错误"；重试不产重复产物（沿用重名去重）。

### P0-3 中断与重复操作稳定性

- **队列/持久化**：盘点取消、中断、退出、重复点击分支；补齐状态落盘与临时文件清理；确认重启后未完成任务可恢复。
- **清理**：复用 `cleanup_stale_temp_files` 与半成品输出删除逻辑；不改动成功路径。
- **验收**：异常路径无残留临时目录/半截成片；重复操作不产生重复任务或产物。
- **已落地**：调度器把任务派成「执行中」后立即 `_save_tasks()`，崩溃后重启可被识别为中断；`_load_tasks` 把在跑/暂停/取消中任务标「已中断」并 `_delete_partial_output` 清半成品，已完成成品与排队中任务不受影响；预处理失败（含整体停止的 abandoned 分支）统一先清临时文件再删半成品。测试 `test_stability_reload.py`（中断回收入库、成品保留、临时目录/文件/半成品清理）。

### P1-4 命名规则预览与冲突高亮

- **纯逻辑**：`scan_name_candidates(paths)` 静态标注候选成片名的重名（去扩展名、不区分大小写）与非法字符；不触发去重后缀，便于出片前先暴露冲突。
- **界面**：工具栏「命名预览」与「视图 → 命名预览…」打开预览窗口；候选 = 当前列表（自动分组拆批，单批走默认名/模板规则）+ 队列已有任务成片；重名 / 含非法字符行标红，底部汇总重名与非法字符计数。
- **已落地**：`_name_preview_candidates` 组包 + `open_name_preview` 窗口；测试 `test_name_preview.py`（纯函数标注 + 窗口冒烟）。

## 10. 内核不可回退约束（改动前必读）

- 重编码命令不得引入视频 `setpts`；必须保留 `-fps_mode passthrough`。
- `prepare_selective` 长度不符必须报错，不能放行。
- 高帧率素材时间基不足时 timescale 抬到 `1/90000`。
- 无损切割对齐关键帧；帧级精确走重编码，二者不可混用。
- 探测结论不落盘，恢复任务开工前必须重读素材。
- 自动删源素材只在自检通过后触发；替换任务（`is_replace`）一律不自动删源。

## 11. 后续扩展观察项（暂不立项）

缩略图/波形预览、音轨字幕轨道、容器转封装、片段列表 CSV、封面抽取、跨平台适配；立项前先做技术验证与使用反馈确认，不在本期改动范围内。
