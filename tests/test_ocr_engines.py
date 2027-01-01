from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

from backend.migration import media
from backend.migration.bilingual import DEFAULT_AREA, recognition_passes
from backend.migration.ocr_preview import Preview, positions, recognize
from backend.migration.performance import PROFILES
from backend.migration.storage import Entry
from backend.tools.vision_ocr import recognition_languages


class EngineTest(unittest.TestCase):
    def test_language_order_and_unsupported_language(self):
        supported = ["en-US", "ja-JP", "zh-Hans", "zh-Hant", "de-DE"]
        self.assertEqual(recognition_languages(("japan", "ch"), supported), ["ja-JP", "zh-Hans", "en-US"])
        self.assertEqual(recognition_languages(("chinese_cht", "en"), supported), ["zh-Hant", "en-US"])
        self.assertEqual(recognition_languages(("german",), supported), ["de-DE", "en-US"])
        with self.assertRaisesRegex(ValueError, "PaddleOCR"):
            recognition_languages(("ch", "korean"), supported)

    def test_bilingual_passes(self):
        self.assertEqual(recognition_passes(("en", "ch"), "vision"), [("en", "ch")])
        self.assertEqual(recognition_passes(("en", "ch"), "paddle"), [("ch",)])
        self.assertEqual(recognition_passes(("korean", "ch"), "paddle"), [("korean",), ("ch",)])

    def test_differences_use_qt_character_positions(self):
        from ui.ocr_preview import differences
        self.assertEqual(differences("😊宫下", ["😊宮下", "😊宫下"]), [(2, 3)])
        self.assertEqual(differences("你好", ["你好", ""]), [])

    def test_sample_times(self):
        self.assertEqual(positions(0, 10), [0])
        pts = positions(35000, 90000)
        self.assertEqual(pts[0], 35000)
        self.assertEqual(len(set(pts)), 4)
        self.assertEqual(positions(50000, 100000).count(50000), 1)

    def test_preview_and_extraction_share_filters(self):
        from backend.config import config
        from backend.bean.subtitle_area import SubtitleArea
        for item in (config.mode, config.language):
            self.addCleanup(setattr, item, "value", item.value)
        spec = Preview(Path("A.mp4"), 0, 3000, DEFAULT_AREA, ("ch", "japan"), .75, .1)
        area = SubtitleArea(0, 140, 0, 700)
        boxes = [[(0,y),(300,y),(300,y+24),(0,y+24)] for y in (0,35,70,105)]
        frame = np.zeros((140,700,3), dtype=np.uint8)
        with patch("backend.tools.ocr_common.make_recogniser") as factory, \
                patch("backend.tools.hardware_accelerator.HardwareAccelerator.instance"):
            factory.return_value.predict.return_value = (
                boxes, [("你好", .3), ("我们来了", .5), ("こんばんは", 1.), ("また明日", 1.)])
            vision, paddle = (recognize(key, spec, [frame], area, PROFILES["eco"], lambda msg: None)
                              for key in ("vision", "fast"))
            self.assertEqual(vision, ["上方 · 你好\n我们来了\n下方 · こんばんは\nまた明日"])
            self.assertEqual(paddle, ["下方 · こんばんは\nまた明日"])
            factory.return_value.predict.return_value = ([], [])
            self.assertEqual(recognize("vision", spec, [frame], area, PROFILES["eco"], lambda _: None), [""])


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class EngineUiTest(unittest.TestCase):
    import test_migration as fixtures
    setUpClass = classmethod(fixtures.MigrationUiTest.setUpClass.__func__)
    setUp = fixtures.MigrationUiTest.setUp
    wait = fixtures.MigrationUiTest.wait
    reopen = fixtures.MigrationUiTest.reopen

    def test_queue_engine_legacy_edit_and_defaults(self):
        from backend.config import config
        self.addCleanup(setattr, config.ocrEngine, "value", config.ocrEngine.value)
        w = self.w
        config.ocrEngine.value = "paddle"
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        w.ocr_engine.setCurrentIndex(w.ocr_engine.findData("vision"))
        self.assertTrue(w.ocr_mode.isHidden())
        w.subtitle_source.ocr.click()
        w.enqueue.click()
        plan = w.queue.current.plan
        self.assertEqual(plan.ocr_engine, "vision")
        self.assertIn("Apple Vision", w.queue.detail.text())
        import json
        legacy = json.loads(json.dumps(Entry("old", plan, "等待中", "", None).encode(), default=str))
        del legacy["plan"]["ocr_engine"]
        config.ocrEngine.value = "vision"
        self.assertEqual(Entry.decode(legacy).plan.ocr_engine, "paddle")
        config.ocrEngine.value = "paddle"
        w = self.reopen()
        self.assertEqual(w.queue.current.plan, plan)
        w.queue.edit.click()
        self.wait(lambda: w.a.duration and not w.restoring)
        self.assertEqual(w.ocr_engine.currentData(), "vision")
        w.enqueue.click()
        w.queue.back.click()
        self.assertEqual(w.ocr_engine.currentData(), "paddle")

        def extract(source, output, *args, **kwargs):
            self.assertEqual(kwargs["ocr_engine"], "vision")
            output.write_bytes(self.srt.read_bytes())
            return output

        with patch.object(media, "extract", side_effect=extract) as read:
            plan.execute(lambda *a: None, lambda: None)
            read.assert_called_once()

    def test_preview_result_navigation_and_close(self):
        from ui.ocr_preview import OcrPreview
        from PySide6.QtGui import QPixmap
        spec = Preview(self.a, 100, 4000, DEFAULT_AREA, ("ch",), .75, .1)
        with patch.object(OcrPreview, "_start"):
            dlg = OcrPreview(spec, "fast")
        self.addCleanup(dlg.deleteLater)
        dlg.methods = ("vision", "fast")
        dlg.samples = [(100, QPixmap(100, 50)), (1300, QPixmap(100, 50))]
        dlg.results = {"vision": ["宫", ""], "fast": ["宮", "出去"]}
        dlg._render()
        self.assertEqual(len(dlg.texts["vision"].extraSelections()), 1)
        dlg.next.click()
        self.assertEqual(dlg.texts["vision"].toPlainText(), "未检出字幕")
        self.assertEqual(dlg.texts["fast"].toPlainText(), "出去")
        dlg.previous.click()
        self.assertEqual(dlg.texts["vision"].toPlainText(), "宫")
        dlg.reject()
        self.assertIsNone(dlg.selection)

    def test_compare_apply_cancel_and_manual_capture(self):
        from ui import migration_interface as ui
        from backend.config import config
        w = self.w
        default = config.ocrEngine.value
        self.assertFalse(w.compare_ocr.isEnabled())
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration and w.compare_ocr.isEnabled())
        w.bilingual.setChecked(True)
        with patch.object(ui, "OcrPreview") as dialog:
            dlg = dialog.return_value
            dlg.exec.return_value = False
            w.compare_ocr.click()
            self.assertEqual(w.ocr_engine.currentData(), default)
            self.assertTrue(w.subtitle_source.ocr.isChecked())
            spec = dialog.call_args.args[0]
            self.assertEqual(spec.area, DEFAULT_AREA)
            self.assertEqual(spec.languages, (w.language.currentData(), w.lower_language.currentData()))
            dlg.exec.return_value = True
            dlg.selection = "vision"
            w.compare_ocr.click()
            self.assertEqual(w.ocr_engine.currentData(), "vision")
            self.assertTrue(w.subtitle_source.ocr.isChecked())
            self.assertEqual(default, config.ocrEngine.value)
            self.assertFalse(w.queue.items)
            dlg.selection = "accurate"
            w.compare_ocr.click()
            self.assertEqual((w.ocr_engine.currentData(), w.ocr_mode.currentData()), ("paddle", "accurate"))
        w.mode.setCurrentText("分步执行")
        w.ocr_engine.setCurrentIndex(w.ocr_engine.findData("vision"))
        with patch.object(w, "_launch") as launch:
            w._run_stage(0)
            self.assertEqual(launch.call_args.args[1].keywords["ocr_engine"], "vision")
