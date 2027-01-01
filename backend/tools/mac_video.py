"""给 macOS 字幕定位和 OCR 共用一条未压缩的 VideoToolbox 解码流。"""
from contextlib import contextmanager
from fractions import Fraction
import math
from pathlib import Path
from struct import pack
import subprocess
import threading

import cv2
import imageio_ffmpeg
import numpy as np
import pysrt

from backend.tools.process_manager import ProcessManager


class RetryWithOriginalDecoder(Exception):
    """本轮结果不可提交，需在新的工作进程从原视频重新提取。"""


def supported(cap):
    """只接受 OpenCV 能确认的普通 8 位 4:2:0 视频，不转换 HDR、旋转或隔行素材。"""
    width, height = (int(cap.get(prop)) for prop in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
    return (cap.isOpened() and cap.getBackendName() == "FFMPEG"
            and int(cap.get(cv2.CAP_PROP_FOURCC)) in (cv2.VideoWriter_fourcc(*"h264"),
                                                      cv2.VideoWriter_fourcc(*"hevc"))
            and int(cap.get(cv2.CAP_PROP_CODEC_PIXEL_FORMAT)) == cv2.VideoWriter_fourcc(*"I420")
            and cap.get(cv2.CAP_PROP_ORIENTATION_META) == 0
            and 0 < width <= 4096 and 0 < height <= 4096 and not (width % 2 or height % 2)
            and 0 < cap.get(cv2.CAP_PROP_FPS) <= 120 and cap.get(cv2.CAP_PROP_FRAME_COUNT) > 0)


def decode_command(source, fps):
    # 显式要求硬件帧。时间戳不连续或隔行的帧不会通过 select，最终总数必须完全一致。
    filters = ("hwdownload,format=nv12,format=yuv420p,"
               f"select='lte(abs(t*{fps}-n),0.05)*not(interlace_type)'")
    return [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
            "-threads", "1", "-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld",
            "-noautorotate", "-i", source, "-map", "0:v:0", "-an", "-sn", "-dn",
            "-filter_threads", "1", "-vf", filters, "-fps_mode", "passthrough",
            "-f", "yuv4mpegpipe", "pipe:1"]


def read_frame(path, shape, *, consume=True):
    # 使用和原路径相同的 OpenCV/FFmpeg 色彩转换，保留整帧及字幕选区外的留白。
    try:
        cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
        try:
            ok, frame = cap.read()
            if ok and frame.shape[:2] == shape:
                return frame
        finally:
            cap.release()
    except cv2.error:
        pass
    finally:
        if consume:
            Path(path).unlink(missing_ok=True)
    return None


def finder_header(width, height, rate, count):
    """定位器用容器时长封闭末条字幕。用流式 AVI 声明准确帧数，像素仍是原始 I420。"""
    def chunk(tag, data):
        return tag + pack("<I", len(data)) + data

    size = width * height * 3 // 2
    main = pack("<14I", round(1e6 / float(rate)), 0, 0, 0, count, 0, 1, size, width, height, 0, 0, 0, 0)
    stream = pack("<4s4s10I4H", b"vids", b"I420", 0, 0, 0, rate.denominator, rate.numerator,
                  0, count, size, 0xffffffff, 0, 0, 0, width, height)
    bitmap = pack("<IiiHH4sI16x", 40, width, height, 1, 12, b"I420", size)
    streams = chunk(b"LIST", b"strl" + chunk(b"strh", stream) + chunk(b"strf", bitmap))
    header = chunk(b"LIST", b"hdrl" + chunk(b"avih", main) + streams)
    return b"RIFF\xff\xff\xff\xffAVI " + header + b"LIST\xff\xff\xff\xffmovi"


class FrameCache:
    """定位器延迟报告字幕起点。只保留最近的原始帧，跨进程同时最多交接三帧。"""
    def __init__(self, folder, header, width, height, fps, source, budget=192 * 1024**2):
        fields = header.split()
        if (not header.endswith(b"\n") or fields[:3] != [b"YUV4MPEG2", f"W{width}".encode(), f"H{height}".encode()]
                or b"Ip" not in fields or not any(x in (b"C420", b"C420jpeg", b"C420mpeg2") for x in fields)):
            raise RetryWithOriginalDecoder("硬解格式不可用")
        rate = next((f[1:] for f in fields if f.startswith(b"F")), b"")
        self.rate = Fraction(rate.decode().replace(":", "/"))
        if not math.isclose(float(self.rate), fps, rel_tol=1e-8):
            raise RetryWithOriginalDecoder("帧率不一致")
        self.header = header
        self.source = source
        self.next_check = 0
        self.shape = height, width
        self.size = width * height * 3 // 2
        self.limit = min(240, budget // self.size)
        self.fps = fps
        self.frames = {}
        self.slots = [Path(folder) / f"ocr-{i}.y4m" for i in range(3)]
        self.hits = self.requests = 0

    def store(self, index, data):
        self.frames[index] = data
        self.frames.pop(index - self.limit, None)

    def take(self, ms):
        self.requests += 1
        # OpenCV 按最近帧 seek；字幕时间轴仍沿用原有的向下取整编号。
        index = int(ms * self.fps / 1000 + .5)
        if abs(ms * self.fps / 1000 - index) > self.fps / 1000 + 1e-6:
            return None
        data = self.frames.pop(index, None)
        if data is None:
            return None
        for path in self.slots:
            try:
                with path.open("xb") as stream:
                    stream.write(self.header)
                    stream.write(b"FRAME\n")
                    stream.write(data)
            except FileExistsError:
                continue
            except OSError:
                return None
            if ms and self.hits >= self.next_check:
                self._verify(ms, path)
                self.next_check = self.hits + 128
            self.hits += 1
            return path, self.shape
        return None

    def _verify(self, ms, path):
        # 首帧可能是黑场。再对有字幕的帧定期抽查原路径的时间定位和色彩转换。
        original = cv2.VideoCapture(self.source)
        try:
            original.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, frame = original.read()
        finally:
            original.release()
        if not ok or not np.array_equal(frame, read_frame(path, self.shape, consume=False)):
            raise RetryWithOriginalDecoder("字幕画面与原视频不一致")


@contextmanager
def _child(command, **pipes):
    # 与 OCR 属于同一个专用进程组，用户取消时可立即中断管道的读写。
    manager = ProcessManager.instance()
    with subprocess.Popen(command, **pipes) as proc:
        key = manager.add_process(proc)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            manager.remove_process(key)


def stream_to_finder(engine, command, read_events):
    """连续送入原始画面，避免定位器保存有损 JPEG。硬解中断或帧数不符时丢弃本轮。"""
    try:
        _stream(engine, command, read_events)
    except (OSError, ValueError, ZeroDivisionError, cv2.error, pysrt.Error) as exc:
        raise RetryWithOriginalDecoder(str(exc)) from exc


def _stream(engine, command, read_events):
    fps, count = engine.fps, int(engine.frame_count)
    width, height = engine.frame_width, engine.frame_height
    cmd = list(command)
    cmd[cmd.index("-i") + 1] = "/dev/stdin"
    with _child(decode_command(engine.video_path, fps), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL) as decoder:
        source = decoder.stdout
        cache = FrameCache(engine.frame_output_dir, source.readline(1024), width, height, fps, engine.video_path)
        # 比较首帧原图，避免像素格式相同但硬解发生色彩或尺寸变化。
        if source.readline(64) != b"FRAME\n":
            raise RetryWithOriginalDecoder("缺少首帧")
        first = source.read(cache.size)
        sample = Path(engine.frame_output_dir) / "verify.y4m"
        sample.write_bytes(cache.header + b"FRAME\n" + first)
        if len(first) != cache.size or not np.array_equal(read_frame(sample, (height, width)), engine.reference_frame):
            raise RetryWithOriginalDecoder("首帧与原图不一致")
        engine.reference_frame = None
        errors = []

        def receive(pipe):
            try:
                read_events(pipe, cache)
            except Exception as exc:
                errors.append(exc)
            finally:
                pipe.close()

        with _child(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as finder:
            reader = threading.Thread(target=receive, args=(finder.stderr,), daemon=True)
            reader.start()
            engine.append_output("VideoToolbox 硬件解码 · 字幕定位和 OCR 共用原始画面")
            finder.stdin.write(finder_header(width, height, cache.rate, count))
            packet = b"00dc" + pack("<I", cache.size)
            # 内置 VSF 的 OpenCV 后端打开 AVI 时先读一帧再定位到 0。管道不能回退，
            # 单独提供这次探测用的首帧，随后从索引 0 发送完整序列。
            finder.stdin.write(packet)
            finder.stdin.write(first)
            for index in range(count):
                if errors:
                    raise RetryWithOriginalDecoder(str(errors[0]))
                if index and source.readline(64) != b"FRAME\n":
                    raise RetryWithOriginalDecoder("视频帧数或时间戳不一致")
                data = source.read(cache.size) if index else first
                if len(data) != cache.size:
                    raise RetryWithOriginalDecoder("画面不完整")
                cache.store(index, data)
                finder.stdin.write(packet)
                finder.stdin.write(data)
            finder.stdin.close()
            if source.read(1) or decoder.wait() or finder.wait():
                raise RetryWithOriginalDecoder("解码或字幕定位未完整结束")
            reader.join()
            if errors or not Path(engine.vsf_subtitle).is_file():
                raise RetryWithOriginalDecoder("字幕定位输出不完整")
            timeline = pysrt.open(str(engine.vsf_subtitle), error_handling=pysrt.ERROR_RAISE)
            if any(not 0 <= cue.start.ordinal < cue.end.ordinal <= count * 1000 / fps for cue in timeline):
                raise RetryWithOriginalDecoder("字幕时间超出视频范围")
            engine.append_output(f"共用原始画面 {cache.hits}/{cache.requests} 帧，未命中时直接读取原视频")
