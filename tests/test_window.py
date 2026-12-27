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

    def test_workspace_and_independent_preferences(self):
        w = self.window
        self.assertIs(w.centralWidget().widget(), w.migration)
        self.assertFalse(hasattr(w, "homeInterface"))
        self.assertFalse(hasattr(w, "timelineSyncInterface"))
        w.migration.preferences.click()
        QTest.qWait(80)
        self.assertTrue(w.preferences.isWindow() and w.preferences.isVisible())
        self.assertEqual(w.preferences.tabs.count(), 4)
        for i in range(4):
            w.preferences.tabs.setCurrentIndex(i)
            QTest.qWait(20)
        w.preferences.close()
        self.assertTrue(w.isVisible())
        self.assertFalse(w.preferences.isVisible())

    def test_settings_apply_without_restarting(self):
        from gui import config
        from PySide6.QtWidgets import QComboBox
        w = self.window
        for item in (config.mode, config.generateTxt, config.saveDirectory, config.queueByDefault):
            self.addCleanup(setattr, item, "value", item.value)
        prefs = w.preferences
        self.assertTrue(prefs.queue_default.isChecked())
        prefs.queue_default.click()
        self.assertFalse(w.migration.queue_by_default)
        self.assertNotIn("队列", w.migration.start.text())
        prefs.queue_default.click()
        self.assertEqual(w.migration.start.text(), "加入并开始队列")
        mode = prefs.tabs.widget(1).findChild(QComboBox)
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
