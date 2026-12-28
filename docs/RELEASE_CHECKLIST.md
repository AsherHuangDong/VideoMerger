# 发布校验清单

打包发版前逐项核对；脚本为 `scripts/build_release.ps1`，版本号唯一出处 `merger/constants.py` 的 `APP_VERSION`。

## 1. 提交前回归

- [ ] Python 3.12 全量回归通过：`python tests/_run_all.py`，日志 `tests/_all_tests.log` 无 `rc=1`、无「失败 N 项」。
- [ ] 静态门禁通过：`python tests/_static_check.py`（仅「未使用导入」提示可接受）。
- [ ] `config.json` / `tasks.json` 已还原用户基线，未被测试污染；临时产物、`vm_*` 目录已清理。
- [ ] `git status --short` 只含预期改动，`__pycache__/`、日志、`config.json`、`tasks.json` 不入库。

## 2. 打包产物

- [ ] 运行 `pwsh scripts/build_release.ps1`（或指定 `-Python` 指向 3.12 解释器），PyInstaller 退出码为 0。
- [ ] `dist/VideoMerger.exe` 存在；版本副本 `dist/VideoMerger-<APP_VERSION>.exe` 存在且版本号与 `constants.py` 一致。
- [ ] 图标 `VideoMerger.ico` 已被打包（存在时脚本自动加 `--icon`）。
- [ ] 可选依赖 `tkinterdnd2` 已装时加入隐藏导入；未装时打包不报错。
- [ ] 打包后无残留 `.spec`（除非 `-KeepSpec`）。

## 3. 干净机 / 实机启动复核

> 本机冒烟只验证产物生成；干净机复核需在未装 Python 运行时的 Windows 上执行。

- [ ] 双击 exe 可启动，主界面与顶部标签导航正常，不弹控制台黑框。
- [ ] 未安装 FFmpeg 时，界面提示未找到并允许手动选择路径；不会静默卡死。
- [ ] 选择一个含视频的文件夹，素材列表、缩略图时间线、波形、候选切点标注正常显示。
- [ ] 跑一次小批量合并（H264 重编码 + 无损各一条），成片可正常播放、音画同步。
- [ ] 混流一条附加音轨 / 字幕，首轨带 default，MP4 下 HEVC 成片 codec tag 为 `hvc1`。
- [ ] 退出后 `%TEMP%` 下无本工具残留半成品（除日志目录）。

## 4. 发版入库

- [ ] CHANGELOG 版本段与 `APP_VERSION` 一致，新增功能 / 工程化 / 已知限制齐备。
- [ ] 提交信息沿用 `feat:`/`fix:`/`refactor:` 中文描述，`git push origin main`。
- [ ] 如需分发，在 GitHub 按版本号上传 `VideoMerger-<version>.exe`。
