"""小样对比。仅处理用户选择的 A 画面范围，不启动字幕定位或写入队列。"""
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace


@dataclass(frozen=True)
class Preview:
    source: Path
    position: int
    duration: int
    area: tuple
    languages: tuple
    drop_score: float
    deviation: float


def positions(position, duration):
    last = max(0, duration-100)
    result = [min(max(position, 0), last)]
    for fraction in (.16, .5, .84):
        ms = min(round(fraction*duration), last)
        if all(abs(ms-old) >= min(750, max(100, duration//8)) for old in result):
            result.append(ms)
    return result


def samples(spec, send):
    import cv2
    from backend.bean.subtitle_area import SubtitleArea

    video = cv2.VideoCapture(str(spec.source))
    frames = []
    try:
        for ms in positions(spec.position, spec.duration):
            video.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, frame = video.read()
            if not ok:
                if not frames:
                    raise ValueError("当前帧读取失败，请在 A 视频中换一个位置再试。")
                continue
            h, w = frame.shape[:2]
            y1, y2, x1, x2 = (round(a*b) for a, b in zip(spec.area, (h, h, w, w)))
            if x2 <= x1 or y2 <= y1:
                raise ValueError("请重新选择字幕范围。")
            area = SubtitleArea(y1, y2, x1, x2)
            region = frame[y1:y2, x1:x2]
            scale = min(1, 1440/(x2-x1), 520/(y2-y1))
            if scale < 1:
                region = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            ok, jpg = cv2.imencode(".jpg", region, [cv2.IMWRITE_JPEG_QUALITY, 94])
            if not ok:
                raise ValueError("无法生成预览图。")
            send(("sample", ms, jpg.tobytes()))
            frames.append(frame)
    finally:
        video.release()
    if not frames:
        raise ValueError("未能读取 A 视频画面，请检查文件或更换预览位置。")
    return frames, area


def recognize(method, spec, frames, area, profile, send):
    from backend.config import config
    from backend.tools.hardware_accelerator import HardwareAccelerator
    from backend.tools.ocr_common import make_recogniser
    from backend.tools.subtitle_ocr import extract_subtitles
    from .bilingual import parse_boxes, recognition_passes, split_tracks, text_rows, UPPER, LOWER

    engine = "vision" if method == "vision" else "paddle"
    dual = len(spec.languages) > 1
    scans = []
    for codes in recognition_passes(spec.languages, engine):
        # 这里是预览专用子进程，只改变内存中的模型参数。
        config.language.value = codes[0]
        if engine == "paddle":
            config.mode.value = method
        accelerator = HardwareAccelerator() if engine == "vision" else HardwareAccelerator.instance()
        accelerator.set_enabled(config.hardwareAcceleration.value)
        reader = make_recogniser(engine, codes, area, profile, accelerator)
        opts = SimpleNamespace(REC_CHAR_TYPE=codes[0], LANGUAGES=codes, DEBUG_OCR_LOSS=False,
                               SUB_AREA_DEVIATION_RATE=float("inf") if dual else spec.deviation,
                               DROP_SCORE=None if engine == "vision" else spec.drop_score)
        scan = []
        for i, frame in enumerate(frames):
            send(("progress", method, i))
            raw = []
            extract_subtitles({"i": i}, reader, frame, raw, area, opts, None, None, None)
            boxes = parse_boxes(raw, area).get(i, [])
            # 各抽样点并非连续字幕，避免去重时把不同画面合并。
            scan.append((2000*i, 2000*i+1000, boxes))
        scans.append(scan)
        del reader

    if not dual:
        return ["\n".join(r.texts[0] for r in text_rows(boxes)) for _, _, boxes in scans[0]]
    if not any(boxes for scan in scans for _, _, boxes in scan):
        return [""] * len(frames)
    tracks = split_tracks(scans, spec.languages, "both", lambda: None)
    lines = [[] for _ in frames]
    for key, title in ((UPPER, "上方"), (LOWER, "下方")):
        for cue in tracks.get(key, []):
            lines[cue.start.ordinal//2000].append(title+" · "+cue.text)
    return ["\n".join(group) for group in lines]


def preview_worker(pipe, spec, methods):
    """按顺序识别，避免多个模型争用资源。预览随窗口关闭独立终止。"""
    from .performance import PROFILES
    profile = PROFILES["eco"]
    try:
        try:
            profile.configure_worker()
        except OSError:
            pass
        frames, area = samples(spec, pipe.send)
        for method in methods:
            try:
                values = recognize(method, spec, frames, area, profile, pipe.send)
                pipe.send(("result", method, values))
            except Exception as exc:
                pipe.send(("error", method, str(exc) or type(exc).__name__))
    except Exception as exc:
        pipe.send(("failure", str(exc) or type(exc).__name__))
    finally:
        pipe.close()
