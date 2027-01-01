"""独立的提取进程与流复制封装。所有工作文件先写在临时目录里。"""
import errno
from dataclasses import dataclass
import multiprocessing
import os
from pathlib import Path
from queue import Empty
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

import imageio_ffmpeg

from .ass import AssDocument
from .bilingual import UPPER, LOWER, tracks_from_ass
from .performance import current_profile
from .timeline import read_srt, read_subtitle
from .style import SubtitleStyle, write_ass


CODECS = {"mp4": "mov_text", "mov": "mov_text", "m4v": "mov_text",
          "mkv": "srt", "webm": "webvtt"}
LANGUAGES = {"ch": "zho", "chinese_cht": "zho", "en": "eng", "japan": "jpn",
             "korean": "kor", "ar": "ara", "french": "fra", "german": "deu",
             "ru": "rus", "es": "spa", "pt": "por", "it": "ita"}
TEXT_TRACKS = {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text"}


class OutputAccessError(PermissionError):
    """输出目录未授权，保留等待任务供用户修改或重试。"""


def check_output_directory(folder, report, check, *, video=False):
    """在执行线程提前验证实际输出目录，不在启动、浏览队列或预览时访问。"""
    if sys.platform != "darwin":
        return
    check()
    report(-1, "正在检查输出目录，如 macOS 询问，请确认文件夹访问权限")
    try:
        if video:
            # 封装需在输出目录创建、回读并清理工作目录。只打开目录，不枚举其他文件。
            # 新建的文件可能被 macOS 单独放行，不能仅凭其可读就断定目录已获授权。
            os.close(os.open(folder, os.O_RDONLY | os.O_DIRECTORY))
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".vse-check-") as probe:
            probe.write(b"1")
            probe.flush()
            with open(probe.name, "rb") as saved:
                if saved.read(1) != b"1":
                    raise OSError("临时文件回读失败")
    except PermissionError as exc:
        raise OutputAccessError(
            f"无法读写输出目录「{folder}」。请重新选择输出目录，或在「系统设置 → 隐私与安全性 → 文件与文件夹」中允许字幕工坊访问后重试。"
        ) from exc
    except OSError as exc:
        raise OSError(f"输出目录不可用「{folder}」· {exc.strerror or exc}") from exc
    check()


@dataclass(frozen=True)
class SubtitleTrack:
    index: int  # FFmpeg 的绝对流号，包含前面的音视频、附件及图片字幕。
    codec: str
    language: str
    title: str

    @property
    def label(self):
        language = {"zho": "中文", "chi": "中文", "zh": "中文", "jpn": "日语", "eng": "英语",
                    "kor": "韩语", "fra": "法语", "deu": "德语", "und": "语言未知"}.get(
                        self.language, self.language)
        codec = {"subrip": "SRT", "mov_text": "MOV_TEXT"}.get(self.codec, self.codec.upper())
        return " · ".join(filter(None, (f"#{self.index}", language, self.title, codec)))


def parse_subtitles(log):
    """读取输入文件的真实流号。图形轨不能直接校时，仍计入检测结果。"""
    tracks, images = [], 0
    blocks = re.split(r"(?m)^\s*Stream #0:", log.split("Output #", 1)[0])
    for block in blocks[1:]:
        match = re.match(r"(\d+)(?:\[[^]]+\])?(?:\(([^)]*)\))?:\s*Subtitle:\s*(\w+)", block)
        if not match:
            continue
        index, lang, codec = match.groups()
        if codec not in TEXT_TRACKS:
            images += 1
            continue
        title = re.search(r"(?im)^\s*title\s*:[ \t]*(.*)$", block)
        if not title:
            title = re.search(r"(?im)^\s*handler_name\s*:[ \t]*(.*)$", block)
        name = title[1].strip() if title else ""
        tracks.append(SubtitleTrack(int(index), codec, (lang or "und").lower(),
                                    "" if name in ("SubtitleHandler", "Subtitle Handler") else name))
    return tuple(tracks), images


def files(value):
    return value if isinstance(value, tuple) else (value,)


def one_or_many(paths):
    return paths[0] if len(paths) == 1 else tuple(paths)


def _extract_tracks(source, output, tracks, preserve_ass, report, check):
    report(-1, f"正在读取 {len(tracks)} 条内封字幕")
    args, paths = ["-i", source], []
    for i, track in enumerate(tracks):
        copy = preserve_ass and track.codec == "ass"
        path = output if i == 0 else output.with_name(f"{output.stem}-{i+1}.srt")
        path = path.with_suffix(".ass" if copy else ".srt")
        args.extend(["-map", f"0:{track.index}", "-c:s", "copy" if copy else "srt", path])
        paths.append(path)
    _run(args, check)
    for path in paths:
        read_subtitle(path)
    return one_or_many(paths)


