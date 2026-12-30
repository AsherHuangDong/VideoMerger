# Evidence Schema（证据与状态约定）

> 本文只定义本工具 VideoMerger 0.2.8 自有的状态码、运行元信息与证据记录格式；
> 不引入共享运行时、不统一外部语言或数据库，字段全部来自现有任务快照
> （`merger/models.py` 的 `MergeTask`）与删除决策审计（`merger/delete_policy.py`、
> `merger/audit.py`）。供本地体检、历史回溯与后续可信片库核对使用。

## 1. 统一状态码映射

任务在队列中的状态以中文文案存在 `MergeTask.status`，对外 / 落证据时映射到下面的
稳定小写码。映射只做翻译，不改变界面展示文案。

| 中文 `status` | 稳定 code | 含义 | 自检前提 |
|---|---|---|---|
| 排队中 | `queued` | 已入队，等待 worker 接手 | 未自检 |
| 执行中 | `running` | worker 已接手，FFmpeg 进程在跑 | 未自检 |
| 暂停中 | `pausing` | FFmpeg 进程挂起中 | 未自检 |
| 已暂停 | `paused` | 任务被暂停，可继续 | 未自检 |
| 取消中 | `cancelling` | 取消流程进行中 | 未自检 |
| 已取消 | `cancelled` | 任务被取消，素材原样保留 | 未自检 |
| 完成 | `completed` | 成片生成且输出自检通过 | 已自检通过 |
| 完成·自检异常 | `completed_unverified` | 成片生成，但自检未通过 | 已自检未通过 |
| 失败 | `failed` | 合并 / 自检报错中断 | 未自检或自检失败 |
| 已中断 | `interrupted` | 队列整体停止时尚未完成 | 未自检 |

### 1.1 自检结论码

`MergeTask.verified`（bool）与 `MergeTask.verify_detail`（自检结论原文）合成自检结论：

| 条件 | 稳定 code | 说明 |
|---|---|---|
| `verified == true` | `verify_passed` | 时长 / 帧数 / 音轨 / 静音等核对通过 |
| `verified == false` 且任务走到自检 | `verify_failed` | 核对未通过，`verify_detail` 保留具体不符项 |
| 任务未走到自检（取消 / 失败 / 中断） | `verify_skipped` | 没有自检结论，不参与通过 / 失败统计 |

### 1.2 删除决策原因码

自动删源决策（`merger/delete_policy.py`）的 `reason` 字段取值：

| reason_code | 含义 | 是否删源 |
|---|---|---|
| `delete` | 判定允许删除，`files` 为可删候选 | 是 |
| `not_verified` | 输出自检未通过，素材原样保留 | 否 |
| `playlist_mode` | 播放列表任务只生成引用清单，无成片 | 否 |
| `auto_delete_disabled` | 设置中关闭了自动删源 | 否 |
| `partial_source` | 时间裁剪 / 片段替换，素材还有未用到的内容 | 否 |
| `empty_candidates` | 过滤后没有可删候选 | 否 |

被逐条排除的素材按 `excluded` 分组，组内键取值：

| excluded 键 | 含义 |
|---|---|
| `missing` | 文件已不存在，不算失败也不再删 |
| `output_equals_source` | 输出与素材同名同路径，绝不删 |
| `protected` | 片头 / 片尾模板复用，受保护 |
| `in_use` | 被其他排队 / 执行中任务占用 |

## 2. 运行元信息（run metadata）

每条任务 / 证据可携带的元信息字段，全部取自 `MergeTask` 现有快照；类型以 Python
标注为准，落 JSONL 时按 JSON 类型序列化。

| 字段 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `task_id` | string | `label` 或 `output` | 任务标识；优先用任务名，缺省回落到成片路径 |
| `label` | string | `MergeTask.label` | 任务展示名 |
| `output` | string | `MergeTask.output` | 成片绝对路径 |
| `paths` | string[] | `MergeTask.paths` | 本次参与合并的素材原始路径 |
| `mode` | string | `MergeTask.mode` | 出片模式：`lossless` / `h264` / `h265` / `av1` / `playlist` |
| `kind` | string | `MergeTask.kind` | 任务大类：`merge` 合并 / 替换，`crop` 片段裁剪 |
| `is_replace` | bool | `MergeTask.is_replace` | 是否片段替换任务 |
| `crf` | int | `MergeTask.crf` | 重编码质量参数（流复制时为默认值） |
| `preset` | string | `MergeTask.preset` | 编码预设 |
| `reencoded` | int[] | `MergeTask.reencoded` | 被重编码的素材序号 |
| `source_size` | int | `MergeTask.source_size` | 素材总字节数 |
| `expected_duration` | number | `MergeTask.expected_duration` | 预期成片时长（秒） |
| `effective_duration` | number | `MergeTask.effective_duration` | 裁剪后预期时长；0 表示未裁剪 |
| `expected_frames` | int | `MergeTask.expected_frames` | 预期成片帧数 |
| `effective_frames` | int | `MergeTask.effective_frames` | 裁剪后预期帧数 |
| `source_gaps` | array | `MergeTask.source_gaps` | 源素材帧数缺口记录，每项 `[名称, 缺帧数, 缺秒数]` |
| `protected_paths` | string[] | `MergeTask.protected_paths` | 不参与自动删除的片头 / 片尾模板 |
| `status` | string | `MergeTask.status` | 中文状态原文，映射码见第 1 节 |
| `verified` | bool | `MergeTask.verified` | 输出自检是否通过 |
| `verify_detail` | string | `MergeTask.verify_detail` | 自检结论原文（含接缝 / 音量提示） |
| `created` | number | `MergeTask.created` | 入队时间（epoch 秒） |
| `metadata` | object | `MergeTask.metadata` | 成片容器标签（title / artist / comment / date） |

