#!/usr/bin/env python
"""应用入口。各平台共用业务页面，由窗口类负责导航和系统交互。"""

import multiprocessing
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from qfluentwidgets import InfoBar, Theme, setFontFamilies, setTheme

from backend.branding import MAC_APP_ICON, MAC_APP_NAME
from backend.config import VERSION, config, tr
from backend.tools.process_manager import ProcessManager
from ui.window_geometry import restore_window, save_window

if sys.platform == "darwin":
    from ui.mac_window import MacWindow as PlatformWindow
    APP_NAME = MAC_APP_NAME
else:
    from ui.fluent_window import DesktopWindow as PlatformWindow
    APP_NAME = tr["SubtitleExtractorGUI"]["Title"]


class SubtitleExtractorGUI(PlatformWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        if sys.platform == "darwin":
            self.install_workspace()
        else:
            from ui.advanced_setting_interface import AdvancedSettingInterface
            from ui.home_interface import HomeInterface
            from ui.timeline_sync_interface import TimelineSyncInterface
            self.homeInterface = HomeInterface(self)
            self.timelineSyncInterface = TimelineSyncInterface(self)
            self.advancedSettingInterface = AdvancedSettingInterface(self)
            self.install_pages(self.homeInterface, self.timelineSyncInterface, self.advancedSettingInterface)
        self._normal_margins = restore_window(self, config)
        config.appRestartSig.connect(self._show_restart_tooltip)
        if config.checkUpdateOnStartup.value and sys.platform == "darwin":
            QTimer.singleShot(2000, self, lambda: self.updater.check(automatic=True))
        elif config.checkUpdateOnStartup.value:
            QTimer.singleShot(2000, self, lambda: self.advancedSettingInterface.check_update(ignore=True))

    def _show_restart_tooltip(self):
        if hasattr(self, "preferences"):
            self.preferences.setWindowTitle("字幕工坊设置 · 重启后切换语言")
        else:
            InfoBar.success("Updated successfully", "Configuration takes effect after restart",
                            duration=5000, parent=self)

    def closeEvent(self, event):
        save_window(self, config, self._normal_margins)
        super().closeEvent(event)

    def shutdown(self):
        if self.isVisible():
            save_window(self, config, self._normal_margins)
        if hasattr(self, "migration"):
            self.migration.shutdown()
            self.updater.shutdown()
        ProcessManager.instance().terminate_all()
        if hasattr(self, "homeInterface") and self.homeInterface.video_cap is not None:
            self.homeInterface.video_cap.release()


def main():
    multiprocessing.freeze_support()
    multiprocessing.set_start_method("spawn")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    mac = sys.platform == "darwin"
    icon = MAC_APP_ICON if mac else "vse.ico"
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "design" / icon)))
    if mac:
        app.setQuitOnLastWindowClosed(False)
        setFontFamilies([app.font().family(), "PingFang SC"])

        def sync_theme(scheme):
            setTheme(Theme.DARK if scheme == Qt.ColorScheme.Dark else Theme.LIGHT, save=False)

        sync_theme(app.styleHints().colorScheme())
        app.styleHints().colorSchemeChanged.connect(sync_theme)
    else:
        app.setAttribute(Qt.AA_DontCreateNativeWidgetSiblings)

    window = SubtitleExtractorGUI()
    app.aboutToQuit.connect(window.shutdown)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
