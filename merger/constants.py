"""项目路径、文件类型与界面常量。"""

import sys
from pathlib import Path

# 应用名称与版本号（唯一出处；打包脚本、标题栏、变更日志都从这里取）
APP_NAME = "VideoMerger"
APP_VERSION = "0.2.9"


def _resolve_base_dir() -> Path:
    """配置 / 队列所在目录。

    源码运行时跟工程根走（本文件位于 merger/ 子包内，上一级才是根）；
    打包成 PyInstaller 单文件 exe 时，与解包临时目录 ``sys._MEIPASS``
    （每次启动都重建、退出后可能残留）解耦，落到 exe 所在目录，
    这样 config.json / tasks.json / 窗口几何在重启后仍然保留。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _resolve_base_dir()
CONFIG_PATH = BASE_DIR / "config.json"
TASKS_PATH = BASE_DIR / "tasks.json"
ICON_PATH = BASE_DIR / "VideoMerger.ico"

FILE_PATTERNS = (
    "*.mp4 *.mkv *.mov *.avi *.m4v *.ts *.webm *.flv *.wmv *.mpg *.mpeg *.3gp *.vob"
)

# 队列里最多保留这么多条历史，防止 tasks.json 无限增长
MAX_SAVED_TASKS = 200

# 画面比例菜单（照剪映的那一套排）。左边是下拉里显示的文字，右边是存进
# config 的值：auto=适应原始尺寸，"custom"=用户自己填。
CANVAS_RATIO_CHOICES: list[tuple[str, str]] = [
    ("适应（原始）", "auto"),
    ("自定义…", "custom"),
    ("16:9（西瓜视频）", "16:9"),
    ("4:3", "4:3"),
    ("2.35:1", "2.35:1"),
    ("2:1", "2:1"),
    ("1.85:1", "1.85:1"),
    ("9:16（抖音）", "9:16"),
    ("3:4", "3:4"),
    ("5.8寸", "5.8寸"),
    ("1:1", "1:1"),
]
