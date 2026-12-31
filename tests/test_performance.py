"""Mac 提取进程的线程限制、优先级与字幕选区。"""
import os
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np

from backend.migration.performance import PROFILES, current_profile


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class ProfileTest(unittest.TestCase):
    def test_default_limits_and_snapshot(self):
        from backend.config import config
        self.assertEqual(config.performanceMode.defaultValue, "balanced")
        for setting in (config.performanceMode, config.videoSubFinderCpuCores):
            self.addCleanup(setattr, setting, "value", setting.value)
        config.performanceMode.value = "balanced"
        config.videoSubFinderCpuCores.value = 0
        with patch("os.cpu_count", return_value=8):
            saved = current_profile()
            self.assertEqual((saved.finder, saved.ocr), (3, 2))
            config.performanceMode.value = "high"
            self.assertEqual(current_profile().finder, 6)
            self.assertIsNone(current_profile().ocr)
            config.videoSubFinderCpuCores.value = 1
            self.assertEqual(current_profile().finder, 1)
            self.assertEqual(saved, PROFILES["balanced"])

    def test_only_lower_worker_priority(self):
        with patch.dict(os.environ), patch("os.getpriority", return_value=0) as priority, \
                patch("os.setpriority") as change:
            PROFILES["balanced"].configure_worker()
            change.assert_called_once_with(os.PRIO_PROCESS, 0, 5)
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "1")
            self.assertEqual(os.environ["VECLIB_MAXIMUM_THREADS"], "2")
            self.assertEqual(os.environ["OPENCV_FFMPEG_THREADS"], "1")
            priority.return_value = 15
            PROFILES["eco"].configure_worker()
            self.assertEqual(os.environ["VECLIB_MAXIMUM_THREADS"], "1")
            change.assert_called_once()

    def test_high_preserves_runtime_defaults(self):
        with patch.dict(os.environ, OMP_NUM_THREADS="4"), patch("os.setpriority") as change:
            PROFILES["high"].configure_worker()
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "4")
            change.assert_not_called()


class RegionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True"):
            from backend.tools import ocr
        cls.ocr = ocr

    def test_paddle_cpu_threads(self):
        with patch.object(self.ocr, "PaddleOCR") as paddle, patch.object(self.ocr, "PaddleModelConfig"):
            self.ocr.OcrRecogniser(cpu_threads=2).init_model()
            self.assertEqual(paddle.call_args.kwargs["cpu_threads"], 2)
            self.ocr.OcrRecogniser().init_model()
            self.assertNotIn("cpu_threads", paddle.call_args.kwargs)

    def test_cropped_model_restores_video_coordinates(self):
        from backend.bean.subtitle_area import SubtitleArea
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        engine = self.ocr.OcrRecogniser(area=SubtitleArea(500, 680, 120, 1100))
        engine.recogniser = Mock()
        engine.recogniser.predict_iter.return_value = [{
            "dt_polys": [[(8, 8), (168, 8), (168, 48), (8, 48)]],
            "rec_texts": ["测试"], "rec_scores": [.99],
        }]
        boxes, texts = engine.predict(image)
        sent = engine.recogniser.predict_iter.call_args.args[0]
        self.assertEqual(sent.shape, (196, 996, 3))
        self.assertTrue(sent.flags.c_contiguous)
        self.assertEqual(self.ocr.get_coordinates(boxes), [(120, 280, 500, 540)])
        self.assertEqual(texts, [("测试", .99)])

    def test_edge_and_full_frame(self):
        from backend.bean.subtitle_area import SubtitleArea
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        crop, x, y = self.ocr.crop_for_ocr(image, SubtitleArea(594, 720, 0, 1280))
        self.assertEqual((x, y, crop.shape), (0, 586, (134, 1280, 3)))
        for area in (None, SubtitleArea(0, 720, 0, 1280)):
            crop, x, y = self.ocr.crop_for_ocr(image, area)
            self.assertEqual((x, y, crop.shape), (0, 0, image.shape))
