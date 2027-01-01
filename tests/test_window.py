"""运行 python -m unittest discover -s tests。macOS 的 Cocoa 测试会短暂显示窗口。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QMargins, QRect, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.window_geometry import fit_window


class GeometryTest(unittest.TestCase):
    def fit(self, rect):
        return fit_window(rect, [QRect(0, 30, 1440, 830), QRect(-1280, 0, 1280, 800)],
                          QMargins(0, 28, 0, 0), QSize(640, 480))

    def test_secondary_screen_and_zero_origin(self):
        for rect in (QRect(-1280, 0, 1000, 650), QRect(0, 30, 960, 700)):
            self.assertEqual(self.fit(rect), rect)

    def test_unplugged_screen(self):
        self.assertEqual(self.fit(QRect(3000, 120, 1000, 600)), QRect(220, 131, 1000, 600))

    def test_titlebar_and_dock(self):
        self.assertEqual(self.fit(QRect(-20, 0, 1800, 1100)), QRect(0, 30, 1440, 802))


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class MacWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from gui import SubtitleExtractorGUI, config
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(config, "file", Path(tmp.name) / "config.json"))
        for item in (config.checkUpdateOnStartup, config.windowX, config.windowY,
                     config.windowW, config.windowH):
            self.addCleanup(setattr, item, "value", item.value)
        config.checkUpdateOnStartup.value = False
        config.windowX.value = config.windowY.value = None
        self.window = SubtitleExtractorGUI()
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.addCleanup(self.window.shutdown)
        self.window.show()
        QTest.qWait(150)

    def test_update_check_and_deferred_install(self):
        from backend import mac_update
        from ui.mac_update import blocked
        w = self.window
        updater = w.updater
        with patch.object(mac_update, "latest", return_value=None):
            w.preferences.update_button.click()
            self.assertTrue(updater.job.wait(3000))
            QTest.qWait(80)
            self.assertIn("已是最新版本", w.preferences.update_status.text())
            self.assertTrue(w.preferences.update_button.isEnabled())
        self.assertFalse(blocked(w.migration))
        with patch.object(w.migration.queue, "active", object()):
            self.assertIn("任务", blocked(w.migration))
        w.migration.basename.setText("草稿")
        self.assertIn("草稿", blocked(w.migration))
        with patch.object(mac_update, "latest", return_value=mac_update.Release("3.0", 1)), \
                patch.object(mac_update, "stage") as stage:
            updater.installed = Path("/Applications") / mac_update.APP
            updater.check(automatic=True)
            self.assertTrue(updater.job.wait(3000))
            QTest.qWait(80)
            stage.assert_not_called()
            self.assertIn("3.0", w.preferences.update_status.text())

    def test_manual_update_waits_and_can_be_cancelled(self):
        from backend import mac_update
        w = self.window
        updater = w.updater
        with tempfile.TemporaryDirectory() as directory:
            updater.installed = Path(directory)
            stage = updater.installed / ".subtitle-update-test"
            stage.mkdir()
            w.migration.basename.setText("草稿")
            with patch.object(mac_update, "latest", return_value=mac_update.Release("3.0", 1)), \
                    patch.object(mac_update, "stage", return_value=stage), \
                    patch.object(mac_update, "launch_installer") as launch:
                w.preferences.update_button.click()
                self.assertTrue(updater.job.wait(3000))
                QTest.qWait(80)
                self.assertIn("草稿", w.preferences.update_status.text())
                self.assertIsNone(updater.deadline)
                w.migration.basename.clear()
                updater._install_when_idle()
                self.assertIsNotNone(updater.deadline)
                w.preferences.cancel_update.click()
                self.assertFalse(stage.exists())
                self.assertFalse(updater.timer.isActive())
                launch.assert_not_called()

    def test_workspace_and_independent_preferences(self):
        w = self.window
        self.assertIs(w.centralWidget().widget(), w.migration)
        self.assertFalse(hasattr(w, "homeInterface"))
        self.assertFalse(hasattr(w, "timelineSyncInterface"))
        w.migration.preferences.click()
        QTest.qWait(80)
        self.assertTrue(w.preferences.isWindow() and w.preferences.isVisible())
        tabs = w.preferences.tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ["通用", "OCR 识别", "视频处理"])
        self.assertFalse(hasattr(w.preferences, "advanced"))
        self.assertFalse(hasattr(w, "advancedSettingInterface"))
        for i in range(tabs.count()):
            w.preferences.tabs.setCurrentIndex(i)
            QTest.qWait(20)
        w.preferences.close()
        self.assertTrue(w.isVisible())
        self.assertFalse(w.preferences.isVisible())

    def test_build_number_in_preferences_and_about(self):
        from backend.branding import MAC_APP_NAME
        from backend.config import BUILD_NUMBER, VERSION
        from PySide6.QtGui import QAction
        w = self.window
        self.assertEqual(w.preferences.version_label.text(), f"v{VERSION}（构建号 {BUILD_NUMBER}）")
        self.assertEqual(w.about_action.menuRole(), QAction.AboutRole)
        with patch("AppKit.NSApplication") as application:
            w.about_action.trigger()
            application.sharedApplication().orderFrontStandardAboutPanelWithOptions_.assert_called_once_with({
                "ApplicationName": MAC_APP_NAME,
                "ApplicationVersion": VERSION,
                "Version": str(BUILD_NUMBER),
            })

    def test_settings_apply_without_restarting(self):
        from gui import config
        w = self.window
        for item in (config.ocrEngine, config.mode, config.generateTxt, config.saveDirectory, config.queueByDefault):
            self.addCleanup(setattr, item, "value", item.value)
        prefs = w.preferences
        self.assertTrue(prefs.queue_default.isChecked())
        prefs.queue_default.click()
        self.assertFalse(w.migration.queue_by_default)
        self.assertNotIn("队列", w.migration.start.text())
        prefs.queue_default.click()
        self.assertEqual(w.migration.start.text(), "加入并开始队列")
        self.assertEqual(prefs.ocr_engine.currentData(), "paddle")
        prefs.ocr_engine.setCurrentIndex(prefs.ocr_engine.findData("vision"))
        self.assertEqual(w.migration.ocr_engine.currentData(), "vision")
        self.assertFalse(prefs.ocr_mode.isEnabled())
        self.assertFalse(prefs.drop_score.isEnabled())
        prefs.ocr_engine.setCurrentIndex(prefs.ocr_engine.findData("paddle"))
        self.assertTrue(prefs.ocr_mode.isEnabled())
        self.assertTrue(prefs.drop_score.isEnabled())
        mode = prefs.ocr_mode
        index = (mode.currentIndex()+1) % mode.count()
        mode.setCurrentIndex(index)
        self.assertEqual(w.migration.ocr_mode.currentData(), mode.currentData())
        config.set(config.generateTxt, not config.generateTxt.value)
        self.assertEqual(w.migration.txt.isChecked(), config.generateTxt.value)
        directory = Path(config.file).parent
        config.set(config.saveDirectory, str(directory))
        self.assertEqual(w.migration._destination(), directory)
        self.assertEqual(prefs.folder.text(), str(directory))
        self.assertTrue(Path(config.file).is_file())

    def test_extraction_performance_settings(self):
        import json
        from gui import config
        for item in (config.performanceMode, config.videoSubFinderCpuCores):
            self.addCleanup(setattr, item, "value", item.value)
        prefs = self.window.preferences
        prefs.tabs.setCurrentIndex(2)
        self.assertEqual(prefs.performance.currentData(), config.performanceMode.value)
        prefs.performance.setCurrentIndex(prefs.performance.findData("eco"))
        self.assertIn("OCR 1 线程", prefs.performance_hint.text())
        prefs.thread_limit.setValue(1)
        self.assertIn("字幕定位 1 线程", prefs.performance_hint.text())
        prefs.performance.setCurrentIndex(prefs.performance.findData("balanced"))
        self.assertIn("OCR 2 线程", prefs.performance_hint.text())
        data = json.loads(Path(config.file).read_text(encoding="utf-8"))
        self.assertEqual(data["Migration"]["PerformanceMode"], "balanced")

    def test_native_preferences_preserve_active_controls(self):
        from gui import config
        from PySide6.QtWidgets import QFileDialog
        from backend.tools.constant import VideoSubFinderDecoder
        prefs = self.window.preferences
        for item in (config.saveDirectory, config.dropScore, config.thresholdTextSimilarity,
                     config.subtitleAreaDeviationRate, config.videoSubFinderDecoder):
            self.addCleanup(setattr, item, "value", item.value)
        folder = str(Path(config.file).parent)
        with patch.object(QFileDialog, "getExistingDirectory", side_effect=[folder, ""]):
            prefs.choose_folder.click()
            prefs.choose_folder.click()
        self.assertEqual(prefs.folder.text(), folder)
        self.assertEqual(self.window.migration._destination(), Path(folder))
        for control, item in ((prefs.drop_score, config.dropScore), (prefs.similarity, config.thresholdTextSimilarity),
                              (prefs.deviation, config.subtitleAreaDeviationRate)):
            updated = (item.value + 1) % 100
            control.setValue(updated)
            self.assertEqual(item.value, updated)
        prefs.decoder.setCurrentIndex(prefs.decoder.findData(VideoSubFinderDecoder.FFMPEG))
        self.assertEqual(config.videoSubFinderDecoder.value, VideoSubFinderDecoder.FFMPEG)
        self.assertIn("FFmpeg", prefs.decoder_hint.text())

    def test_cocoa_buttons(self):
        if self.app.platformName() != "cocoa":
            self.skipTest("需要 Cocoa 桌面")
        import AppKit
        import objc
        from gui import config
        w = self.window
        native = objc.objc_object(c_void_p=int(w.winId())).window()
        close, minimize, zoom = [native.standardWindowButton_(i) for i in range(3)]
        for button in (close, minimize, zoom):
            self.assertTrue(button.isEnabled() and not button.isHidden())
        self.assertLess(close.frame().origin.x, minimize.frame().origin.x)
        self.assertLess(minimize.frame().origin.x, zoom.frame().origin.x)
        original = w.frameGeometry()
        minimize.performClick_(None)
        QTest.qWait(1000)
        self.assertTrue(native.isMiniaturized())
        w.show_workspace()
        QTest.qWait(1000)
        self.assertFalse(w.isMinimized())
        zoom.performClick_(None)
        QTest.qWait(1400)
        self.assertTrue(w.isFullScreen())
        w._toggle_fullscreen()
        QTest.qWait(1400)
        self.assertEqual(w.frameGeometry(), original)
        close.performClick_(None)
        QTest.qWait(250)
        self.assertFalse(w.isVisible())
        self.assertEqual((config.windowX.value, config.windowY.value), original.getRect()[:2])
        app = AppKit.NSApp()
        app.delegate().applicationShouldHandleReopen_hasVisibleWindows_(app, False)
        QTest.qWait(250)
        self.assertTrue(w.isVisible())
