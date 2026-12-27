"""视频无损合并工具的内部包。

分层：
- constants：路径、扩展名、界面常量
- utils：格式化 / 时间码 / 文件名等纯函数
- naming：集号识别、剧名归组与成片/规整命名规划
- models：合并任务数据模型
- config：本地配置读写
merge_core.py 是 FFmpeg 引擎；video_merger.py 是 Tkinter 界面与控制器入口。
"""
