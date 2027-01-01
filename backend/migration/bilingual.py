"""从同一画面区域内的 OCR 文字框自动恢复上下两组多行字幕。"""
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import json
import re

import pysrt

from .ass import AssDocument
from .performance import current_profile
from .style import SubtitleStyle, write_layers

MODES = {"both": "保留双语", "upper": "仅上方语言", "lower": "仅下方语言", "tracks": "独立双字幕轨"}
UPPER, LOWER = "VSE_Upper", "VSE_Lower"
DEFAULT_AREA = (.55, 1., 0., 1.)


def recognition_passes(languages, engine):
    """提取和预览共用同一组扫描。Vision 按语言优先级一次识别。"""
    codes = tuple(dict.fromkeys(languages))
    if engine == "vision":
        return [codes]
    if set(codes) <= {"ch", "chinese_cht", "japan", "en"}:
        # Paddle 的通用模型只需一次。英文模式会过滤汉字。
        return [(next((c for c in codes if c != "en"), "en"),)]
    return [(code,) for code in codes]


@dataclass(frozen=True)
class Bilingual:
    mode: str
    lower_language: str
    lower_style: SubtitleStyle

    def validate(self, area):
        if self.mode not in MODES:
            raise ValueError("未知的双语输出方式。")
        if len(area) != 4 or not (0 <= area[0] < area[1] <= 1 and 0 <= area[2] < area[3] <= 1):
            raise ValueError("请选择覆盖两种语言的字幕范围。")

    def extract(self, source, output, area, language, style, mode, report, check, *, ocr_engine="paddle"):
        from . import media
        self.validate(area)
        languages = language, self.lower_language
        passes = recognition_passes(languages, ocr_engine)
        scans = []
        profile = current_profile()
        with TemporaryDirectory(dir=output.parent) as work:
            for i, codes in enumerate(passes):
                code = codes[0]
                check()
                path = Path(work)/f"ocr-{i}.json"

                def progress(value, text):
                    if value in (media.LOG, media.PREVIEW):
                        report(value, text)
                    else:
                        pct = (100*i + value)//len(passes) if value >= 0 else -1
                        report(pct, f"双语 · {text}")

                media.extract(source, path, code, area, False, progress, check,
                              mode=mode, collect_boxes=True, profile=profile,
                              ocr_engine=ocr_engine, languages=codes)
                scans.append(json.loads(path.read_text(encoding="utf-8")))
            check()
            report(99, "正在按语言和排版整理多行字幕")
            tracks = split_tracks(scans, languages, self.mode, check)
            _, size = media._probe(source, check)
            self.write(output, tracks, style, size)
        return output

    def write(self, output, tracks, style, size):
        layers = []
        margins = {}
        if UPPER in tracks:
            layers.append((UPPER, tracks[UPPER], style, 54))
            # 每段只为空间上同时出现的下区对白留位置，避免一处多行影响整部片。
            lower = tracks.get(LOWER, ())
            j = 0
            for upper in tracks[UPPER]:
                while j < len(lower) and lower[j].end <= upper.start:
                    j += 1
                k, lines = j, 0
                while k < len(lower) and lower[k].start < upper.end:
                    lines = max(lines, len(lower[k].text.splitlines()))
                    k += 1
                if lines:
                    margins[upper.index] = 54+round(self.lower_style.size*1.3*lines)
        if LOWER in tracks:
            layers.append((LOWER, tracks[LOWER], self.lower_style, 54))
        write_layers(output, layers, *size, margins=margins)

    def language(self, upper_language):
        return self.lower_language if self.mode == "lower" else upper_language


def parse_boxes(lines, area):
    frames = {}
    for raw in lines:
        frame, box, text = raw.split("\t", 2)
        x1, x2, y1, y2 = map(int, re.findall(r"-?\d+", box))
        if (area.xmin <= (x1+x2)/2 <= area.xmax and area.ymin <= (y1+y2)/2 <= area.ymax
                and text.strip() and y2 > y1):
            frames.setdefault(int(frame), []).append((x1, y1, y2, text.strip()))
    return frames


def save_boxes(raw_path, timestamps, output, area, frame_no):
    """保留行的位置，等所有语言模型完成后再判断每条字幕的分界。"""
    frames = parse_boxes(Path(raw_path).read_text(encoding="utf-8").splitlines(), area)
    cues = [(s.start.ordinal, s.end.ordinal, frames.get(frame_no(s.start.ordinal), [])) for s in timestamps]
    Path(output).write_text(json.dumps(cues, ensure_ascii=False), encoding="utf-8")


@dataclass(frozen=True)
class Row:
    top: int
    bottom: int
    texts: tuple[str, str]

    @property
    def height(self):
        return self.bottom - self.top


