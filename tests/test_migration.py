"""使用应用自身的 FFmpeg 生成短样片，验证真实画面匹配、校时和封装。"""
import errno
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import imageio_ffmpeg

from backend.migration import media
from backend.migration.style import SubtitleStyle
from backend.migration.matching import scan
from backend.migration.timeline import Point, Status, align, mapped_time, read_srt, validate


def noop(*args):
    pass


def ffmpeg(*args):
    return subprocess.check_output([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", *args])


class TimelineTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.src = self.folder / "原稿.srt"
        self.dst = self.folder / "校时.srt"
        self.src.write_text("1\n00:00:00,500 --> 00:00:01,000\n你好\n第二行\n\n"
                            "2\n00:00:02,000 --> 00:00:03,000\n稍后\n", encoding="utf-8-sig")

    def test_drift_and_edges(self):
        points = [Point(1000, 2000, Status.MATCH), Point(3000, 4200, Status.MATCH)]
        self.assertEqual(mapped_time(points, 3500), 4700)
        self.assertEqual(align(self.src, self.dst, points, 6000), 0)
        result = read_srt(self.dst)
        self.assertEqual(result[0].text, "你好\n第二行")
        self.assertEqual([(s.start.ordinal, s.end.ordinal) for s in result], [(1500, 2000), (3100, 4200)])
        self.assertEqual(read_srt(self.src)[0].start.ordinal, 500)

    def test_review_required_after_edit(self):
        points = [Point(0, 0, Status.MATCH), Point(2000, 2200)]
        for verdict in ["不匹配", "吻合", "可接受"]:
            points[1].judge(verdict)
            if verdict == "不匹配":
                with self.assertRaises(ValueError):
                    validate(points, 5000)
            else:
                validate(points, 5000)
        points[1].adjust(2100)
        self.assertEqual(points[0].status, Status.MATCH)
        self.assertEqual(points[1].status, Status.REVIEW)
        with self.assertRaises(ValueError):
            validate(points, 5000)

    def test_cut_requires_explicit_boundaries(self):
        points = [Point(1600, 1600, Status.MATCH, skip_until_next=True), Point(3200, 1700, Status.MATCH)]
        self.assertEqual(align(self.src, self.dst, points, 4000), 1)
        self.assertEqual(len(read_srt(self.dst)), 1)
        points[1].source = 2500
        with self.assertRaisesRegex(ValueError, "跨越"):
            align(self.src, self.dst, points, 4000)

    def test_invalid_order_bounds_and_empty_file(self):
        with self.assertRaisesRegex(ValueError, "倒序"):
            validate([Point(50, 100), Point(90, 90)], 500)
        with self.assertRaisesRegex(ValueError, "越界"):
            align(self.src, self.dst, [Point(0, 400, Status.MATCH)], 3100)
        self.src.write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_srt(self.src)

    def test_cross_volume_and_no_overwrite(self):
        self.dst.write_text("旧文件", encoding="utf-8")
        with patch("os.link", side_effect=OSError(errno.EXDEV, "cross-device")):
            result = media.publish(self.src, self.dst)
        self.assertEqual(self.dst.read_text(encoding="utf-8"), "旧文件")
        self.assertEqual(result.read_bytes(), self.src.read_bytes())


class MediaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        cls.source, cls.target = cls.folder/"A.mp4", cls.folder/"片源 B.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=240x136:rate=12", "-f", "lavfi",
               "-i", "anullsrc=r=44100:cl=mono", "-t", "6", "-c:v", "libx264", "-c:a", "aac", cls.source)
        ffmpeg("-i", cls.source, "-vf", "tpad=start_duration=2", "-c:v", "libx264", "-c:a", "copy", cls.target)
        cls.srt = cls.folder/"字幕.srt"
        cls.srt.write_text("1\n00:00:00,500 --> 00:00:01,000\n可开关字幕\n", encoding="utf-8")

    def mux(self, video, ext):
        return media.mux(video, self.srt, self.folder/("新视频."+ext), 8000, "ch", True, True, noop, noop)

    def test_real_two_second_offset_without_audio_match(self):
        points = scan(self.source, self.target, 6000, 8000, noop, noop)
        self.assertGreaterEqual(len(points), 2)
        for point in points:
            self.assertAlmostEqual(point.offset, 2000, delta=90)

    def test_mux_preserves_original_streams(self):
        def hashes(path):
            return ffmpeg("-i", path, "-map", "0:v", "-map", "0:a", "-c", "copy",
                          "-f", "streamhash", "-hash", "sha256", "-")
        for ext in ("mp4", "mkv"):
            output = self.mux(self.target, ext)
            self.assertEqual(hashes(self.target), hashes(output))
            self.assertEqual(read_srt(output.with_suffix(".srt"))[0].text, "可开关字幕")
            again = self.mux(output, ext)
            self.assertNotEqual(output, again)
            self.assertEqual(sum(k == "Subtitle" for k, _ in media._tracks(again, noop)), 2)
            result = self.folder/("提取-"+ext+".srt")
            media.extract(again, result, "ch", None, True, noop, noop)
            self.assertEqual(read_srt(result)[0].text, "可开关字幕")

    def test_cancel_does_not_publish(self):
        def cancel():
            raise InterruptedError()
        path = self.folder/"cancel.mp4"
        with self.assertRaises(InterruptedError):
            media.mux(self.target, self.srt, path, 8000, "ch", False, False, noop, cancel)
        self.assertFalse(path.exists())

    def test_styled_tracks_and_separate_subtitles(self):
        for ext in ("mp4", "mkv"):
            for opacity in (0, 65):
                style = SubtitleStyle("Helvetica", 64, True, "#ffcc11", "#1a2b3c", opacity)
                result = media.mux(self.target, self.srt, self.folder/("样式."+ext),
                                   8000, "ch", True, True, noop, noop, style=style, keep_ass=True)
                raw = ffmpeg("-i", result, "-map", "0:s:0", "-f", "ass", "-").decode()
                header = next(line for line in raw.splitlines() if line.startswith("Style: Default,"))
                fields = header.split(",")
                self.assertEqual(fields[1], "Helvetica")
                self.assertEqual(fields[3].lower().lstrip("&h0"), "11ccff")
                self.assertEqual(fields[6].upper(), "&H593C2B1A" if opacity else "&HFF3C2B1A")
                if ext == "mkv":
                    self.assertEqual(fields[15], "3" if opacity else "1")
                self.assertIn("可开关字幕", raw)
                self.assertIn("Default,Helvetica,64", result.with_suffix(".ass").read_text(encoding="utf-8"))
                self.assertEqual(read_srt(result.with_suffix(".srt"))[0].text, "可开关字幕")


class MigrationUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from backend.config import config
        from ui.migration_interface import MigrationInterface
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.enterContext(patch.object(config, "file", self.folder/"config.json"))
        self.a, self.b = self.folder/"A.mp4", self.folder/"B.mp4"
        self.srt = self.folder/"测试.srt"
        self.srt.write_text("1\n00:00:00,300 --> 00:00:01,500\n测试字幕\n", encoding="utf-8")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=240x136:rate=12", "-t", "4", "-c:v", "libx264", self.b)
        media.mux(self.b, self.srt, self.a, 4000, "ch", True, False, noop, noop)
        self.w = MigrationInterface()
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.shutdown)

    def wait(self, test):
        import time
        deadline = time.monotonic()+18
        while not test():
            self.app.processEvents()
            time.sleep(.01)
            self.assertLess(time.monotonic(), deadline, self.w.note.text())

    def test_space_plays_preview_without_stealing_text(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        w = self.w
        w.show()
        self.addCleanup(w.hide)
        w.activateWindow()
        self.assertFalse(w.space_key.isEnabled())
        w.a.selected.emit(self.a)
        self.wait(lambda: w.isActiveWindow() and w.a.duration)
        for control in (w.a.slider, w.a.picture.box):
            control.setFocus()
            QTest.keyClick(control, Qt.Key_Space)
            self.assertTrue(w.playing)
            QTest.keyClick(control, Qt.Key_Space)
            self.assertFalse(w.playing)
        w.basename.setFocus()
        QTest.keyClicks(w.basename, "A B")
        self.assertEqual(w.basename.text(), "A B")
        self.assertFalse(w.playing)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.b.picture.setFocus()
        QTest.keyClick(w.b.picture, Qt.Key_Space)
        self.wait(lambda: w.a.player.position() > 0 and w.b.player.position() > 0)
        QTest.keyClick(w.b.picture, Qt.Key_Space)
        self.assertFalse(w.playing)
        self.assertFalse(w.rail.points)
        w.show_queue.click()
        self.assertFalse(w.space_key.isEnabled())

    def test_draw_move_resize_and_queue_extraction_area(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        w = self.w
        w.mode.setCurrentText("只提取字幕")
        w.resize(1060, 740)
        w.show()
        self.addCleanup(w.hide)
        w.a.selected.emit(self.a)
        pic = w.a.picture
        box = pic.box
        self.wait(lambda: w.a.duration and not pic.frame.isNull() and box.isVisible())
        self.assertEqual(box.geometry(), pic.image_rect())
        self.assertLess(box.width(), pic.width())
        self.assertEqual(box.region, (.7, 1, 0, 1))
        self.assertEqual(w.area.findText("沿用提取页选区"), -1)

        def drag(start, end):
            QTest.mousePress(box, Qt.LeftButton, pos=start)
            QTest.mouseMove(box, end)
            QTest.mouseRelease(box, Qt.LeftButton, pos=end)

        QTest.mouseClick(box, Qt.LeftButton, pos=QPoint(40, 40))
        self.assertTrue(w.playing)
        x, y = box.width(), box.height()
        drag(QPoint(30, 20), QPoint(x-30, y//2))
        self.assertFalse(w.playing)
        self.assertEqual(w.area.currentText(), "自定义选区")
        self.assertTrue(w.subtitle_source.ocr.isChecked())
        self.assertEqual(w._region(), (20/y, (y//2)/y, 30/x, (x-30)/x))
        anchor = box.selection().center().toPoint()
        drag(anchor, anchor + QPoint(15, 20))
        self.assertAlmostEqual(w._region()[0], 40/y)
        self.assertAlmostEqual(w._region()[2], 45/x)
        drag(box.selection().topLeft().toPoint(), QPoint(60, 65))
        self.assertAlmostEqual(w._region()[0], 65/y)
        self.assertAlmostEqual(w._region()[2], 60/x)
        drag(box.selection().bottomRight().toPoint(), QPoint(x+15, y+12))
        self.assertEqual(w._region()[1::2], (1, 1))
        saved = w._region()
        w.resize(920, 580)
        QTest.qWait(80)
        self.assertEqual(box.geometry(), pic.image_rect())
        self.assertEqual(box.region, saved)
        w.enqueue.click()
        first = w.queue.current
        self.assertEqual(first.plan.area, saved)
        w.queue.back.click()
        self.assertEqual(w._region(), (.7, 1, 0, 1))
        self.assertTrue(w.subtitle_source.ocr.isChecked())
        w.mode.setCurrentText("只提取字幕")
        w.subtitle_source.ocr.click()
        w.area.setCurrentIndex(1)
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        self.assertEqual(box.region, (0, .3, 0, 1))
        w.enqueue.click()
        w.queue.table.setCurrentItem(first)
        w.queue.edit.click()
        self.wait(lambda: w.a.duration)
        self.assertEqual(box.region, saved)
        w.enqueue.click()
        used = []

        def extract(source, raw, language, area, prefer, report, check, **kwargs):
            used.append((area, prefer))
            raw.write_bytes(self.srt.read_bytes())
            return raw

        with patch.object(media, "extract", side_effect=extract):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        self.assertEqual(used, [(saved, False), ((0, .3, 0, 1), False)])

    def test_region_only_on_source_when_extracting(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        box = w.a.picture.box
        self.assertFalse(box.isHidden())
        self.assertIsNone(w.b.picture.box)
        w._set_srt(self.srt)
        self.assertTrue(box.isHidden())
        w._set_srt(None)
        self.assertFalse(box.isHidden())
        w.mode.setCurrentText("只同步时间轴")
        self.assertTrue(box.isHidden())
        w.mode.setCurrentText("分步执行")
        self.assertFalse(box.isHidden())


    def test_batch_select_apply_area_and_requeue(self):
        from PySide6.QtWidgets import QFileDialog
        w, q = self.w, self.w.queue
        self.assertFalse(w.keep.isChecked())
        w.mode.setCurrentText("只提取字幕")
        w.ocr_mode.setCurrentIndex(2)
        w.txt.setChecked(True)
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(self.a), str(self.b)], "")):
            w.a.pick()
        first, second = q.items
        self.assertEqual(first.plan.source, self.a)
        self.assertEqual(second.plan.mode, "accurate")
        q.edit.click()
        self.wait(lambda: w.a.duration and not w.restoring)
        w._draw_region((.6, .91, .04, .99))
        w.enqueue.click()
        q.apply_area.click()
        self.assertEqual(second.plan.area, first.plan.area)
        self.assertFalse(second.plan.prefer)
        self.assertTrue(second.plan.keep_txt)
        q.table.setCurrentItem(second)
        q.remove.click()
        q.edit.click()
        self.wait(lambda: w.a.duration and not w.restoring)
        self.choose_embedded()
        w.enqueue.click()
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(first.state, "已完成", first.detail)
        self.assertEqual(first.result.with_suffix(".txt").read_text().strip(), "测试字幕")
        old = first.result
        q.retry.click()
        self.assertEqual(first.state, "等待中")
        self.assertIsNone(first.result)
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertNotEqual(first.result, old)
        self.assertTrue(old.exists() and first.result.exists())

    def test_zoom_clear_and_step_do_not_change_new_task(self):
        from PySide6.QtCore import Qt, QPoint
        from PySide6.QtTest import QTest
        from ui.migration_preview import RegionEditor
        from ui.migration_interface import MigrationInterface
        w = self.w
        w.mode.setCurrentText("只提取字幕")
        w.show()
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration and not w.a.picture.frame.isNull())
        w._precise_jump(1, None)
        self.assertAlmostEqual(w.a.player.position(), 83, delta=3)
        w.erase.click()
        self.assertFalse(w.start.isEnabled())
        z = RegionEditor(w.a.picture, w.a)
        z.show()
        QTest.qWait(90)
        box = z.picture.box
        z.seek.setValue(1000)
        self.assertEqual(w.a.player.position(), 1000)
        z.play.click()
        self.wait(w.a.player.isPlaying)
        z.play.click()
        self.assertFalse(w.a.player.isPlaying())
        z.zoom.setCurrentIndex(4)
        QTest.qWait(60)
        self.assertGreater(z.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(box.geometry(), z.picture.image_rect())
        x, y = box.width(), box.height()
        QTest.mousePress(box, Qt.LeftButton, Qt.ShiftModifier, QPoint(x//4, y//2))
        QTest.mouseRelease(box, Qt.LeftButton, Qt.ShiftModifier, QPoint(3*x//4, 3*y//4))
        self.assertTrue(z.apply_button.isEnabled())
        w._draw_region(box.region)
        z.apply_button.click()
        self.assertTrue(w.start.isEnabled())
        other = MigrationInterface()
        self.addCleanup(other.deleteLater)
        self.addCleanup(other.shutdown)
        self.assertEqual(other._region(), (.7, 1, 0, 1))
        for actual, expected in zip(w._region(), (.5, .75, .25, .75)):
            self.assertAlmostEqual(actual, expected, delta=.002)

    def test_no_default_srt_and_separate_txt(self):
        w = self.w
        w.mode.setCurrentText("只封装视频")
        w._set_srt(self.srt)
        w.txt.setChecked(True)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.queue.current.result, w.note.text())
        self.assertFalse(w.queue.current.result.with_suffix(".srt").exists())
        self.assertEqual(w.queue.current.result.with_suffix(".txt").read_text(), "测试字幕\n")
        self.assertIn("完成", w.log.toPlainText())

    def test_wav_chapters_multiple_tracks(self):
        w = self.w
        src, dst = self.folder/"多音轨.mkv", self.folder/"延迟.wav"
        meta = self.folder/"chapters.txt"
        meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=12000\ntitle=One\n"
                        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=12000\nEND=24000\ntitle=Two\n")
        ffmpeg("-f", "lavfi", "-i", "color=s=240x136:r=5:d=24", "-f", "lavfi",
               "-i", "anullsrc=r=12000:cl=mono:d=24", "-f", "lavfi",
               "-i", "anoisesrc=d=24:r=12000:seed=1234", "-i", meta,
               "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map_chapters", "3",
               "-c:v", "libx264", "-c:a", "pcm_s16le", "-disposition:a:0", "0",
               "-disposition:a:1", "default", src)
        ffmpeg("-i", src, "-map", "0:a:1", "-af", "adelay=750:all=1,volume=0.5", dst)
        self.srt.write_text("".join(
            f"{i}\n00:00:{i*2:02d},000 --> 00:00:{i*2+1:02d},100\n测试 {i}\n\n" for i in range(1, 10)))
        w.mode.setCurrentText("只同步时间轴")
        w.method.setCurrentIndex(1)
        w._set_srt(self.srt)
        w.a.selected.emit(src)
        w.b.selected.emit(dst)
        self.wait(lambda: w.a.duration and w.b.duration)
        self.assertEqual(w.a.track.count(), 3)
        w.a.track.setCurrentIndex(2)
        self.assertEqual(w._plan().audio_tracks, (1, -1))
        w.a.track.setCurrentIndex(0)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.queue.current.result, w.note.text())
        self.assertIn("第 2 条音轨", w.log.toPlainText())
        self.assertIn("2 个章节", w.log.toPlainText())
        self.assertAlmostEqual(read_srt(w.queue.current.result)[0].start.ordinal, 2750, delta=20)

    def test_last_import_directory(self):
        from PySide6.QtWidgets import QFileDialog
        from ui.import_directory import import_directory

        w = self.w
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        self.assertEqual(import_directory(), str(self.folder))
        folder = self.folder/"字幕 目录"
        folder.mkdir()
        sub = self.srt.rename(folder/self.srt.name)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(sub), "")) as pick:
            w.srt_btn.click()
            self.assertEqual(pick.call_args.args[2], str(self.folder))
        w._set_srt(None)
        w._set_srt(self.folder/"missing.srt")
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")) as pick:
            w.b.pick()
            self.assertEqual(pick.call_args.args[2], str(folder))
        self.assertEqual(import_directory(), str(folder))
        self.assertTrue((self.folder/"imports.ini").is_file())
        folder.rename(self.folder/"moved")
        self.assertEqual(import_directory(), str(Path.home()))

    def make_ass(self):
        from backend.migration.style import write_ass
        ass = self.folder/"原样式.ass"
        write_ass(ass, read_srt(self.srt), SubtitleStyle("Helvetica", 72), 1920, 1080)
        ass.write_text(ass.read_text().replace("测试字幕", r"{\an8\i1}你好,世界\N第二行"), encoding="utf-8")
        return ass

    def test_ass_encoding_detection(self):
        from backend.migration.ass import AssDocument
        ass = self.make_ass()
        text = ass.read_text().replace("你好,世界", "字幕测试中文对白识别位置和同步效果"*12)
        ass.write_bytes(text.encode("gb18030"))
        self.assertIn("字幕测试", AssDocument(ass).cues[0].text)

    def test_group_ass_preserves_script_and_uses_shifted_track(self):
        from backend.migration.timeline import read_subtitle
        w, q = self.w, self.w.queue
        w.mode.setCurrentText("同步后封装")
        ass = self.make_ass()
        original = ass.read_bytes()
        w.a.selected.emit(ass)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        self.assertEqual(w.cues[0].text, "你好,世界\n第二行")
        w.offset.setValue(.5)
        w.format.setCurrentIndex(2)
        w.styles.keep_ass.setChecked(True)
        w.enqueue.click()
        item = q.current
        self.assertEqual(item.plan.operation.value, "同步后封装")
        q.edit.click()
        self.wait(lambda: w.b.duration)
        self.assertEqual(w.mode.currentText(), "同步后封装")
        self.assertEqual(w.offset.value(), .5)
        w.enqueue.click()
        q.start.click()
        self.wait(lambda: w.job is None)
        self.assertEqual(item.state, "已完成", item.detail)
        self.assertEqual(ass.read_bytes(), original)
        self.assertEqual(read_subtitle(item.result.with_suffix(".ass"))[0].start.ordinal, 800)
        embedded = ffmpeg("-i", item.result, "-map", "0:s:0", "-c:s", "copy", "-f", "ass", "-").decode()
        self.assertIn("Helvetica,72", embedded)
        self.assertIn("0:00:00.80", embedded)
        self.assertIn(r"{\an8\i1}你好,世界\N第二行", embedded)

    def test_independent_operations_in_one_queue(self):
        from backend.migration.timeline import read_subtitle
        w, q = self.w, self.w.queue
        w.keep.setChecked(True)
        w.mode.setCurrentText("只提取字幕")
        w.extract_format.setCurrentText("ASS")
        w.a.selected.emit(self.a)
        self.choose_embedded()
        self.wait(lambda: w.a.duration)
        w.enqueue.click()
        first = q.current
        self.assertEqual(first.plan.output.name, "A.ass")
        q.edit.click()
        self.wait(lambda: w.a.duration and not w.restoring)
        self.assertTrue(w.enqueue.isEnabled())
        w.enqueue.click()
        q.back.click()
        w.mode.setCurrentText("只同步时间轴")
        second = self.queue_srt("只校时", .25, self.make_ass())
        q.back.click()
        w.mode.setCurrentText("只封装视频")
        w.keep.setChecked(True)
        third = self.queue_srt("直接封装", .5, self.make_ass())
        q.start.click()
        self.wait(lambda: not w.job)
        for item in (first, second, third):
            self.assertEqual(item.state, "已完成", item.detail)
        self.assertEqual(read_subtitle(first.result)[0].text, "测试字幕")
        self.assertEqual(second.result.suffix, ".ass")
        self.assertEqual(read_subtitle(second.result)[0].start.ordinal, 550)
        self.assertFalse(second.result.with_suffix(".mp4").exists())
        self.assertEqual(read_srt(third.result.with_suffix(".srt"))[0].start.ordinal, 300)

    def test_group_does_not_mux_on_failure(self):
        w = self.w
        w.keep.setChecked(True)
        w.mode.setCurrentText("同步后封装")
        w._set_srt(self.srt)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.offset.setValue(3)
        with patch.object(media, "mux") as mux:
            w.start.click()
            self.wait(lambda: not w.job)
            item = w.queue.current
            self.assertEqual(item.state, "失败")
            self.assertIn("越界", item.detail)
            mux.assert_not_called()
        w.queue.edit.click()
        self.wait(lambda: w.b.duration and not w.restoring)
        w.offset.setValue(.5)
        w.enqueue.click()
        self.assertEqual(w.queue.items, [item])
        self.assertIsNone(w.job)
        w.queue.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(read_srt(item.result.with_suffix(".srt"))[0].start.ordinal, 800)

    def test_sushi_then_mux(self):
        w = self.w
        w.keep.setChecked(True)
        src, dst = self.folder/"音源.mp4", self.folder/"延迟.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=s=240x136:r=5:d=24", "-f", "lavfi",
               "-i", "anoisesrc=d=24:r=48000:seed=1234", "-c:v", "libx264", "-c:a", "aac", src)
        ffmpeg("-i", src, "-c:v", "copy", "-af", "adelay=750:all=1,volume=0.5", "-c:a", "aac", dst)
        self.srt.write_text("".join(
            f"{i}\n00:00:{i*2:02d},000 --> 00:00:{i*2+1:02d},100\n测试 {i}\n\n" for i in range(1, 10)))
        w.mode.setCurrentText("同步后封装")
        w.method.setCurrentIndex(1)
        w._set_srt(self.srt)
        w.a.selected.emit(src)
        w.b.selected.emit(dst)
        self.wait(lambda: w.a.duration and w.b.duration)
        self.assertTrue(w.panel.isHidden())
        self.assertTrue(w.start.isEnabled(), w.note.text())
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.queue.current.result, w.note.text())
        self.assertAlmostEqual(read_srt(w.queue.current.result.with_suffix(".srt"))[0].start.ordinal, 2750, delta=20)

    def test_bilingual_ass_and_reusing_embedded_track(self):
        from backend.config import config
        self.addCleanup(setattr, config.queueByDefault, "value", config.queueByDefault.value)
        config.queueByDefault.value = False
        from backend.migration.timeline import read_subtitle
        w = self.w
        ass = self.make_ass()
        with ass.open("a", encoding="utf-8") as f:
            f.write("Dialogue: 1,0:00:00.60,0:00:01.80,Default,,0,0,0,,Hello\n")
        w.mode.setCurrentText("只封装视频")
        w._set_srt(ass)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.b.seek(800)
        self.wait(lambda: "Hello" in w.b.picture.subtitle)
        self.assertIn("你好", w.b.picture.subtitle)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.result, w.note.text())
        actual = ffmpeg("-i", w.result, "-map", "0:s:0", "-f", "srt", "-").decode()
        self.assertIn("你好,世界\n第二行\nHello", actual)
        w.format.setCurrentIndex(2)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.result, w.note.text())
        raw = media.extract(w.result, self.folder/"embedded.srt", "ch", None, True, noop, noop,
                            preserve_ass=True)
        self.assertEqual(raw.suffix, ".ass")
        self.assertIn(r"{\an8\i1}", raw.read_text())
        self.assertEqual(len(read_subtitle(raw)), 2)

    def test_manual_ass_retime_then_mux(self):
        w = self.w
        w.keep.setChecked(True)
        w.mode.setCurrentText("分步执行")
        w._set_srt(self.make_ass())
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.offset.setValue(.11)
        w.steps[1].click()
        self.wait(lambda: not w.job)
        self.assertEqual(w.synced.suffix, ".ass")
        self.assertIn("0:00:00.41", w.synced.read_text())
        w.format.setCurrentIndex(2)
        w.steps[2].click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.result, w.note.text())
        self.assertEqual(read_srt(w.result.with_suffix(".srt"))[0].start.ordinal, 410)

    def queue_srt(self, name, offset=0, subtitle=None):
        w = self.w
        if not w.queue.isHidden():
            w.queue.back.click()
        self.assertTrue(w.queue.isHidden())
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._set_srt(subtitle or self.srt)
        w.offset.setValue(offset)
        w.basename.setText(name)
        self.assertTrue(w.enqueue.isEnabled(), w.note.text())
        w.enqueue.click()
        self.assertFalse(w.queue.isHidden(), w.note.text())
        return w.queue.current

    def reopen(self):
        from ui.migration_interface import MigrationInterface
        self.w.shutdown()
        self.w = MigrationInterface()
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.shutdown)
        return self.w

    def make_multitrack(self):
        source = self.folder/"多轨.mkv"
        sub = self.folder/"alternate.srt"
        sub.write_text("1\n00:00:00,800 --> 00:00:01,900\nSecond track\n", encoding="utf-8")
        ffmpeg("-i", self.a, "-i", sub, "-i", self.srt,
               "-map", "0:v", "-map", "0:s", "-map", "1:s", "-map", "2:s",
               "-c:v", "copy", "-c:s", "srt", "-c:s:1", "ass",
               "-metadata:s:s:0", "language=jpn", "-metadata:s:s:0", "title=Skip",
               "-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=English",
               "-metadata:s:s:2", "language=zho", "-metadata:s:s:2", "title=简体", source)
        return source

    def choose_embedded(self):
        picker = self.w.subtitle_source
        self.wait(lambda: self.w.a.duration and picker.probe is None)
        picker.embedded.click()
        self.assertEqual(len(picker.selected()), 1)

    def choose_two(self):
        from PySide6.QtCore import Qt
        w = self.w
        w.a.selected.emit(self.make_multitrack())
        picker = w.subtitle_source
        self.wait(lambda: w.a.duration and picker.probe is None)
        self.assertEqual(picker.tracks.count(), 3)
        self.assertTrue(picker.ocr.isChecked())
        picker.embedded.click()
        self.assertTrue(w.ocr_options.isHidden())
        self.assertTrue(w.a.picture.box.isHidden())
        self.assertFalse(w.enqueue.isEnabled())
        for i in (1, 2):
            picker.tracks.item(i).setCheckState(Qt.Checked)
        self.assertEqual([t.language for t in picker.selected()], ["eng", "zho"])
        self.assertEqual([t.title for t in picker.selected()], ["English", "简体"])

    def test_embedded_queue_restores_selected_tracks_and_muxes_only_those(self):
        w = self.w
        self.choose_two()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._browse(1000)
        w._scrub_b(1250)
        w.ratings[0].click()
        w.keep.setChecked(True)
        w.enqueue.click()
        plan = w.queue.current.plan
        self.assertEqual(len(plan.embedded), 2)
        self.assertFalse(plan.area)
        self.assertIn("English", w.queue.detail.text())
        w = self.reopen()
        w.queue.edit.click()
        self.wait(lambda: not w.restoring and w.subtitle_source.probe is None)
        self.assertEqual(w.subtitle_source.selected(), plan.embedded)
        self.assertTrue(w.enqueue.isEnabled(), w.start.toolTip())
        w.enqueue.click()
        with patch.object(media, "_run_ocr", side_effect=AssertionError("不应执行 OCR")), \
                patch.object(media, "mux", side_effect=ValueError("模拟停止")):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        self.assertIn("模拟停止", w.queue.current.detail)
        w.queue.retry.click()
        w = self.reopen()
        with patch.object(media, "extract", side_effect=AssertionError("应恢复两轨校时结果")):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        item = w.queue.current
        self.assertEqual(item.state, "已完成", item.detail)
        tracks, _ = media.parse_subtitles(media._run(["-i", item.result], noop, probe=True))
        self.assertEqual([(t.language, t.title) for t in tracks], [("eng", "English"), ("zho", "简体")])
        for ext, ms, text in [(".srt", 1050, "Second track"), (".track2.srt", 550, "测试字幕")]:
            sub = read_srt(item.result.with_suffix(ext))[0]
            self.assertEqual((sub.start.ordinal, sub.text), (ms, text))

    def test_embedded_mixed_mkv_and_changed_tracks(self):
        source = self.make_multitrack()
        tracks, _ = media.parse_subtitles(media._run(["-i", source], noop, probe=True))
        chosen = tracks[1:]
        raw = media.extract(source, self.folder/"source.srt", "ch", (), False, noop, noop,
                            preserve_ass=True, tracks=chosen)
        self.assertEqual([path.suffix for path in raw], [".ass", ".srt"])
        result = media.mux(self.b, raw, self.folder/"mix.mkv", 4000, "ch", True, False,
                           noop, noop, embedded=chosen)
        log = media._run(["-i", result], noop, probe=True)
        self.assertEqual(media.parse_subtitles(log)[0], tuple(
            media.SubtitleTrack(i, t.codec, t.language, t.title) for i, t in enumerate(chosen, 1)))
        flags = ["(default)" in line for line in log.splitlines() if "Subtitle:" in line]
        self.assertEqual(flags, [True, False])
        with patch.object(media, "_run_ocr", side_effect=AssertionError("不能切换成 OCR")):
            with self.assertRaisesRegex(ValueError, "字幕轨道已变化"):
                media.extract(result, self.folder/"wrong.srt", "ch", (), False, noop, noop, tracks=chosen)

    def test_embedded_picture_tracks_and_legacy_queue(self):
        from backend.migration.storage import Entry
        import json
        log = """  Stream #0:2(jpn): Subtitle: hdmv_pgs_subtitle
  Stream #0:4[0x5](eng): Subtitle: mov_text (tx3g)
    Metadata:
      handler_name    : English SDH
  Stream #0:5: Subtitle: dvd_subtitle"""
        tracks, images = media.parse_subtitles(log)
        self.assertEqual(images, 2)
        self.assertEqual(tracks, (media.SubtitleTrack(4, "mov_text", "eng", "English SDH"),))
        w = self.w
        w.subtitle_source._populate((), images, "")
        self.assertTrue(w.subtitle_source.embedded.isHidden())
        self.assertIn("图片", w.subtitle_source.hint.text())
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.make_multitrack())
        self.wait(lambda: w.a.duration and w.subtitle_source.probe is None)
        self.assertTrue(w.subtitle_source.ocr.isChecked())
        plan = w._plan()
        self.assertFalse(plan.prefer or plan.embedded)
        old = json.loads(json.dumps(Entry("old", plan, "等待中", "", None).encode(), default=str))
        old["plan"].pop("embedded")
        old["plan"]["prefer"] = True
        legacy = Entry.decode(old).plan
        path, _ = legacy.execute(noop, noop)
        self.assertEqual(read_srt(path)[0].text, "测试字幕")
        w.subtitle_source.load(legacy.source, legacy)
        self.wait(lambda: w.subtitle_source.probe is None)
        self.assertEqual([t.title for t in w.subtitle_source.selected()], ["Skip"])
        w.subtitle_source.ocr.click()
        self.assertFalse(w._plan().embedded)
        self.assertFalse(w.ocr_options.isHidden())

    def test_embedded_extract_and_no_tracks(self):
        w = self.w
        w.mode.setCurrentText("只提取字幕")
        self.choose_two()
        w.txt.setChecked(True)
        w.enqueue.click()
        w.queue.start.click()
        self.wait(lambda: not w.job)
        item = w.queue.current
        self.assertEqual(item.state, "已完成", item.detail)
        self.assertEqual(read_srt(item.result)[0].text, "Second track")
        self.assertEqual(item.result.with_suffix(".track2.txt").read_text().strip(), "测试字幕")
        w.queue.back.click()
        w.a.selected.emit(self.a)
        w.a.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.subtitle_source.probe is None)
        self.assertTrue(w.subtitle_source.embedded.isHidden())
        self.assertTrue(w.subtitle_source.ocr.isChecked())
        self.assertEqual(w.subtitle_source.tracks.count(), 0)

    def test_manual_multitrack(self):
        w = self.w
        w.mode.setCurrentText("分步执行")
        self.choose_two()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.ratings[0].click()
        w.start.click()
        for step in w.steps:
            self.assertTrue(step.isEnabled(), w.note.text())
            step.click()
            self.wait(lambda: not w.job)
        self.assertEqual(len(w.raw), 2)
        self.assertEqual(len(w.synced), 2)
        self.assertTrue(w.result, w.note.text())
        self.assertEqual(sum(k == "Subtitle" for k, _ in media._tracks(w.result, noop)), 2)

    def test_saved_queue_edit_reorder_and_remove(self):
        w, q = self.w, self.w.queue
        w.styles.background.setChecked(True)
        first = self.queue_srt("第一项", .34, self.make_ass())
        second = self.queue_srt("第二项")
        q.up.click()
        q.edit.click()
        self.wait(lambda: w.b.duration and not w.restoring)
        w.basename.setText("改名")
        w.enqueue.click()
        self.queue_srt("移除")
        q.remove.click()
        expected = [second.plan, first.plan]
        w = self.reopen()
        q = w.queue
        self.assertFalse(q.isHidden())
        self.assertIsNone(w.job)
        self.assertEqual([t.plan for t in q.items], expected)
        self.assertEqual(q.start.text(), "继续队列")
        self.assertEqual(q.current.plan.basename, "改名")
        q.edit.click()
        self.wait(lambda: w.b.duration and not w.restoring)
        w.basename.setText("未保存的修改")
        w = self.reopen()
        self.assertEqual([t.plan for t in w.queue.items], expected)
        w.queue.remove.click()
        w.queue.remove.click()
        self.assertFalse(self.reopen().queue.items)
        self.assertTrue(self.b.exists() and self.srt.exists())

    def test_saved_queue_shutdown_and_resume_only_pending(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("已导出")
        q.start.click()
        self.wait(lambda: not w.job)
        old = first.result
        self.queue_srt("中断")
        self.queue_srt("待执行")
        release, runs = self.hold_first_export()
        self.assertEqual(runs, ["中断.mp4"])
        w = self.reopen()
        release.set()
        self.assertEqual([t.state for t in w.queue.items], ["已完成", "等待中", "等待中"])
        self.assertIsNone(w.job)
        self.assertEqual(w.queue.items[0].result, old)
        w.queue.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["中断.mp4", "中断.mp4", "待执行.mp4"])
        w = self.reopen()
        self.assertTrue(all(t.result.is_file() for t in w.queue.items))
        self.assertFalse(w.queue.start.isEnabled())
        w.queue.clear.click()
        self.assertFalse(self.reopen().queue.items)
        self.assertTrue(old.exists())

    def test_crash_after_alignment_and_after_export(self):
        import os
        import sys
        w, q = self.w, self.w.queue
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        self.choose_embedded()
        w.keep.setChecked(True)
        w._browse(1000)
        w._scrub_b(1250)
        w.ratings[0].click()
        w.enqueue.click()
        task = q.next_task()
        self.assertEqual(task.state, "执行中")
        # 独立进程在封装前强制退出，再次运行时在发布结果后、界面收到信号前退出。
        worker = """
import os, sys
from pathlib import Path
from backend.migration import media, queue
from backend.migration.storage import QueueStore
store = QueueStore(Path(sys.argv[1]))
entry, = store.load()
if sys.argv[2] == 'before':
    media.mux = lambda *a, **k: os._exit(71)
else:
    queue.align = media.extract = lambda *a, **k: os._exit(72)
store.run(entry.uid, entry.plan, lambda *a: None, lambda: None)
os._exit(73)
"""
        def crash(phase):
            return subprocess.run([sys.executable, "-c", worker, q.store.path, phase], timeout=60,
                                  env=dict(os.environ, TMPDIR=str(self.folder))).returncode

        self.assertEqual(crash("before"), 71)
        w = self.reopen()
        self.assertIsNone(w.job)
        self.assertIn("中断", w.queue.current.detail)
        self.assertIn("已保存时间轴同步结果", w.queue.current.detail)
        self.assertEqual(w.queue.current.plan, task.plan)
        self.assertFalse(task.plan.output.exists())
        w.queue.next_task()
        self.assertEqual(crash("after"), 73)
        w = self.reopen()
        self.assertEqual(w.queue.current.state, "已完成")
        self.assertFalse(w.queue.start.isEnabled())
        result = w.queue.current.result
        self.assertTrue(result.exists())
        self.assertEqual(read_srt(result.with_suffix(".srt"))[0].start.ordinal, 550)

    def test_checkpoint_reuses_extraction_and_clears_after_success(self):
        import sqlite3
        from contextlib import closing
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        self.choose_embedded()
        w.ratings[0].click()
        w.enqueue.click()
        with patch("backend.migration.queue.align", side_effect=ValueError("校时中断")):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        self.assertEqual(w.queue.current.state, "失败")
        w.queue.retry.click()
        w = self.reopen()
        self.assertIn("已保存字幕提取结果", w.queue.current.detail)
        with patch.object(media, "extract", side_effect=AssertionError("不应重复提取")):
            w.queue.start.click()
            self.wait(lambda: not w.job)
        self.assertEqual(w.queue.current.state, "已完成", w.queue.current.detail)
        with closing(sqlite3.connect(w.queue.store.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM progress").fetchone(), (0,))

    def test_unreadable_queue_is_not_overwritten(self):
        task = self.queue_srt("保留")
        path = self.w.queue.store.path
        original = path.read_bytes()
        path.write_bytes(b"invalid database")
        w = self.reopen()
        self.assertFalse(w.queue.isHidden())
        self.assertFalse(w.queue.back.isEnabled())
        self.assertIn("无法读取", w.queue.notice.text())
        self.assertEqual(path.read_bytes(), b"invalid database")
        path.write_bytes(original)
        w.queue.retry_storage.click()
        self.assertEqual(w.queue.current.plan, task.plan)
        self.assertTrue(w.queue.back.isEnabled())

    def test_checkpoint_invalidated_when_input_changes(self):
        w, q = self.w, self.w.queue
        w.keep.setChecked(True)
        self.queue_srt("替换输入", .1)
        with patch.object(media, "mux", side_effect=ValueError("目标盘不可用")):
            q.start.click()
            self.wait(lambda: not w.job)
        w = self.reopen()
        self.assertEqual(w.queue.current.state, "失败")
        self.assertIn("目标盘不可用", w.queue.current.detail)
        self.srt.write_text(self.srt.read_text().replace("测试字幕", "换过的字幕内容"))
        w.queue.retry.click()
        w.queue.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(read_srt(w.queue.current.result.with_suffix(".srt"))[0].text, "换过的字幕内容")

    def test_queue_io_error_blocks_start_and_allows_retry(self):
        w, q = self.w, self.w.queue
        task = self.queue_srt("暂时无法保存")
        with patch.object(q.store, "save", side_effect=OSError("空间不足")):
            q.start.click()
            self.assertIsNone(w.job)
            self.assertIsNone(q.active)
            self.assertEqual(task.state, "等待中")
            self.assertFalse(q.retry_storage.isHidden())
            self.assertIn("空间不足", q.notice.text())
        q.retry_storage.click()
        self.assertTrue(q.retry_storage.isHidden())
        self.assertEqual(self.reopen().queue.current.plan, task.plan)

    def test_primary_action_runs_all_pending_in_order(self):
        w, q = self.w, self.w.queue
        self.assertTrue(w.queue_by_default)
        self.assertTrue(w.start.isDefault())
        first = self.queue_srt("第一项")
        self.assertIsNone(w.job)
        q.back.click()
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.a)
        self.choose_embedded()
        self.wait(lambda: w.a.duration)
        self.assertIn("2 项", w.start.text())
        w.start.click()
        self.assertFalse(q.isHidden())
        self.assertIs(q.active, first)
        self.assertEqual(len(q.items), 2)
        self.assertIsNone(w.a.path)
        self.wait(lambda: not w.job)
        self.assertEqual([item.state for item in q.items], ["已完成", "已完成"])
        self.assertEqual(read_srt(q.current.result)[0].text, "测试字幕")
        q.back.click()
        self.assertEqual(w.mode.currentText(), "完整迁移")
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.a)
        self.choose_embedded()
        self.wait(lambda: w.a.duration)
        self.assertEqual(w.start.text(), "加入并开始队列")
        w.start.click()
        self.assertIs(q.active, q.items[2])
        self.wait(lambda: not w.job)
        self.assertEqual(q.items[2].result.name, "A (1).srt")

    def test_invalid_new_task_does_not_start_waiting_jobs(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("等待")
        q.back.click()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._set_srt(self.srt)
        w.basename.setText("错误/文件名")
        w.start.click()
        self.assertIsNone(w.job)
        self.assertTrue(q.isHidden())
        self.assertEqual(q.items, [first])
        self.assertEqual(first.state, "等待中")
        self.assertEqual(w.b.path, self.b)
        self.assertIn("路径", w.note.text())

    def test_queue_order_settings_and_real_exports(self):
        w, q = self.w, self.w.queue
        w.keep.setChecked(True)
        w.styles.keep_ass.setChecked(True)
        w.styles.background.setChecked(True)
        first = self.queue_srt("同名", -.1)
        q.back.click()
        self.assertFalse(w.keep.isChecked() or w.styles.keep_ass.isChecked() or w.styles.background.isChecked())
        w.keep.setChecked(True)
        second = self.queue_srt("同名", .3)
        self.assertIsNone(w.b.path)
        self.assertTrue(first.plan.keep_ass)
        self.assertEqual(first.plan.points[0].offset, -100)
        self.assertFalse(second.plan.keep_ass)
        q.up.click()
        self.assertEqual(q.items, [second, first])
        self.assertFalse(first.plan.output.exists())
        q.start.click()
        self.assertIs(q.active, second)
        self.assertFalse(q.remove.isEnabled())
        self.wait(lambda: not w.job)
        self.assertEqual([t.state for t in q.items], ["已完成", "已完成"], q.detail.text())
        self.assertEqual(second.result.name, "同名.mp4")
        self.assertEqual(first.result.name, "同名 (1).mp4")
        self.assertEqual(read_srt(second.result.with_suffix(".srt"))[0].start.ordinal, 600)
        self.assertEqual(read_srt(first.result.with_suffix(".srt"))[0].start.ordinal, 200)
        self.assertTrue(first.result.with_suffix(".ass").exists())
        self.assertFalse(second.result.with_suffix(".ass").exists())
        self.assertFalse(q.start.isEnabled())
        q.clear.click()
        self.assertFalse(q.items)
        self.assertTrue((self.folder/"同名.mp4").is_file())

    def test_add_task_uses_preferences_not_previous_settings(self):
        from backend.config import config
        from backend.migration.bilingual import DEFAULT_AREA
        w, q = self.w, self.w.queue
        for setting in (config.language, config.mode, config.generateTxt, config.saveDirectory):
            self.addCleanup(setattr, setting, "value", setting.value)
        config.language.value = "en"
        config.mode.value = "accurate"
        config.generateTxt.value = True
        config.saveDirectory.value = str(self.folder)
        w.mode.setCurrentText("只提取字幕")
        w.extract_format.setCurrentText("ASS")
        w.format.setCurrentText("MKV")
        w.folder = self.folder/"custom"
        w.folder.mkdir()
        w.language.setCurrentIndex(w.language.findData("ch"))
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData("fast"))
        w.txt.setChecked(False)
        w.default.setChecked(False)
        w.keep.setChecked(True)
        w.styles.keep_ass.setChecked(True)
        w.styles.size_box.setValue(90)
        w._draw_region((.5,.8,.1,.9))
        w.bilingual.click()
        w.lower_language.setCurrentIndex(w.lower_language.findData("korean"))
        w.lower_styles.size_box.setValue(39)
        w._draw_region((.6,.9,.1,.8))
        w.band_output.setCurrentIndex(w.band_output.findData("lower"))
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        w.enqueue.click()
        plan = q.current.plan
        q.back.click()
        self.assertEqual(w.mode.currentText(), "完整迁移")
        self.assertEqual(w.language.currentData(), "en")
        self.assertEqual(w.ocr_mode.currentData(), "accurate")
        self.assertTrue(w.txt.isChecked() and w.default.isChecked() and w.subtitle_source.ocr.isChecked())
        self.assertFalse(w.keep.isChecked() or w.styles.keep_ass.isChecked() or w.bilingual.isChecked())
        self.assertEqual(w.styles.value, SubtitleStyle())
        self.assertEqual(w.lower_styles.value, SubtitleStyle())
        self.assertEqual(w.lower_language.currentData(), "japan")
        self.assertEqual(w.dual_area, DEFAULT_AREA)
        self.assertEqual(w.band_output.currentData(), "both")
        self.assertEqual(w.area.itemData(w.custom_area), (.72, .94, .1, .9))
        self.assertEqual(w.extract_format.currentText(), "SRT")
        self.assertEqual(w.format.currentIndex(), 0)
        self.assertEqual(w._destination(), self.folder)
        self.assertIsNone(w.folder)
        w.show_queue.click()
        q.edit.click()
        self.wait(lambda: w.a.duration and not w.restoring)
        self.assertEqual(w._plan(), plan)
        w.reset_draft.click()
        q.back.click()
        self.assertFalse(w.bilingual.isChecked())
        self.assertEqual(w.styles.value, SubtitleStyle())
        self.assertEqual(q.current.plan, plan)

    def test_dual_manual_default_and_optional_scan(self):
        w = self.w
        w.keep.setChecked(True)
        with patch("ui.migration_interface.scan", wraps=scan) as match:
            w.a.selected.emit(self.a)
            self.choose_embedded()
            w.b.selected.emit(self.b)
            self.wait(lambda: w.a.duration and w.b.duration)
            self.assertEqual(w.rail.duration, w.a.duration)
            self.assertTrue(w.play.isEnabled())
            self.assertFalse(w.start.isEnabled())
            self.assertFalse(w.enqueue.isEnabled())
            for mode in ("只同步时间轴", "只封装视频", "同步后封装", "分步执行", "完整迁移"):
                w.mode.setCurrentText(mode)
                self.assertIsNone(w.job)
            self.assertFalse(w.rail.points)
            match.assert_not_called()
            w._browse(1200)
            w._scrub_b(1400)
            w.ratings[0].click()
            self.assertTrue(w.enqueue.isEnabled())
            self.assertEqual(w.point.offset, 200)
            self.assertEqual(w.rescan.text(), "自动匹配")
            w.rescan.click()
            self.wait(lambda: not w.job)
            match.assert_called_once()
            self.assertGreaterEqual(len(w.rail.points), 2)
            self.assertIsNone(w.result)
            self.assertFalse(w.queue.items)
            w.undo_scan.click()
            self.assertEqual(len(w.rail.points), 1)
            self.assertEqual((w.point.source, w.point.target, w.point.judgement), (1200, 1400, "吻合"))
            self.assertEqual((w.a.player.position(), w.b.player.position()), (1200, 1400))
            w.start.click()
            self.wait(lambda: not w.job)
            self.assertTrue(w.queue.current.result, w.note.text())
            self.assertEqual(read_srt(w.queue.current.result.with_suffix(".srt"))[0].start.ordinal, 500)

    def test_matching_same_time_without_scan_and_cancel(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w.ratings[0].click()
        self.assertEqual(w.point.offset, 0)
        self.assertTrue(w.start.isEnabled())
        with patch("ui.migration_interface.scan", side_effect=ValueError("无法读取画面")):
            w.rescan.click()
            self.wait(lambda: not w.job)
        self.assertEqual(w.point.judgement, "吻合")
        self.assertTrue(w.start.isEnabled())
        w.rescan.click()
        w.cancel.click()
        self.wait(lambda: not w.job)
        self.assertEqual(w.point.judgement, "吻合")
        self.assertTrue(w.undo_scan.isHidden())
        w.a.seek(1500)
        w._scrub_b(1750)
        self.assertEqual([(p.source, p.target) for p in w.rail.points], [(0, 0), (1500, 1750)])
        w.swap.click()
        self.wait(lambda: w.a.duration and w.b.duration)
        self.assertIsNone(w.job)
        self.assertFalse(w.rail.points)
        self.assertFalse(w.start.isEnabled())

    def test_queue_match_validation_edit_and_extract(self):
        w, q = self.w, self.w.queue
        w.keep.setChecked(True)
        w.a.selected.emit(self.a)
        self.choose_embedded()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w.rail.points = [Point(0, 100), Point(3000, 3100, Status.MATCH)]
        w._select(0)
        self.assertFalse(w.enqueue.isEnabled())
        w.ratings[0].click()
        w.format.setCurrentIndex(2)
        w.enqueue.click()
        item = q.current
        self.assertIsNotNone(item)
        self.assertEqual(item.plan.output.name, "B-C.mkv")
        q.edit.click()
        self.wait(lambda: w.rail.points)
        self.assertEqual(w.point.judgement, "吻合")
        w.plus.click()
        self.assertEqual(item.plan.points[0].target, 100)
        w.reset_draft.click()
        self.assertEqual(item.plan.points[0].target, 100)
        q.edit.click()
        self.wait(lambda: w.rail.points)
        w.basename.setText("重新编辑")
        w.enqueue.click()
        self.assertEqual(q.items, [item])
        self.assertEqual(item.plan.output.name, "重新编辑.mkv")
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(item.state, "已完成", item.detail)
        self.assertEqual(read_srt(item.result.with_suffix(".srt"))[0].start.ordinal, 400)

    def test_queue_failure_retry_and_draft(self):
        w, q = self.w, self.w.queue
        missing = self.folder/"暂缺.srt"
        missing.write_bytes(self.srt.read_bytes())
        first = self.queue_srt("第一项", subtitle=missing)
        second = self.queue_srt("第二项")
        missing.unlink()
        q.back.click()
        w.basename.setText("尚未确认")
        w.show_queue.click()
        self.assertFalse(q.edit.isEnabled())
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(first.state, "失败")
        self.assertIn("暂缺.srt", first.detail)
        self.assertEqual(second.state, "已完成")
        q.table.setCurrentItem(first)
        missing.write_bytes(self.srt.read_bytes())
        q.retry.click()
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(first.state, "已完成", first.detail)
        self.assertFalse((self.folder/"第二项 (1).mp4").exists())
        q.back.click()
        self.assertEqual(w.basename.text(), "尚未确认")

    def test_output_permission_pauses_before_extraction_and_can_resume(self):
        w, q = self.w, self.w.queue
        w.a.selected.emit(self.a)
        self.choose_embedded()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w.ratings[0].click()
        w.enqueue.click()
        first = q.current
        second = self.queue_srt("后续任务")
        with patch.object(media, "check_output_directory",
                          side_effect=media.OutputAccessError("输出目录未授权")) as probe, \
                patch.object(media, "extract") as extract:
            q.start.click()
            self.wait(lambda: not w.job)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(probe.call_args.args[0], first.plan.output.parent)
            self.assertTrue(probe.call_args.kwargs["video"])
            extract.assert_not_called()
        self.assertEqual([first.state, second.state], ["等待中", "等待中"])
        self.assertIn("输出目录未授权", first.detail)
        self.assertIn("暂停", w.note.text())
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual([first.state, second.state], ["已完成", "已完成"])

    def test_manual_output_permission_checked_before_ocr(self):
        w = self.w
        w.mode.setCurrentText("分步执行")
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration and w.subtitle_source.probe is None)
        with patch.object(media, "check_output_directory",
                          side_effect=media.OutputAccessError("输出目录未授权")), \
                patch.object(media, "extract") as extract:
            w.steps[0].click()
            self.wait(lambda: not w.job)
            extract.assert_not_called()
        self.assertIn("输出目录未授权", w.note.text())
        self.assertTrue(w.steps[0].isEnabled())

    def test_output_check_only_touches_temporary_file(self):
        before = set(self.folder.iterdir())
        with patch.object(media.sys, "platform", "darwin"):
            media.check_output_directory(self.folder, noop, noop)
            media.check_output_directory(self.folder, noop, noop, video=True)
            with patch.object(media.os, "open", side_effect=PermissionError) as opened:
                with self.assertRaises(media.OutputAccessError):
                    media.check_output_directory(self.folder, noop, noop, video=True)
                self.assertEqual(opened.call_args.args[0], self.folder)
            with patch.object(media.tempfile, "NamedTemporaryFile", side_effect=PermissionError):
                with self.assertRaisesRegex(media.OutputAccessError, "文件与文件夹"):
                    media.check_output_directory(self.folder, noop, noop)
            with patch("builtins.open", side_effect=PermissionError):
                with self.assertRaises(media.OutputAccessError):
                    media.check_output_directory(self.folder, noop, noop)
        self.assertEqual(set(self.folder.iterdir()), before)

    def hold_first_export(self):
        from threading import Event
        from backend.migration.queue import MigrationPlan
        ready = Event()
        self.addCleanup(ready.set)
        runs = []
        execute = MigrationPlan.execute

        def gated(plan, report, check, **kwargs):
            runs.append(plan.output.name)
            if len(runs) == 1:
                report(24, "测试进度")
                while not ready.wait(.01):
                    check()
            return execute(plan, report, check, **kwargs)

        self.enterContext(patch.object(MigrationPlan, "execute", gated))
        self.w.queue.start.click()
        self.wait(lambda: self.w.queue_percent == 24)
        return ready, runs

    def test_append_while_exporting_then_run_in_order(self):
        from backend.config import config
        self.addCleanup(setattr, config.queueByDefault, "value", config.queueByDefault.value)
        config.queueByDefault.value = False
        w, q = self.w, self.w.queue
        first = self.queue_srt("第一项")
        second = self.queue_srt("第二项")
        release, runs = self.hold_first_export()
        running = w.queue_job
        self.assertTrue(q.back.isEnabled())
        q.back.click()
        self.assertTrue(w.appending)
        self.assertIn("24%", w.background_status.text())
        self.assertTrue(w.cancel.isHidden())
        w.mode.setCurrentText("只提取字幕")
        w.a.selected.emit(self.a)
        self.choose_embedded()
        self.wait(lambda: w.a.duration)
        self.assertTrue(w.play.isEnabled())
        w.basename.setText("第三项")
        w.show_queue.click()
        self.assertEqual(w.progress.value(), 24)
        self.assertIn("1/2", w.note.text())
        q.back.click()
        self.assertEqual(w.basename.text(), "第三项")
        self.assertEqual(w.start.text(), "追加到队尾")
        self.assertTrue(w.enqueue.isHidden())
        w.start.click()
        self.assertIs(w.queue_job, running)
        self.assertEqual(q.items[:2], [first, second])
        self.assertEqual(q.items[2].state, "等待中")
        self.assertEqual(runs, ["第一项.mp4"])
        self.assertIn("1/3", w.note.text())
        self.assertFalse(q.start.isEnabled())
        release.set()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "第二项.mp4", "第三项.srt"])
        self.assertTrue(all(item.result and item.result.exists() for item in q.items))

    def test_queue_finishes_during_draft(self):
        from backend.config import config
        self.addCleanup(setattr, config.queueByDefault, "value", config.queueByDefault.value)
        config.queueByDefault.value = False
        w, q = self.w, self.w.queue
        self.queue_srt("第一项")
        release, runs = self.hold_first_export()
        q.back.click()
        w.mode.setCurrentText("只同步时间轴")
        w.b.selected.emit(self.b)
        w._set_srt(self.srt)
        self.wait(lambda: w.b.duration)
        w.offset.setValue(.1)
        w.basename.setText("追加校时")
        release.set()
        self.wait(lambda: not w.job)
        self.assertTrue(q.isHidden())
        self.assertEqual(w.basename.text(), "追加校时")
        self.assertEqual(w.offset.value(), .1)
        self.assertIn("自动开始", w.background_status.text())
        self.assertEqual(len(q.items), 1)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "追加校时.srt"])
        self.assertEqual(read_srt(q.current.result)[0].start.ordinal, 400)

    def test_batch_append_while_exporting(self):
        import shutil
        w, q = self.w, self.w.queue
        self.queue_srt("第一项")
        release, runs = self.hold_first_export()
        q.back.click()
        other = self.folder/"另一段.mp4"
        shutil.copyfile(self.a, other)
        w.a.selected.emit(self.a)
        self.choose_embedded()
        w._batch_files([self.a, other])
        self.assertEqual([t.state for t in q.items], ["执行中", "等待中", "等待中"])
        release.set()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "A.srt", "另一段.srt"])
        self.assertTrue(all(item.result for item in q.items))

    def test_cancel_scan_does_not_cancel_queue(self):
        import time
        w, q = self.w, self.w.queue
        first = self.queue_srt("第一项")
        self.queue_srt("第二项")
        release, runs = self.hold_first_export()
        q.back.click()
        w.a.selected.emit(self.a)
        self.choose_embedded()
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)

        def scan_until_cancelled(*args, **kwargs):
            kwargs["report"](56, "扫描中")
            while True:
                kwargs["check"]()
                time.sleep(.01)

        with patch("ui.migration_interface.scan", scan_until_cancelled):
            w.rescan.click()
            self.wait(lambda: w.progress.value() == 56)
            self.assertEqual(w.cancel.text(), "停止匹配")
            self.assertIn("24%", first.text(4))
            w.cancel.click()
            self.wait(lambda: not w.editor_job)
        self.assertIs(q.active, first)
        self.assertFalse(w.queue_job.stopping)
        w.ratings[0].click()
        w.basename.setText("匹配完成")
        w.start.click()
        self.assertEqual(q.items[-1].plan.points[0].offset, 0)
        release.set()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "第二项.mp4", "匹配完成.mp4"])
        self.assertTrue(all(item.result for item in q.items))

    def test_queue_advances_during_match_without_changing_draft(self):
        from threading import Event
        w, q = self.w, self.w.queue
        self.queue_srt("前一项")
        self.queue_srt("后一项")
        release, runs = self.hold_first_export()
        matched = Event()
        self.addCleanup(matched.set)
        q.back.click()
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w.basename.setText("保留草稿")

        def scan_draft(*args, report, check):
            report(42, "匹配草稿")
            while not matched.wait(.01):
                check()
            return [Point(0, 0, Status.MATCH)]

        with patch("ui.migration_interface.scan", scan_draft):
            w.rescan.click()
            self.wait(lambda: w.progress.value() == 42)
            release.set()
            self.wait(lambda: not w.queue_job)
            self.assertEqual(runs, ["前一项.mp4", "后一项.mp4"])
            self.assertTrue(q.isHidden())
            self.assertEqual(w.progress.value(), 42)
            self.assertIn("匹配草稿", w.note.text())
            self.assertEqual(w.basename.text(), "保留草稿")
            self.assertTrue(w.editor_job)
            matched.set()
            self.wait(lambda: not w.job)
        self.assertEqual(len(w.rail.points), 1)
        self.assertEqual(len(q.items), 2)
        self.assertTrue(w.manual_option.isEnabled())

    def test_reorder_and_edit_waiting_while_running(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("执行中")
        second = self.queue_srt("第二项")
        third = self.queue_srt("第三项")
        release, runs = self.hold_first_export()
        running = w.queue_job
        self.assertFalse(q.edit.isEnabled() or q.up.isEnabled() or q.down.isEnabled())
        q._move(1)
        w._edit_task()
        self.assertIsNone(w.edit_item)
        q.table.setCurrentItem(second)
        self.assertFalse(q.up.isEnabled())
        q._move(-1)
        self.assertEqual(q.items, [first, second, third])
        q.down.click()
        self.assertIs(q.current, second)
        self.assertFalse(q.down.isEnabled())
        self.assertEqual(q.items, [first, third, second])
        q.up.click()
        self.assertEqual(q.items, [first, second, third])
        q.table.setCurrentItem(third)
        q.up.click()
        self.assertEqual(third.text(0), "2")
        q.edit.click()
        self.wait(lambda: w.b.duration)
        self.assertFalse(w.enqueue.isHidden())
        self.assertEqual(w.enqueue.text(), "保存修改")
        self.assertTrue(w.start.isHidden())
        w.basename.setText("修改后")
        w.offset.setValue(.5)
        w.keep.setChecked(True)
        w.enqueue.click()
        self.assertIs(w.queue_job, running)
        self.assertEqual(q.items, [first, third, second])
        self.assertEqual(runs, ["执行中.mp4"])
        release.set()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["执行中.mp4", "修改后.mp4", "第二项.mp4"])
        self.assertEqual(read_srt(third.result.with_suffix(".srt"))[0].start.ordinal, 800)
        self.assertFalse((self.folder/"第三项.mp4").exists())

    def test_reorder_leaves_failed_row_in_place(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("第一项")
        second = self.queue_srt("第二项")
        failed = self.queue_srt("失败项")
        failed.finish("失败", "上次执行失败")
        last = self.queue_srt("最后一项")
        release, runs = self.hold_first_export()
        q.table.setCurrentItem(failed)
        self.assertFalse(q.up.isEnabled() or q.down.isEnabled() or q.edit.isEnabled())
        q.table.setCurrentItem(last)
        q.up.click()
        self.assertEqual(q.items, [first, last, failed, second])
        self.assertFalse(q.up.isEnabled())
        release.set()
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "最后一项.mp4", "第二项.mp4"])
        self.assertEqual(failed.state, "失败")

    def test_wait_for_save_before_starting_edited_task(self):
        w, q = self.w, self.w.queue
        self.queue_srt("第一项")
        self.queue_srt("第二项")
        edited = self.queue_srt("第三项")
        self.queue_srt("第四项")
        release, runs = self.hold_first_export()
        q.table.setCurrentItem(edited)
        q.edit.click()
        release.set()
        self.wait(lambda: not w.queue_job and w.b.duration)
        self.assertIsNone(q.active)
        self.assertTrue(q.busy)
        self.assertIn("保存修改", w.background_status.text())
        self.assertEqual(runs, ["第一项.mp4", "第二项.mp4"])
        w.basename.setText("目录/无效")
        w.enqueue.click()
        self.assertIs(w.edit_item, edited)
        self.assertEqual(edited.plan.output.name, "第三项.mp4")
        self.assertIsNone(q.active)
        w.basename.setText("已确认")
        w.enqueue.click()
        self.assertIs(q.active, edited)
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "第二项.mp4", "已确认.mp4", "第四项.mp4"])
        self.assertFalse(q.busy)

    def test_cancel_edit_resumes_original_task(self):
        w, q = self.w, self.w.queue
        self.queue_srt("第一项")
        edited = self.queue_srt("原任务", .4)
        release, runs = self.hold_first_export()
        q.table.setCurrentItem(edited)
        q.edit.click()
        self.wait(lambda: w.b.duration)
        w.basename.setText("放弃修改")
        w.offset.setValue(1)
        release.set()
        self.wait(lambda: not w.queue_job)
        self.assertEqual(runs, ["第一项.mp4"])
        w.reset_draft.click()
        self.assertIs(q.active, edited)
        self.wait(lambda: not w.job)
        self.assertEqual(runs, ["第一项.mp4", "原任务.mp4"])
        self.assertEqual(edited.plan.points[0].offset, 400)
        self.assertTrue(edited.result.exists())

    def test_remove_waiting_while_running(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("正在执行")
        skipped = self.queue_srt("待移除")
        last = self.queue_srt("继续执行")
        q.start.click()
        self.assertIs(q.active, first)
        self.assertFalse(q.remove.isEnabled())
        q._remove()
        self.assertEqual(q.items, [first, skipped, last])
        q.table.setCurrentItem(skipped)
        self.assertTrue(q.remove.isEnabled())
        self.assertTrue(q.edit.isEnabled())
        q.remove.click()
        self.assertIs(q.active, first)
        self.assertEqual(q.items, [first, last])
        self.assertEqual(last.text(0), "2")
        self.assertIn("等待 1", q.summary.text())
        self.assertIn("第 1/2 项", w.note.text())
        self.wait(lambda: not w.job)
        self.assertEqual([t.state for t in q.items], ["已完成", "已完成"])
        self.assertTrue(first.result.is_file() and last.result.is_file())
        self.assertFalse(skipped.plan.output.exists())
        self.assertTrue(self.srt.is_file() and self.b.is_file())

    def test_remove_only_waiting_job_does_not_stop_active(self):
        w, q = self.w, self.w.queue
        first = self.queue_srt("唯一保留")
        second = self.queue_srt("最后等待")
        q.start.click()
        q.table.setCurrentItem(second)
        q.remove.click()
        self.assertEqual(q.items, [first])
        self.assertIn("第 1/1 项", w.note.text())
        self.assertFalse(q.remove.isEnabled())
        self.wait(lambda: not w.job)
        self.assertEqual(first.state, "已完成")
        self.assertFalse(second.plan.output.exists())
        self.assertFalse(q.start.isEnabled())

    def test_queue_stop_and_resume(self):
        import time
        w, q = self.w, self.w.queue
        first = self.queue_srt("任务一", .4)
        q.edit.click()
        self.wait(lambda: w.b.duration)
        self.assertEqual(w.offset.value(), .4)
        w.enqueue.click()
        second = self.queue_srt("任务二")

        def wait_for_cancel(report, check, **kwargs):
            while True:
                check()
                time.sleep(.01)

        with patch("backend.migration.queue.MigrationPlan.execute", side_effect=wait_for_cancel):
            q.start.click()
            w.cancel.click()
            self.wait(lambda: not w.job)
        self.assertEqual([t.state for t in q.items], ["等待中", "等待中"])
        self.assertFalse(first.plan.output.exists())
        self.assertFalse(second.plan.output.exists())
        q.remove.click()
        self.assertEqual(q.items, [second])
        q.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(second.result.is_file())

    def test_manual_stages_and_recheck(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        self.assertFalse(w.locked)
        self.assertIsNone(w.raw)
        w.mode.setCurrentIndex(1)
        self.choose_embedded()
        w._browse(1800)
        w.add.click()
        self.assertFalse(w.start.isEnabled())
        w.delete.click()
        w.undo.click()
        self.assertEqual(w.point.source, 1800)
        w.plus.click()
        w.restore.click()
        for i in range(len(w.rail.points)):
            w._select(i)
            w.ratings[0].click()
        w.start.click()
        self.assertTrue(w.locked)
        for btn in w.steps:
            self.assertTrue(btn.isEnabled(), w.note.text())
            btn.click()
            self.wait(lambda: w.job is None)
        self.assertTrue(w.result and w.result.exists(), w.note.text())
        self.assertTrue(w.synced.exists())
        raw = w.raw
        original = w.synced
        before = original.read_bytes()
        w.edit.click()
        self.assertIsNone(w.synced)
        self.assertEqual(raw, w.raw)
        w._select(0)
        w.plus.click()
        w.ratings[1].click()
        w.start.click()
        w.steps[1].click()
        self.wait(lambda: w.job is None)
        self.assertEqual(original.read_bytes(), before)
        self.assertNotEqual(original, w.synced)
        self.assertNotEqual(before, w.synced.read_bytes())
        w.b.selected.emit(None)
        self.assertFalse(w.rail.points)
        self.assertEqual(raw, w.raw)

    def test_direct_srt_preview_and_auto(self):
        w = self.w
        w.keep.setChecked(True)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._set_srt(self.srt)
        w.b.seek(700)
        self.wait(lambda: w.b.picture.subtitle == "测试字幕")
        w.captions.click()
        self.assertEqual(w.b.picture.subtitle, "")
        w.offset.setValue(-.1)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.queue.current.result, w.note.text())
        self.assertEqual(w.queue.current.result.name, "B-C.mp4")
        self.assertEqual(read_srt(w.queue.current.result.with_suffix(".srt"))[0].start.ordinal, 200)

    def test_play_from_adjusted_b_and_recover_stopped_target(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w._browse(500)
        w.b.slider.setValue(1250)
        w.ratings[0].click()
        first = w.point
        w.b.seek(500)  # 模拟 B 仍停在旧位置
        w.play.click()
        self.assertEqual(w.b.player.position(), 1250)
        self.wait(lambda: w.a.player.position() >= 900 and w.b.player.position() >= 1650)
        self.assertNotIn("A 00:00.5", w.where.text())
        w.b.player.pause()
        w.b.seek(250)
        self.wait(lambda: w.b.player.isPlaying() and w.b.player.position() >= 1650)
        w.play.click()
        ms = w.a.player.position()
        self.assertEqual(w.b.player.position(), ms+750)
        w.plus.click()
        self.assertEqual((first.source, first.target, first.status), (500, 1250, Status.MATCH))
        self.assertEqual((w.point.source, w.point.target), (ms, ms+850))
        w.play.click()
        self.wait(lambda: w.a.player.position() > ms+250 and w.b.player.position() > ms+1100)
        w.play.click()
        self.assertEqual(w.b.player.position()-w.a.player.position(), 850)

    def test_playback_follows_segment_speed_and_locked_b_seek(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        points = [Point(500, 750, Status.MATCH), Point(2500, 3250, Status.MATCH)]
        w.rail.points = points
        w.locked = True
        w._select(0)
        w.b.slider.setValue(1375)
        self.assertEqual((w.a.player.position(), w.b.player.position()), (1000, 1375))
        w.play.click()
        self.assertAlmostEqual(w.b.player.playbackRate(), 1.25)
        self.wait(lambda: w.a.player.position() >= 1500 and w.b.player.position() >= 1900)
        w._seek_preview(2600, snap=False)
        self.assertEqual(w.b.player.position(), 3350)
        self.assertAlmostEqual(w.b.player.playbackRate(), 1)
        w.play.click()
        self.assertTrue(w.locked)
        self.assertEqual([(p.source, p.target) for p in points], [(500, 750), (2500, 3250)])

    def test_playback_waits_for_negative_offset_and_crosses_cut(self):
        w = self.w
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration)
        w.rail.points = [Point(1000, 500, Status.MATCH, skip_until_next=True),
                         Point(1750, 750, Status.MATCH)]
        w._browse(0)
        w.play.click()
        self.assertFalse(w.b.player.isPlaying())
        self.assertIn("等待片头", w.where.text())
        self.wait(lambda: w.b.player.isPlaying() and w.b.player.position() > 0)
        w._seek_preview(1250, snap=False)
        self.assertFalse(w.b.player.isPlaying())
        self.assertEqual(w.b.player.position(), 500)
        self.assertIn("跳过删减段", w.where.text())
        self.wait(lambda: w.a.player.position() > 2000 and w.b.player.position() > 950)
        w.play.click()
        self.assertEqual(w.b.player.position(), w.a.player.position()-1000)

    def test_seek_keys_preserve_mapping_and_input_focus(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from ui.migration_preview import SeekSteps

        w = self.w
        w.show()
        self.addCleanup(w.hide)
        w.activateWindow()
        self.assertFalse(w.forward.isEnabled())
        w.a.selected.emit(self.a)
        w.b.selected.emit(self.b)
        self.wait(lambda: w.a.duration and w.b.duration and w.isActiveWindow())
        points = [Point(1000, 1200, Status.MATCH), Point(3000, 3500, Status.MATCH)]
        w.rail.points = points.copy()
        w._select(0)
        w.step_toggle.click()
        self.assertEqual((w.seek_steps.backward.value(), w.seek_steps.forward.value()), (5, 5))
        w.seek_steps.backward.setValue(.5)
        w.seek_steps.forward.setValue(1)
        reopened = SeekSteps()
        self.addCleanup(reopened.deleteLater)
        self.assertEqual((reopened.backward.value(), reopened.forward.value()), (.5, 1))
        w.b.slider.setFocus()
        QTest.keyClick(w.b.slider, Qt.Key_Right)
        self.assertEqual((w.a.player.position(), w.b.player.position()), (2000, 2350))
        QTest.keyClick(w.b.slider, Qt.Key_Left)
        self.assertEqual((w.a.player.position(), w.b.player.position()), (1500, 1775))
        self.assertFalse(w.playing)
        for editor in (w.seek_steps.backward, w.offset, w.basename):
            editor.setFocus()
            QTest.keyClick(editor, Qt.Key_Right)
            self.assertEqual(w.a.player.position(), 1500)
        w._replay()
        w.forward.click()
        self.assertIsNone(w.replay_from)
        self.assertTrue(w.playing)
        w._pause()
        self.assertEqual(w.rail.points, points)
        self.assertTrue(all(p.status == Status.MATCH for p in points))
        w.locked = True
        w._refresh()
        w.back.click()
        self.assertEqual(w.b.player.position(), mapped_time(points, w.a.player.position()))
        self.assertTrue(w.locked)

    def test_seek_single_video_and_boundaries(self):
        w = self.w
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._set_srt(self.srt)
        w.offset.setValue(.2)
        w.seek_steps.forward.setValue(.8)
        w.forward.click()
        self.assertEqual(w.b.player.position(), 800)
        self.assertEqual(w.b.picture.subtitle, "测试字幕")
        w.back.click()
        self.assertEqual(w.b.player.position(), 0)
        self.assertEqual(w.offset.value(), .2)
        w.b.selected.emit(None)
        w.a.selected.emit(self.a)
        self.wait(lambda: w.a.duration)
        w.seek_steps.forward.setValue(600)
        w.forward.click()
        self.assertEqual(w.a.player.position(), w.a.duration)
        w.back.click()
        self.assertEqual(w.a.player.position(), 0)

    def test_style_preview_and_remux(self):
        from backend.config import config
        self.addCleanup(setattr, config.queueByDefault, "value", config.queueByDefault.value)
        config.queueByDefault.value = False
        w = self.w
        w.b.selected.emit(self.b)
        self.wait(lambda: w.b.duration)
        w._set_srt(self.srt)
        w.style_toggle.click()
        self.assertTrue(w.b.picture.show_sample)
        self.assertEqual(w.b.picture.subtitle_style.opacity, 0)
        w.styles.background.click()
        w.styles.opacity.setValue(57)
        w.styles.back_color.set_color("#123456")
        w.styles.size_box.setValue(75)
        w.styles.keep_ass.click()
        self.assertEqual(w.b.picture.subtitle_style.opacity, 57)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertTrue(w.result, w.note.text())
        first, synced = w.result, w.synced
        self.assertIn("&H6E563412", first.with_suffix(".ass").read_text(encoding="utf-8"))
        w.styles.reset.click()
        self.assertEqual(w.b.picture.subtitle_style, SubtitleStyle())
        self.assertEqual(w.synced, synced)
        self.assertIsNone(w.result)
        w.start.click()
        self.wait(lambda: not w.job)
        self.assertNotEqual(w.result, first)
        self.assertIn("&HFF000000", w.result.with_suffix(".ass").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