def _run(args, check, probe=False, progress=None):
    check()
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-nostats",
           "-loglevel", "info" if probe else "error", *map(str, args)]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            while True:
                check()
                try:
                    _, stderr = proc.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired as exc:
                    if progress and exc.output:
                        values = re.findall(rb"out_time_us=(\d+)", exc.output)
                        if values:
                            progress(int(values[-1]) // 1000)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    log = stderr.decode("utf-8", "replace")
    if proc.returncode and not probe:
        raise ValueError("FFmpeg 处理失败，请检查输出格式和原有轨道。\n" + log[-650:])
    return log


def _probe(path, check):
    # 应用自带 ffmpeg，但不要求用户另装 ffprobe。
    info = _run(["-i", path], check, probe=True)
    streams = re.findall(r"^\s*Stream #0:\d+(?:\[[^\]]+\])?(?:\([^)]*\))?: (\w+): (\w+)",
                         info, re.MULTILINE)
    if not any(kind == "Video" for kind, _ in streams):
        raise ValueError(f"无法读取视频流 · {path.name}")
    dimensions = re.search(r"Stream #0:[^\n]+Video:[^\n]*?\b([1-9][0-9]*)x([1-9][0-9]*)\b", info)
    size = tuple(map(int, dimensions.groups())) if dimensions else (1920, 1080)
    return streams, size


def _tracks(path, check):
    return _probe(path, check)[0]


# Negative report codes keep verbose logs and preview frames out of the progress indicator.
LOG, PREVIEW = -2, -3
_RETRY_DECODER = -4


def _isolate_ocr(group):
    # 只在独立提取进程中创建会话。OCR 和字幕定位继承它，主应用和其他任务不在组内。
    os.setsid()
    group.value = os.getpid()
    parent = multiprocessing.parent_process()

    def watch_parent():
        # 主应用异常退出时不会执行 Qt 的 aboutToQuit。
        parent.join()
        os.killpg(os.getpid(), signal.SIGKILL)

    threading.Thread(target=watch_parent, daemon=True).start()


def _finish_ocr(proc, stop, group, timeout=4):
    cancelling = proc.is_alive()
    if cancelling:
        stop.set()
        proc.join(timeout=timeout)
    # 提取进程可能已退出，仍有孙进程在等待帧或持有资源跟踪管道。
    if group is not None and group.value == proc.pid and (cancelling or proc.exitcode != 0):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.is_alive():
        proc.kill()
    proc.join()
    proc.close()


def _ocr_process(messages, stop, group, shared_decode, source, output, language, area, mode,
                 collect_boxes, profile, ocr_engine, languages):
    if group is not None:
        _isolate_ocr(group)
    if profile:
        summary = (f"{profile.label} · 字幕定位 {profile.finder} 线程 · Apple Vision 系统调度"
                   if ocr_engine == "vision" else profile.summary())
        messages.put((LOG, summary))
        try:
            profile.configure_worker()
        except OSError as exc:
            messages.put((LOG, f"系统未允许调整后台优先级，仍使用线程限制 · {exc}"))
    from backend.config import config
    from backend.bean.subtitle_area import SubtitleArea
    from backend.main import SubtitleExtractor
    from backend.tools.process_manager import ProcessManager
    from backend.tools.mac_video import RetryWithOriginalDecoder
    from backend.tools.constant import VideoSubFinderDecoder

    manager = ProcessManager.instance()
    cleanup_lock = threading.Lock()

    def cleanup():
        # 停止字幕定位也会让 engine.run() 返回。避免两个线程同时回收同一个子进程。
        with cleanup_lock:
            manager.terminate_all()

    def cancel():
        stop.wait()
        cleanup()
        # macOS 先让工作进程正常返回，释放队列信号量。卡住时由上层回收整个组。
        if group is None:
            os._exit(1)

    threading.Thread(target=cancel, daemon=True).start()
    try:
        if ocr_engine == "vision":
            # 先校验系统支持，避免发现语言不可用后仍扫描完整视频。
            from backend.tools.vision_ocr import VisionRecogniser
            VisionRecogniser(languages, None)
        config.language.value = language
        # 迁移任务始终使用任务选框，不受旧提取页的全局区域或调试开关影响。
        from backend.tools.constant import SubtitleArea as FrameArea
        config.subtitleArea.value = FrameArea.UNKNOWN
        config.debugOcrLoss.value = False
        config.debugNoDeleteCache.value = False
        config.deleteEmptyTimeStamp.value = True
        if mode:
            config.mode.value = mode
        config.generateTxt.value = False  # 在发布最终结果时统一生成
        workspace = output.parent
        engine = SubtitleExtractor(str(source), work_dir=workspace, profile=profile, grouped=group is not None,
                                   ocr_engine=ocr_engine, languages=languages)
        engine.shared_decode = (shared_decode and config.hardwareAcceleration.value
                                and config.videoSubFinderDecoder.value == VideoSubFinderDecoder.OPENCV)
        engine.collect_boxes = collect_boxes
        engine.loss_dir = str(workspace/"loss")
        engine.preview_frame = lambda data: messages.put((PREVIEW, data))
        engine.append_output = lambda *args: messages.put((LOG, " ".join(map(str, args))))
        h, w = engine.frame_height, engine.frame_width
        ymin, ymax, xmin, xmax = area
        engine.sub_area = SubtitleArea(round(h*ymin), round(h*ymax), round(w*xmin), round(w*xmax))
        engine.subtitle_output_path = str(output)
        last = -1

        def progress(ocr, frames, total, done, post):
            nonlocal last
            value = min(99, int(.9*ocr+.05*frames+.05*post))
            if value > last:
                messages.put(value)
                last = value

        engine.add_progress_listener(progress)
        if not stop.is_set():
            engine.run()
    except RetryWithOriginalDecoder as exc:
        if not stop.is_set():
            messages.put((_RETRY_DECODER, str(exc)))
    except Exception as exc:
        messages.put(str(exc) or type(exc).__name__)
    finally:
        if stop.is_set():
            messages.cancel_join_thread()
        cleanup()


def extract(source, output, language, area, prefer_text, report, check, *, preserve_ass=False,
            mode=None, collect_boxes=False, profile=None, ocr_engine="paddle", languages=(), tracks=()):
    if tracks or prefer_text:
        # 兼容旧队列的「优先内封」设置。新任务只使用明确选中的轨道。
        available, _ = parse_subtitles(_run(["-i", source], check, probe=True))
        if any(track not in available for track in tracks):
            raise ValueError("原视频的字幕轨道已变化，请编辑任务重新选择。")
        if available:
            return _extract_tracks(source, output, tracks or available[:1], preserve_ass, report, check)
    if not area:
        raise ValueError("请在 A 视频上画出提取框。")
    from backend.tools.ocr_common import ENGINES
    if ocr_engine not in ENGINES:
        raise ValueError("未知的 OCR 引擎。")
    report(-1, "正在启动 "+ENGINES[ocr_engine])
    args = (source, output, language, area, mode, collect_boxes, profile or current_profile(),
            ocr_engine, languages or (language,))
    reason = _run_ocr(args, report, check, shared_decode=sys.platform == "darwin")
    if reason is not None:
        # 已发给 OCR 的帧不能与重试混用。先回收整组，再用全新的临时目录和识别队列。
        check()
        report(LOG, f"VideoToolbox 未通过校验，改用原视频重新提取 · {reason}")
        _run_ocr(args, report, check, shared_decode=False)
    if not collect_boxes:
        read_srt(output)
    return output


def _run_ocr(args, report, check, *, shared_decode):
    ctx = multiprocessing.get_context("spawn")
    queue, stop = ctx.Queue(), ctx.Event()
    group = ctx.RawValue("i", 0) if sys.platform == "darwin" else None
    proc = ctx.Process(target=_ocr_process, args=(queue, stop, group, shared_decode, *args))
    proc.start()
    try:
        while True:
            check()
            try:
                value = queue.get(timeout=.15)
            except Empty:
                if not proc.is_alive():
                    break
                continue
            if isinstance(value, str):
                raise ValueError(value)
            if isinstance(value, tuple):
                if value[0] == _RETRY_DECODER:
                    if not shared_decode:
                        raise ValueError(value[1])
                    return value[1]
                report(*value)
            else:
                report(value, "正在识别画面字幕")
        proc.join()
        if proc.exitcode:
            raise ValueError(f"OCR 异常退出（{proc.exitcode}）")
    finally:
        _finish_ocr(proc, stop, group)
        queue.close()


def text_copy(subtitle, enabled):
    if not enabled:
        return None
    cues = read_subtitle(subtitle)
    # 分步重试时，已发布的文本副本可能仍是临时文件的硬链接。
    with tempfile.NamedTemporaryFile(mode="w", dir=subtitle.parent, suffix=".txt",
                                     encoding="utf-8", delete=False) as output:
        output.writelines(cue.text+"\n" for cue in cues if cue.text.strip())
    return Path(output.name)


def publish_subtitles(subtitles, destination, keep_txt):
    paths = files(subtitles)
    extras = []
    for i, path in enumerate(paths):
        prefix = f".track{i+1}" if i else ""
        if i:
            extras.append((path, prefix + path.suffix))
        if keep_txt:
            extras.append((text_copy(path, True), prefix + ".txt"))
    first = publish(paths[0], destination, extras=extras)
    return one_or_many([first] + [first.with_suffix(f".track{i+1}" + path.suffix)
                                  for i, path in enumerate(paths) if i])


def publish(temp, destination, sidecar=None, styled=None, text=None, *, extras=()):
    """优先用硬链接发布。外接盘或不支持硬链接的文件系统用排他创建。"""
    for i in range(10000):
        suffix = f" ({i})" if i else ""
        path = destination.with_name(destination.stem+suffix+destination.suffix)
        files = [(src, path.with_suffix(ext)) for src, ext in
                 ((sidecar, ".srt"), (styled, ".ass"), (text, ".txt")) if src]
        files.extend((src, path.with_suffix(ext)) for src, ext in extras)
        files.append((temp, path))
        if any(dst.exists() for _, dst in files):
            continue
        created = []
        try:
            for src, dst in files:
                try:
                    os.link(src, dst)
                except OSError as exc:
                    if exc.errno not in (errno.EXDEV, errno.ENOTSUP, errno.EPERM):
                        raise
                    with open(src, "rb") as source, open(dst, "xb") as output:
                        created.append(dst)
                        shutil.copyfileobj(source, output)
                else:
                    created.append(dst)
            return path
        except OSError as exc:
            for new in created:
                new.unlink(missing_ok=True)
            if not isinstance(exc, FileExistsError):
                raise
    raise ValueError("同名文件过多，请更换输出目录。")


def _prepare_inputs(subtitle, folder, ext, duration, language, style, keep, keep_ass, bilingual, width, height):
    doc = AssDocument(subtitle) if subtitle.suffix.lower() == ".ass" else None
    if bilingual and not doc:
        raise ValueError("缺少双语区域信息，请重新提取字幕。")
    subs = doc.cues if doc else read_srt(subtitle)
    if any(sub.end.ordinal > duration for sub in subs):
        raise ValueError("字幕超出目标视频范围，请先校时。")
    normalized = folder/"captions.srt"
    styled = folder/"captions.ass"
    if doc:
        if bilingual:
            tracks = tracks_from_ass(doc)
            if not tracks:
                raise ValueError("字幕缺少双语区域信息，请重新提取。")
            bilingual.write(styled, tracks, style, (width, height))
            language = bilingual.language(language)
        else:
            doc.save(styled)
        # SRT 无法表示矢量绘图。仅将有文字的事件写入纯文本副本。
        plain = doc.text_cues(regions=bool(bilingual))
        if not plain and (keep or ext != "mkv"):
            raise ValueError("此 ASS 只有图形，请选择 MKV 并关闭另存 SRT。")
        plain.save(str(normalized), encoding="utf-8")
        if ext != "mkv":
            subs = plain
    else:
        subs.save(str(normalized), encoding="utf-8")
        if keep_ass or (style and ext != "webm"):
            write_ass(styled, subs, style or SubtitleStyle(), width, height)
    copy_ass = ext == "mkv" and bool(doc or style)
    caption_input = styled if copy_ass or (not doc and style and ext != "webm") else normalized
    codec = "copy" if copy_ass else CODECS[ext]
    # 每条新轨单独指定语言、默认标记并回读验证；原片音视频只复制一次。
    inputs = [(caption_input, language, subs, style if not doc else None)]
    if bilingual and bilingual.mode != "both":
        inputs = []
        for name, code, appearance in ((UPPER, language, style),
                                        (LOWER, bilingual.lower_language, bilingual.lower_style)):
            if (bilingual.mode == "upper" and name == LOWER) or (bilingual.mode == "lower" and name == UPPER):
                continue
            if not tracks.get(name):
                raise ValueError("校时后缺少所选区域的字幕，请检查删减范围。")
            path = folder/(name + (".srt" if ext == "webm" else ".ass"))
            if ext == "webm":
                tracks[name].save(str(path), encoding="utf-8")
            else:
                write_ass(path, tracks[name], appearance, width, height)
            inputs.append((path, code, tracks[name], appearance))

    return inputs, codec, normalized, styled


def mux(target, subtitle, output, duration, language, default, keep, report, check,
        *, style=None, keep_ass=False, keep_txt=False, bilingual=None, embedded=()):
    ext = output.suffix[1:].lower()
    if ext not in CODECS:
        raise ValueError("当前容器不支持新增软字幕，请手动选择 MKV 或 MP4。")
    sources = files(subtitle)
    if (embedded or len(sources) > 1) and len(embedded) != len(sources):
        raise ValueError("字幕文件与所选轨道数量不一致，请重新提取。")
    if shutil.disk_usage(output.parent).free < target.stat().st_size:
        raise ValueError("输出目录剩余空间不足。")
    streams, (width, height) = _probe(target, check)
    for kind, codec in streams:
        if kind == "Subtitle" and codec in TEXT_TRACKS:
            allowed = {"mov_text": {"mov_text"}, "srt": TEXT_TRACKS-{"mov_text"}, "webvtt": {"webvtt"}}
            if codec not in allowed[CODECS[ext]]:
                raise ValueError(f"无法直接把 B 的 {codec} 字幕轨复制到 {ext.upper()}，请保留原格式。")
    index = sum(kind == "Subtitle" for kind, codec in streams)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".vse-") as folder:
        folder = Path(folder)
        inputs, extras = [], []
        for i, source in enumerate(sources):
            check()
            work = folder / str(i)
            work.mkdir()
            prepared, codec, normalized, styled = _prepare_inputs(
                source, work, ext, duration, language, style, keep, keep_ass, bilingual, width, height)
            inputs.extend((*item, codec) for item in prepared)
            prefix = f".track{i+1}" if i else ""
            for src, suffix in ((normalized if keep else None, ".srt"), (styled if keep_ass else None, ".ass"),
                                (text_copy(normalized, keep_txt), ".txt")):
                if src:
                    extras.append((src, prefix + suffix))

        temp = folder/("result."+ext)
        args = ["-progress", "pipe:1", "-i", target]
        for path, *_ in inputs:
            args.extend(["-i", path])
        args.extend(["-map", "0", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy"])
        for i, (_, code, _, appearance, codec) in enumerate(inputs):
            stream = index+i
            tag = LANGUAGES.get(code, "und")
            if embedded:
                track = embedded[i]
                tag = track.language if re.fullmatch("[a-z]{3}", track.language) else LANGUAGES.get(track.language, "und")
                if track.title:
                    field = "handler_name" if ext in ("mp4", "mov", "m4v") else "title"
                    args.extend([f"-metadata:s:s:{stream}", field+"="+track.title])
            args.extend(["-map", f"{i+1}:s:0", f"-c:s:{stream}", codec, f"-metadata:s:s:{stream}",
                         "language="+tag, f"-disposition:s:{stream}",
                         "default" if default and i == 0 else "0"])
            if appearance and codec == "mov_text":
                args.extend([f"-height:s:{stream}", str(min(height, 255*1080//appearance.size))])
        if default:
            for i in range(index):
                args.extend([f"-disposition:s:{i}", "-default"])
        if ext == "m4v":
            args.extend(["-f", "mp4"])
        _run([*args, temp], check, progress=lambda ms: report(min(99, int(100*ms/duration)), "正在复制音画并写入字幕"))
        report(99, "正在回读音视频流和字幕时间码")
        result = _tracks(temp, check)
        for kind in {kind for kind, _ in streams} | {"Subtitle"}:
            before = [c for k, c in streams if k == kind]
            after = [c for k, c in result if k == kind]
            if (len(after) != len(before)+(len(inputs) if kind == "Subtitle" else 0) or after[:len(before)] != before):
                raise ValueError("输出流与原片不一致，已停止导出。")
        for i, (_, _, expected, _, codec) in enumerate(inputs):
            copy_ass = codec == "copy"
            recovered = folder/(f"verify-{i}.ass" if copy_ass else f"verify-{i}.srt")
            _run(["-i", temp, "-map", f"0:s:{index+i}", "-c:s", "copy" if copy_ass else "srt", recovered], check)
            actual = read_subtitle(recovered)
            if len(actual) != len(expected) or any(
                abs(a.start.ordinal-b.start.ordinal) > 100 or abs(a.end.ordinal-b.end.ordinal) > 100
                for a, b in zip(actual, expected)
            ):
                raise ValueError("回读字幕条数或时间码不一致，请检查重叠字幕或更换容器。")
        check()
        return publish(temp, output, extras=extras)