def text_rows(boxes, second=None):
    """同一行可能被切成多段。多模型时按坐标配对，允许某个模型漏行。"""
    parts = [(x, y, b, word, i) for i, scan in enumerate((boxes, second or ()))
             for x, y, b, word in scan]
    groups = []
    for x, top, bottom, word, i in sorted(parts, key=lambda p: (p[1], p[0])):
        if groups:
            a, b, words = groups[-1]
            if min(b, bottom) - max(a, top) >= .5*min(b-a, bottom-top):
                words[i].append((x, word))
                continue
        words = ([], [])
        words[i].append((x, word))
        groups.append((top, bottom, words))
    rows = []
    for top, bottom, words in groups:
        a, b = (" ".join(word for _, word in sorted(line)) for line in words)
        rows.append(Row(top, bottom, (a, a if second is None else b)))
    return rows


def language_score(text, code):
    """文字特征提供方向。纯汉字可能也是日文，缩写和数字不应决定分界。"""
    if not text:
        return -6
    kana = re.search(r"[ぁ-ゖァ-ヺｦ-ﾟ]", text)
    han = re.search(r"[㐀-鿿]", text)
    if code == "japan":
        return 6 if kana else 1 if han else 0
    if code in ("ch", "chinese_cht"):
        if kana or not han:
            return 0
        return 5 if re.search("[们們这這个個吗嗎呢吧了的你我欢迎歡謝谢请請说說为為还還]", text) else 2
    if code == "korean":
        return 6 if re.search("[가-힣ㄱ-ㆎ]", text) else 0
    if code in ("ar", "fa", "ur", "ug", "ps", "sd", "bal"):
        return 6 if re.search("[؀-ۿ]", text) else 0
    if code in ("ru", "uk", "be", "cyrillic", "bg", "mn", "rs_cyrillic", "sr", "mk"):
        return 6 if re.search("[Ѐ-ӿ]", text) else 0
    if han or kana:
        return 0
    return 4 if re.search("[a-zA-ZÀ-ž]", text) else 0


def split_index(rows, scores, heights):
    """枚举上下两组之间的唯一切点，包含整条只有一种语言的情形。"""
    # 从全部归入下组开始。向下移动时，累加每行改归上组的相对收益。
    best, cut, total = 0., 0, 0.
    layout_only = not any(scores) and not heights
    for i, (row, score) in enumerate(zip(rows, scores), 1):
        if abs(score) <= 1 and heights:
            upper, lower = heights
            distance = (abs(row.height-lower) - abs(row.height-upper)) / abs(upper-lower)
            score += 2 * distance
        total += score
        layout = 0
        if i < len(rows):
            following = rows[i]
            scale = max(row.height, following.height)
            gap = (following.top-row.bottom)/scale
            change = abs(row.height-following.height)/scale
            layout = min(3., 3*max(0., gap-.2) + 5*max(0., change-.08))
            if layout_only:
                layout += 1
        if total + layout > best or (total + layout == best and not cut):
            best, cut = total + layout, i
    return cut


def split_tracks(scans, languages, mode, check):
    frames = {}
    for i, scan in enumerate(scans):
        for start, end, boxes in scan:
            frames.setdefault((start, end), [[] for _ in scans])[i] = boxes
    samples = ([], [])
    cues = []
    for (start, end), boxes in sorted(frames.items()):
        check()
        rows = text_rows(*boxes)
        scores = [language_score(r.texts[0], languages[0]) - language_score(r.texts[1], languages[1])
                  for r in rows]
        for row, score in zip(rows, scores):
            if abs(score) >= 3:
                samples[int(score < 0)].append(row.height)
        cues.append((start, end, rows, scores))
    # 用本片中语言特征明确的行估计两种字号，辅助区分人名、纯汉字和数字。
    heights = None
    if all(len(group) >= 2 for group in samples):
        upper, lower = map(median, samples)
        if abs(upper-lower) >= .12*max(upper, lower):
            heights = upper, lower
    tracks = {UPPER: pysrt.SubRipFile(), LOWER: pysrt.SubRipFile()}
    for start, end, rows, scores in cues:
        check()
        cut = split_index(rows, scores, heights)
        for i, group in enumerate((rows[:cut], rows[cut:])):
            text = "\n".join(row.texts[i] or row.texts[1-i] for row in group)
            if not text:
                continue
            track = tracks[(UPPER, LOWER)[i]]
            if track and track[-1].text == text and start-track[-1].end.ordinal <= 100:
                track[-1].end.ordinal = end
            else:
                track.append(pysrt.SubRipItem(len(track)+1, start, end, text))
    keys = {"upper": (UPPER,), "lower": (LOWER,)}.get(mode, (UPPER, LOWER))
    selected = {key: tracks[key] for key in keys if tracks[key]}
    if not selected or (mode == "tracks" and len(selected) != 2):
        raise ValueError("没有识别到所需的字幕，请检查上下语言顺序和字幕范围。")
    return selected


def tracks_from_ass(doc: AssDocument):
    tracks = {}
    for cue in doc.cues:
        name = doc.events[cue.index][3].strip()
        if name in (UPPER, LOWER):
            tracks.setdefault(name, pysrt.SubRipFile()).append(cue)
    return tracks
