# C2 控制器拆分方案（独立重构批次）

> 目标：把 `video_merger.py` 单类（约 8.1k 行、213 个方法）按职责逐步抽离到 `merger.*` 子包，
> 控制器只保留 Tkinter 编排与 `VideoMergerApp` 类。**纯重构，不夹带功能改动**；每批独立提交、回归门禁全绿。

## 1. 现状与已落地批次

- 分层基线：引擎 `merge_core.py`、模型 `merger/models.py`、配置 `merger/config.py`、工具 `merger/utils.py`、常量 `merger/ui_constants.py`。
- **批次 0（已落地）**：界面常量、状态标签纯函数下沉 `merger/ui_constants.py`，控制器再导出同名符号。
- **批次 1（已落地）**：任务快照序列化 `task_to_dict` / `task_from_dict` 下沉 `merger/models.py`，控制器保留同名委托方法。

## 2. 硬性兼容约束（拆分不得破坏）

测试直接实例化 `VideoMergerApp(root)` 并访问实例属性与类方法，下列契约必须保留在控制器类上：

- 类名 `VideoMergerApp` 必须留在 `video_merger.py`（暂不搬到子包）。
- 被测试 monkeypatch 的类方法（须保留同名、签名兼容）：
  `start_probe`、`_auto_delete_sources`、`_show_precheck`、`confirm_truncated_sources`、`_ensure_queue`、
  `_task_to_dict`、`_task_from_dict`、`on_canvas_ratio_changed`、`_launch_task`。
- 被测试访问的实例属性（名称不得改）：`paths`、`tasks`、`tree`、`infos`、`task_tree`、`mode_var`、`output_dir_var`、
  `config`、`trim_mode_var`、`archive_var`、`auto_delete_var`、`probe_pending`、`probe_running`、`tasks`、`task_tree`。
- 模块级被测试替换的再导出符号（控制器须继续同名导入）：
  `save_config`、`probe`、`delete_files_to_recycle_bin`、`has_nvenc`。
- 被测试调用的实例方法：`check_free_space`、`_cleanup_temps`、`_delete_partial_output` 等，下沉时在类上保留同名委托壳。

## 3. 建议批次（先纯逻辑/数据，后控件/服务）

### 批次 2：无控件状态的纯函数下沉（低风险，已落地）

候选方法（接参数、不读 `self` 控件变量）：

- `check_free_space(target, needed_bytes)` → `merger/utils.py`（磁盘空间核对）。
- `_norm_path(path)` → `merger/utils.py`（路径归一）。
- `_cleanup_temps(temps)` / `_delete_partial_output(output)` → `merger/utils.py`（临时件清理）。
- `_task_matches_keyword` / `_in_time_range` / `_task_time_text` → `merger/models.py`（历史过滤与时间展示纯函数）。
- `_clamp_trims(pairs, infos)`：依赖 `merge_core.trim_range`，下沉到 `merge_core` 侧而非 `merger/utils`，避免反向依赖。

> 下沉后控制器类方法保留 `@staticmethod`/实例委托壳，行为不变。

### 批次 3：队列与持久化服务抽离（中风险，独立批次）

- `_load_tasks` / `_save_tasks` / `_task_to_dict` / `_task_from_dict` 周边的持久化读写，
  抽成 `merger/task_store.py`（读盘/写盘/损坏记录容错），控制器只接 `load()/save()`。
- 队列调度：`_ensure_queue`、`_queue_scheduler`、`_run_queued_task`、`_active_tasks`、
  `_prepare_task_sources`、`_maybe_finish_queue`、`_requeue_task` 抽成队列服务，与界面刷新解耦。

### 批次 4：面板构建与交互分组（中高风险，最后做）

- 主素材列表、设置弹窗、裁剪时间线页、导出工具页（截图/GIF/转封装/音轨字幕）、历史窗口，
  按 `merger/ui/` 面板模块分组；控制器持有面板实例并转发事件。
- 此批次前先补界面层测试（目前测试多直接实例化主类），避免拆面板后覆盖不到交互。

## 4. 门禁与回归

- 每批：`python -m py_compile` 控制器与下沉模块 → `tests/_static_check.py` 门禁 → `tests/_run_all.py` 全量回归 0 失败。
- 提交前还原 `config.json` 基线、清理 `%TEMP%` 下 `vm_*` 残留；`git status` 只含预期改动。
- 不新增第三方运行时依赖；引擎与 `merger.*` 不得 import 界面层；控制台子进程必须带无窗口 flag。
