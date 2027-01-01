"""硬解与字幕定位之间的帧复用，测试只读取临时生成的视频。"""
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import imageio_ffmpeg
import numpy as np

from backend.migration import media
from backend.tools import mac_video as video


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class MacVideoTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.header = b"YUV4MPEG2 W64 H32 F24:1 Ip A0:0 C420jpeg\n"
        self.yuv = bytes([128]) * (64 * 32 * 3 // 2)

    def test_cache_exact_frame_and_bounded_eviction(self):
        cache = video.FrameCache(self.folder, self.header, 64, 32, 24, "unused", len(self.yuv) * 2)
        for i in range(9, 12):
            cache.store(i, self.yuv)
        self.assertIsNone(cache.take(375))  # 第 9 帧已过期，不借用下一帧
        self.assertIsNone(cache.take(430))  # 时间不在帧边界附近
        with patch.object(cache, "_verify") as verify:
            frame = cache.take(416)  # 24 fps，目标是索引 10
            verify.assert_called_once()
        self.assertEqual(list(cache.frames), [11])
        self.assertEqual(video.read_frame(*frame).shape, (32, 64, 3))
        self.assertFalse(frame[0].exists())
        self.assertIsNone(cache.take(416))

    def test_slots_never_overwrite_pending_ocr(self):
        cache = video.FrameCache(self.folder, self.header, 64, 32, 24, "unused")
        for path in cache.slots:
            path.write_bytes(b"occupied")
        cache.store(0, self.yuv)
        self.assertIsNone(cache.take(0))
        self.assertTrue(all(p.read_bytes() == b"occupied" for p in cache.slots))

    def test_mismatch_does_not_use_approximate_frame(self):
        cache = video.FrameCache(self.folder, self.header, 64, 32, 24, "unused")
        cache.store(10, self.yuv)
        with patch.object(cv2, "VideoCapture") as cap:
            cap.return_value.read.side_effect = [(True, np.zeros((32, 64, 3), np.uint8)),
                                                 (True, np.ones((32, 64, 3), np.uint8))]
            with self.assertRaises(video.RetryWithOriginalDecoder):
                cache.take(416)

    def test_reject_incompatible_headers(self):
        for old, new in [(b"Ip", b"It"), (b"C420jpeg", b"C420p10"), (b"F24", b"F25"), (b"H32", b"H64")]:
            with self.subTest(new=new), self.assertRaises(video.RetryWithOriginalDecoder):
                video.FrameCache(self.folder, self.header.replace(old, new), 64, 32, 24, "unused")

    def test_fallback_keeps_engine_and_checks_cancel(self):
        args = (self.folder / "a.mp4", self.folder / "sub.srt", "ch", (.6, 1., 0., 1.), False)
        with patch.object(media, "_run_ocr", side_effect=["校验失败", None]) as run:
            media.extract(*args, Mock(), Mock(), collect_boxes=True, ocr_engine="vision", languages=("ch", "japan"))
            self.assertEqual([c.kwargs["shared_decode"] for c in run.call_args_list], [True, False])
            self.assertIs(run.call_args_list[0].args[0], run.call_args_list[1].args[0])
            self.assertEqual(run.call_args.args[0][-2:], ("vision", ("ch", "japan")))
        with patch.object(media, "_run_ocr", return_value="失败") as run:
            with self.assertRaises(InterruptedError):
                media.extract(*args, Mock(), Mock(side_effect=InterruptedError))
            run.assert_called_once()

    def test_producer_only_seeks_when_cache_misses(self):
        from backend.tools.subtitle_ocr import ocr_task_producer
        frames, tasks, progress = Queue(), Queue(), Queue()
        tasks.put((24, 0, None, None, 0, None, ("cached", (32, 64))))
        tasks.put((24, 9, None, None, 416, None, None))
        tasks.put((24, -1, None, None, None, None))
        with patch.object(video, "read_frame", return_value="hit"), patch.object(cv2, "VideoCapture") as cap:
            cap.return_value.read.return_value = True, "miss"
            ocr_task_producer(frames, tasks, progress, "source", True)
            cap.return_value.set.assert_called_once_with(cv2.CAP_PROP_POS_MSEC, 416)
        self.assertEqual(frames.get_nowait()[:2], (0, "hit"))
        self.assertEqual(frames.get_nowait()[:2], (9, "miss"))
        self.assertEqual(frames.get_nowait()[:2], (-1, 2))

    def test_bundled_finder_gets_identical_timecodes_and_pixels(self):
        # 无需访问系统硬件服务也能回归验证已打包的定位器和管道，包括首帧探测。
        root = Path(__file__).resolve().parents[1]
        tool = self.folder / "tool"
        shutil.copytree(root / "backend/subfinder/macos", tool)
        source = str(self.folder / "demo.mp4")
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        with subprocess.Popen([ffmpeg, "-v", "error", "-f", "rawvideo", "-s", "832x480", "-r", "24",
                               "-pix_fmt", "bgr24", "-i", "-", "-c:v", "libx264", "-threads", "1",
                               "-pix_fmt", "yuv420p", source], stdin=subprocess.PIPE) as encoder:
            for n in range(94):
                frame = np.full((480, 832, 3), 20 + n % 40, np.uint8)
                if 10 <= n < 33 or 42 <= n < 77:
                    cv2.putText(frame, "Subtitle timing" if n < 33 else "Another example",
                                (158, 430), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
                encoder.stdin.write(frame.tobytes())
        self.assertEqual(encoder.returncode, 0)
        out = self.folder / "result"
        out.mkdir()
        srt = out / "raw.srt"
        cmd = [str(tool/"VideoSubFinderCli"), "-c", "-r", "-i", source, "-o", str(out), "-ces", str(srt),
               "-te", "0.22", "-be", "0.03", "-le", "0.07", "-re", "0.91", "-nthr", "1",
               "--open_video_opencv", "-dsi"]
        subprocess.run(cmd, capture_output=True, check=True, timeout=30)
        expected = srt.read_bytes()
        srt.unlink()
        cap = cv2.VideoCapture(source)
        self.addCleanup(cap.release)
        self.assertTrue(video.supported(cap))
        engine = SimpleNamespace(video_path=source, frame_width=832, frame_height=480, fps=24, frame_count=94,
                                 reference_frame=cap.read()[1], vsf_subtitle=srt, frame_output_dir=out,
                                 append_output=Mock())
        matches = []

        def compare(pipe, cache):
            for line in pipe:
                if line.startswith(b"Frame: "):
                    parts = line[7:].split(b"__")[0].split(b"_")
                    ms = sum(int(t)*factor for t, factor in zip(parts, (3600000, 60000, 1000, 1)))
                    cached = cache.take(ms)
                    cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                    matches.append(cached and np.array_equal(video.read_frame(*cached), cap.read()[1]))

        software = [ffmpeg, "-v", "error", "-threads", "1", "-i", source, "-f", "yuv4mpegpipe", "-"]
        with patch.object(video, "decode_command", return_value=software):
            video.stream_to_finder(engine, cmd, compare)
        self.assertGreaterEqual(len(matches), 2)
        self.assertTrue(all(matches))
        self.assertEqual(srt.read_bytes(), expected)
