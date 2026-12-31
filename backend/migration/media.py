"""独立的提取进程与流复制封装。所有工作文件先写在临时目录里。"""
import errno
import multiprocessing
import os
from pathlib import Path
from queue import Empty
import re
import shutil
import subprocess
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


def _ocr_process(messages, stop, source, output, language, area, mode, collect_boxes, profile):
    if profile:
        messages.put((LOG, profile.summary()))
        try:
            profile.configure_worker()
        except OSError as exc:
            messages.put((LOG, f"系统未允许调整后台优先级，仍使用线程限制 · {exc}"))
    from backend.config import config
    from backend.bean.subtitle_area import SubtitleArea
    from backend.main import SubtitleExtractor
    from backend.tools.process_manager import ProcessManager

    manager = ProcessManager.instance()

    def cancel():
        stop.wait()
        manager.terminate_all()
        os._exit(1)

    threading.Thread(target=cancel, daemon=True).start()
    try:
        config.language.value = language
        if collect_boxes:
            from backend.tools.constant import SubtitleArea as FrameArea
            config.subtitleArea.value = FrameArea.UNKNOWN
        if mode:
            config.mode.value = mode
        config.generateTxt.value = False  # 在发布最终结果时统一生成
        workspace = output.parent
        if config.debugNoDeleteCache.value or config.debugOcrLoss.value:
            from backend.branding import APP_ID
            debug = Path.home() / "Library/Caches" / APP_ID / "OCR"
            debug.mkdir(parents=True, exist_ok=True)
            workspace = Path(tempfile.mkdtemp(prefix="run-", dir=debug))
            messages.put((LOG, f"OCR 调试目录 · {workspace}"))
        engine = SubtitleExtractor(str(source), work_dir=workspace, profile=profile)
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
        engine.run()
    except Exception as exc:
        messages.put(str(exc) or type(exc).__name__)
    finally:
        manager.terminate_all()


def extract(source, output, language, area, prefer_text, report, check, *, preserve_ass=False,
            mode=None, collect_boxes=False, profile=None):
    if prefer_text:
        tracks = _tracks(source, check)
        for idx, (kind, codec) in enumerate(tracks):
            if kind == "Subtitle" and codec in TEXT_TRACKS:
                report(-1, "正在读取内封文本字幕")
                copy_ass = preserve_ass and codec == "ass"
                if copy_ass:
                    output = output.with_suffix(".ass")
                _run(["-i", source, "-map", f"0:{idx}", "-c:s", "copy" if copy_ass else "srt", output], check)
                read_subtitle(output)
                return output
    if not area:
        raise ValueError("请在 A 视频上画出提取框。")
    report(-1, "正在启动 OCR")
    ctx = multiprocessing.get_context("spawn")
    queue, stop = ctx.Queue(), ctx.Event()
    proc = ctx.Process(target=_ocr_process, args=(queue, stop, source, output, language, area, mode,
                                                 collect_boxes, profile or current_profile()))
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
                report(*value)
            else:
                report(value, "正在识别画面字幕")
        proc.join()
        if proc.exitcode:
            raise ValueError(f"OCR 异常退出（{proc.exitcode}）")
        if not collect_boxes:
            read_srt(output)
    finally:
        if proc.is_alive():
            stop.set()
            proc.join(timeout=4)
            if proc.is_alive():
                proc.kill()
                proc.join()
        queue.close()
    return output


def text_copy(subtitle, enabled):
    if not enabled:
        return None
    cues = read_subtitle(subtitle)
    path = subtitle.parent/"transcript.txt"
    path.write_text("".join(cue.text+"\n" for cue in cues if cue.text.strip()), encoding="utf-8")
    return path


def publish(temp, destination, sidecar=None, styled=None, text=None):
    """优先用硬链接发布。外接盘或不支持硬链接的文件系统用排他创建。"""
    for i in range(10000):
        suffix = f" ({i})" if i else ""
        path = destination.with_name(destination.stem+suffix+destination.suffix)
        files = [(src, path.with_suffix(ext)) for src, ext in
                 ((sidecar, ".srt"), (styled, ".ass"), (text, ".txt")) if src]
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


def mux(target, subtitle, output, duration, language, default, keep, report, check,
        *, style=None, keep_ass=False, keep_txt=False, bilingual=None):
    ext = output.suffix[1:].lower()
    if ext not in CODECS:
        raise ValueError("当前容器不支持新增软字幕，请手动选择 MKV 或 MP4。")
    doc = AssDocument(subtitle) if subtitle.suffix.lower() == ".ass" else None
    if bilingual and not doc:
        raise ValueError("缺少双语区域信息，请重新提取字幕。")
    subs = doc.cues if doc else read_srt(subtitle)
    if any(sub.end.ordinal > duration for sub in subs):
        raise ValueError("字幕超出目标视频范围，请先校时。")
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

        temp = folder/("result."+ext)
        args = ["-progress", "pipe:1", "-i", target]
        for path, *_ in inputs:
            args.extend(["-i", path])
        args.extend(["-map", "0", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy"])
        for i, (_, code, _, appearance) in enumerate(inputs):
            stream = index+i
            args.extend(["-map", f"{i+1}:s:0", f"-c:s:{stream}", codec, f"-metadata:s:s:{stream}",
                         "language="+LANGUAGES.get(code, "und"), f"-disposition:s:{stream}",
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
        for i, (_, _, expected, _) in enumerate(inputs):
            recovered = folder/(f"verify-{i}.ass" if copy_ass else f"verify-{i}.srt")
            _run(["-i", temp, "-map", f"0:s:{index+i}", "-c:s", "copy" if copy_ass else "srt", recovered], check)
            actual = read_subtitle(recovered)
            if len(actual) != len(expected) or any(
                abs(a.start.ordinal-b.start.ordinal) > 100 or abs(a.end.ordinal-b.end.ordinal) > 100
                for a, b in zip(actual, expected)
            ):
                raise ValueError("回读字幕条数或时间码不一致，请检查重叠字幕或更换容器。")
        check()
        return publish(temp, output, normalized if keep else None, styled if keep_ass else None,
                       text_copy(normalized, keep_txt))
