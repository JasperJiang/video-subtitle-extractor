"""复现长视频在总任务数未知时过早到达 90% 的问题。"""

import os
from queue import Queue
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from ui.home_interface import HomeInterface, TaskStatus


class ProgressTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        with patch.dict(os.environ, PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True"):
            from backend.main import SubtitleExtractor
        cls.extractor = SubtitleExtractor

    def setUp(self):
        # 只重放进度消息，不启动模型或读取用户视频。
        self.engine = self.extractor.__new__(self.extractor)
        self.engine.frame_count = 90000
        self.engine.fps = 25
        self.engine.progress_ocr = 0
        self.engine.progress_frame_extract = 100
        self.engine.progress_post = 0
        self.engine.progress_total = 300
        self.engine.isFinished = False
        self.engine.progress_listeners = []
        self.engine.subtitle_ocr_progress_queue = Queue()
        self.engine.append_output = lambda *args: None

    def replay(self, messages):
        for value in messages:
            self.engine.subtitle_ocr_progress_queue.put(value)
        self.engine.subtitle_ocr_progress_queue.put((-1, 0))
        self.engine._read_ocr_progress()

    def test_hour_long_video(self):
        home = HomeInterface()
        self.addCleanup(home.deleteLater)
        table = home.task_list_component
        table.add_task("sample.mp4")
        task = table.get_task(0)
        home.current_processing_task_index = 0
        table.update_task_status(0, TaskStatus.PROCESSING)
        self.engine.add_progress_listener(
            lambda ocr, frames, total, done, post: home.progress_signal.emit(task, ocr, frames, post, done))
        # 每秒识别一帧，第 100 个任务只占一小时的 2.78%。
        self.replay((self.engine._timestamp_to_frameno(i * 1000), i) for i in range(1, 101))
        self.assertAlmostEqual(self.engine.progress_ocr, 100 / 36)
        self.assertEqual(table.table.item(0, 1).text(), "7%")
        self.replay([(45000, 1800), (-2, 3600), (88000, 2700)])
        self.assertEqual(task.progress, 72)
        home.progress_signal.emit(task, 100, 100, 100, False)
        self.assertEqual(task.progress, 99)
        table.update_task_status(0, TaskStatus.COMPLETED)
        home.progress_signal.emit(task, 100, 100, 100, True)
        self.assertEqual(task.progress, 100)
        # 重跑同一行时不沿用上一次的 100%。
        table.update_task_progress(0, 0)
        table.update_task_status(0, TaskStatus.PROCESSING)
        home.current_processing_task_index = 0
        home.progress_signal.emit(task, 10, 20, 0, False)
        self.assertEqual(task.progress, 10)

    def test_no_regression_when_total_arrives(self):
        self.replay([(63000, 101), (-2, 200), (64000, 102)])
        self.assertEqual(self.engine.progress_ocr, 70)

    def test_missing_duration(self):
        self.engine.frame_count = 0
        self.replay([(123, 100)])
        self.assertEqual(self.engine.progress_ocr, 0)
        self.replay([(-2, 200), (124, 101)])
        self.assertEqual(self.engine.progress_ocr, 50.5)

    def test_vsf_timestamp_conversion(self):
        for fps in (23.976, 25, 30, 60):
            self.engine.fps = fps
            self.assertEqual(self.engine._timestamp_to_frameno(10000), int(fps * 10))
