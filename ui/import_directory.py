"""所有文件导入入口共用最近一次成功导入的目录，与输出设置分开。"""
from pathlib import Path
from time import monotonic_ns

from PySide6.QtCore import QSettings

from backend.config import config


_last_import = 0


def _settings():
    return QSettings(str(Path(config.file).with_name("imports.ini")), QSettings.IniFormat)


def import_directory():
    folder = _settings().value("directory", "", type=str)
    return folder if folder and Path(folder).is_dir() else str(Path.home())


def remember_import(path, selected_at=None):
    # 视频加载是异步的，较早选择的大文件可能比后选的字幕更晚就绪。
    global _last_import
    selected_at = selected_at or monotonic_ns()
    if selected_at < _last_import:
        return
    _last_import = selected_at
    settings = _settings()
    settings.setValue("directory", str(Path(path).absolute().parent))
    settings.sync()