## 3. 证据记录格式（JSONL）

### 3.1 存储位置与通道

- 文件：可写数据目录下的 `delete_audit.jsonl`（源码运行=工程根，单文件包=exe 同级）；
  测试与便携部署可用环境变量 `VIDEOMERGER_AUDIT` 覆盖路径。
- 每行一条 JSON 记录（UTF-8，追加写），删除通道固定为回收站：
  - `channel = "recycle_bin"`：素材经回收站删除，可还原；
  - `channel = "none"`：保留决策，未走删除通道。
- 写入失败只静默跳过，不影响合并主流程。

### 3.2 删除决策证据 JSON Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "VideoMerger 删除决策审计记录",
  "type": "object",
  "required": ["timestamp", "task_id", "decision", "reason", "files", "channel"],
  "additionalProperties": true,
  "properties": {
    "timestamp": {
      "type": "string",
      "description": "本地时间，格式 YYYY-MM-DD HH:MM:SS"
    },
    "ts": {
      "type": "number",
      "description": "epoch 秒"
    },
    "task_id": {
      "type": "string",
      "description": "任务标识，取任务名或成片路径"
    },
    "decision": {
      "type": "string",
      "enum": ["delete", "keep"],
      "description": "delete=允许删除 files；keep=保留素材"
    },
    "reason": {
      "type": "string",
      "enum": [
        "delete",
        "not_verified",
        "playlist_mode",
        "auto_delete_disabled",
        "partial_source",
        "empty_candidates"
      ]
    },
    "files": {
      "type": "array",
      "items": { "type": "string" },
      "description": "决策涉及的素材路径；delete 时为实际交给回收站的清单"
    },
    "channel": {
      "type": "string",
      "enum": ["recycle_bin", "none"]
    },
    "excluded": {
      "type": "object",
      "description": "被逐条排除的素材，按原因码分组",
      "additionalProperties": {
        "type": "array",
        "items": { "type": "string" }
      },
      "properties": {
        "missing": { "type": "array", "items": { "type": "string" } },
        "output_equals_source": { "type": "array", "items": { "type": "string" } },
        "protected": { "type": "array", "items": { "type": "string" } },
        "in_use": { "type": "array", "items": { "type": "string" } }
      }
    },
    "failed": {
      "type": "array",
      "items": { "type": "string" },
      "description": "回收站删除失败的素材（仅 delete 决策携带）"
    }
  }
}
```

### 3.3 记录样例

删除（回收站）：

```json
{"timestamp": "2026-12-31 10:20:31", "ts": 1767157231.42, "task_id": "合集01", "decision": "delete", "reason": "delete", "files": ["D:/girls/合集01.mp4", "D:/girls/合集02.mp4"], "channel": "recycle_bin", "excluded": {"protected": ["D:/girls/片头.mp4"]}, "failed": []}
```

保留（自检未通过）：

```json
{"timestamp": "2026-12-31 10:21:02", "ts": 1767157262.10, "task_id": "合集02", "decision": "keep", "reason": "not_verified", "files": [], "channel": "none"}
```

## 4. 命令行导出与可还原标记

独立出口 `merger/audit_cli.py`（不依赖 Tkinter / `video_merger`），命令行或脚本可直接调用：

```
py -3.12 -m merger.audit_cli [--format json|csv] [--out 路径]
        [--decision delete|keep] [--from 起始时间] [--to 结束时间] [--audit 路径]
```

- 审计文件缺省走可写数据目录；`VIDEOMERGER_AUDIT` 环境变量或 `--audit` 可覆盖。
- 时间边界接受 `YYYY-MM-DD` 或 `YYYY-MM-DD HH:MM:SS`（也可给 epoch 秒），闭区间。
- CSV 交由标准库 `csv` 转义逗号 / 引号，UTF-8 带 BOM，中文不丢；JSON 保留完整结构。

导出视图在原始记录字段上派生 `restorable` 标记：

| 导出字段 | 来源 | 说明 |
|---|---|---|
| `timestamp` | 原始记录 | 本地时间 `YYYY-MM-DD HH:MM:SS` |
| `task_id` | 原始记录 | 任务标识 |
| `decision` | 原始记录 | `delete` / `keep` |
| `reason` | 原始记录 | 删除决策原因码（见 1.2） |
| `channel` | 原始记录 | `recycle_bin` / `none` |
| `restorable` | 派生 | `channel == "recycle_bin"` 为 `true`；其余为 `false` |
| `files` | 原始记录 | 删除前的原始绝对路径；回收站内部路径在系统层不可得，不另行记录 |
| `excluded` | 原始记录 | 按原因码分组的被排除素材（JSON 串） |
| `failed` | 原始记录 | 回收站删除失败的素材 |

> 可还原口径：`restorable=true` 仅表示该文件经回收站通道删除、可从回收站手动还原；
> 原始绝对路径保留在 `files` 中，不代表回收站内部条目可被程序直接读取。

## 5. 边界约定

- 证据只记录本地事实：路径、决策、原因、删除通道；不上传任何服务器或网站。
- 状态码与原因码为封闭枚举；后续新增分支必须先在本表登记，再落到 `delete_policy.py`。
- 历史任务落盘字段（`tasks.json`）保持既有结构；本 schema 不回写旧记录，只约束新证据。
