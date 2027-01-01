"""使用 Cocoa 提供的标题栏、窗口按钮和系统菜单。"""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QMainWindow, QScrollArea

from backend.branding import MAC_APP_NAME
from backend.config import BUILD_NUMBER, VERSION, config, tr
from ui.mac_settings import SettingsWindow
from ui.mac_update import MacUpdater
from ui.migration_interface import MigrationInterface


class MacWindow(QMainWindow):
    def install_workspace(self):
        self.migration = MigrationInterface()
        scroll = QScrollArea()
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.migration)
        self.setCentralWidget(scroll)
        self.preferences = SettingsWindow(self)
        self.updater = MacUpdater(self)
        self.migration.preferences.clicked.connect(self.show_settings)
        self.setMinimumSize(640, 480)
        self._create_menu()
        QApplication.instance().applicationStateChanged.connect(self._on_activation)

    def show_settings(self):
        self.preferences.showNormal()
        self.preferences.raise_()
        self.preferences.activateWindow()

    def show_about(self):
        from AppKit import NSApplication
        NSApplication.sharedApplication().orderFrontStandardAboutPanelWithOptions_({
            "ApplicationName": MAC_APP_NAME,
            "ApplicationVersion": VERSION,
            "Version": str(BUILD_NUMBER),
        })

    def _create_menu(self):
        chinese = config.interface.value in ("ch", "chinese_cht")
        file_menu = self.menuBar().addMenu("文件" if chinese else "File")
        window_menu = self.menuBar().addMenu("窗口" if chinese else "Window")

        def action(menu, title, key, callback, role=QAction.NoRole):
            item = QAction(title, self)
            item.setMenuRole(role)
            item.setShortcut(QKeySequence(key))
            item.triggered.connect(callback)
            menu.addAction(item)
            return item

        # Qt 的 Ctrl 在 macOS 映射到 Command，Meta 映射到 Control。
        action(file_menu, tr["SubtitleExtractorGUI"]["Open"] + "…", QKeySequence.Open,
               self._open_video)
        action(file_menu, "关闭窗口" if chinese else "Close Window", QKeySequence.Close, self.close)
        self.about_action = action(file_menu, ("关于" if chinese else "About ") + MAC_APP_NAME,
                                   "", self.show_about, QAction.AboutRole)
        action(file_menu, "检查更新…" if chinese else "Check for Updates…", "",
               self.updater.check, QAction.ApplicationSpecificRole)
        action(file_menu, "设置…" if chinese else "Settings…", "Ctrl+,",
               self.show_settings, QAction.PreferencesRole)
        action(file_menu, "退出" if chinese else "Quit", QKeySequence.Quit,
               QApplication.quit, QAction.QuitRole)
        self.minimize_action = action(window_menu, "最小化" if chinese else "Minimize",
                                      "Ctrl+M", self.showMinimized)
        self.fullscreen_action = action(window_menu, "全屏" if chinese else "Full Screen",
                                        "Meta+Ctrl+F", self._toggle_fullscreen)
        self.fullscreen_action.setCheckable(True)
        window_menu.aboutToShow.connect(self._update_window_menu)
        window_menu.addSeparator()
        action(window_menu, "字幕迁移", "Ctrl+1", self.show_workspace)

    def _update_window_menu(self):
        visible = self.isVisible() and not self.isMinimized()
        self.minimize_action.setEnabled(visible and not self.isFullScreen())
        self.fullscreen_action.setEnabled(visible)
        self.fullscreen_action.setChecked(self.isFullScreen())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._update_window_menu()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_window_menu()

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _on_activation(self, state):
        if state == Qt.ApplicationActive and not self.isVisible() and not self.preferences.isVisible():
            self.show()

    def show_workspace(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _open_video(self):
        page = self.migration
        if page.editor_job or (page.queue_job and page.queue_job.stopping):
            return
        if not page.queue.isHidden():
            page.show_editor()
            if not page.queue.isHidden():
                return
        use_b = page.a.isHidden() or (not page.b.isHidden() and
                (page.a.path or (page.external and not page.audio_sync and not page.b.path)))
        (page.b if use_b else page.a).pick()
