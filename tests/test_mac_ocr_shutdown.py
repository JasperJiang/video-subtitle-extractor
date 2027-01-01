"""真实进程测试。用独占管道模拟一直等待画面的 OCR 子进程。"""
import multiprocessing
import os
import subprocess
import sys
import time
import unittest

from backend.migration.media import _finish_ocr, _isolate_ocr


def stalled_worker(group, writer, early_exit):
    _isolate_ocr(group)
    # 只有孙进程继续持有写端。它退出时，测试端才能读到 EOF。
    code = """
import multiprocessing.connection, os, sys, time
pipe = multiprocessing.connection.Connection(int(sys.argv[1]))
pipe.send(os.getpgrp())
time.sleep(20)
"""
    subprocess.Popen([sys.executable, "-I", "-c", code, str(writer.fileno())],
                     pass_fds=(writer.fileno(),))
    writer.close()
    if early_exit:
        os._exit(1)
    time.sleep(20)


def simulated_app(writer, quit_reader):
    ctx = multiprocessing.get_context("spawn")
    worker = ctx.Process(target=stalled_worker, args=(ctx.RawValue("i", 0), writer, False))
    worker.start()
    writer.close()
    quit_reader.recv()
    os._exit(1)


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class OcrShutdownTest(unittest.TestCase):
    def setUp(self):
        self.ctx = multiprocessing.get_context("spawn")

    def pipe(self):
        return tuple(self.enterContext(end) for end in self.ctx.Pipe(duplex=False))

    def assert_closed(self, reader):
        self.assertTrue(reader.poll(4), "仍有进程持有写端")
        with self.assertRaises(EOFError):
            reader.recv()

    def test_cancel_cleans_descendants_after_timeout_or_early_exit(self):
        for early_exit in (False, True):
            with self.subTest(early_exit=early_exit):
                group = self.ctx.RawValue("i", 0)
                reader, writer = self.pipe()
                stop = self.ctx.Event()
                proc = self.ctx.Process(target=stalled_worker, args=(group, writer, early_exit))
                proc.start()
                writer.close()
                try:
                    self.assertTrue(reader.poll(10))
                    self.assertEqual(reader.recv(), proc.pid)
                    self.assertNotEqual(group.value, os.getpgrp())
                    if early_exit:
                        proc.join(3)
                        self.assertEqual(proc.exitcode, 1)
                finally:
                    _finish_ocr(proc, stop, group, timeout=.1)
                self.assert_closed(reader)

    def test_app_disappears_without_qt_shutdown(self):
        reader, writer = self.pipe()
        quit_reader, quit_writer = self.pipe()
        app = self.ctx.Process(target=simulated_app, args=(writer, quit_reader))
        app.start()
        writer.close()
        try:
            self.assertTrue(reader.poll(10))
            self.assertNotEqual(reader.recv(), os.getpgrp())
            quit_writer.send(True)
            app.join(3)
            self.assertEqual(app.exitcode, 1)
            self.assert_closed(reader)
        finally:
            if app.is_alive():
                app.kill()
                app.join()
            app.close()
