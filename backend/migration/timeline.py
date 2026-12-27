"""双视频校对与 SRT 时间映射。所有时间都是从零开始的整数毫秒。"""
from bisect import bisect_right
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path

import pysrt

from .ass import AssDocument


class Status(IntEnum):
    MATCH = 0
    REVIEW = 1
    MISMATCH = 2


@dataclass
class Point:
    source: int
    target: int
    status: Status = Status.REVIEW
    reason: str = "手动添加，请对照两侧画面。"
    judgement: str = ""
    skip_until_next: bool = False
    suggested: int = field(init=False)

    def __post_init__(self):
        self.suggested = self.target

    @property
    def offset(self):
        return self.target - self.source

    def adjust(self, target):
        if self.target != target:
            self.target = target
            self.status = Status.REVIEW
            self.judgement = ""
            self.reason = "偏移已修改，请重新判断。"

    def judge(self, text):
        self.status = Status.MISMATCH if text == "不匹配" else Status.MATCH
        self.judgement = text


def validate(points, duration):
    if not points:
        raise ValueError("请在时间轴上添加匹配点。")
    for i, point in enumerate(points):
        if point.source < 0 or not 0 <= point.target <= duration:
            raise ValueError(f"第 {i+1} 个匹配点超出视频范围。")
        if i:
            prev = points[i-1]
            if (point.source <= prev.source or point.target < prev.target
                    or (point.target == prev.target and not prev.skip_until_next)):
                raise ValueError(f"第 {i}、{i+1} 个点时间重叠或倒序，请调整 B。")
        if point.skip_until_next and i == len(points)-1:
            raise ValueError("请在删减范围末尾添加匹配点。")
    pending = sum(p.status != Status.MATCH for p in points)
    if pending:
        raise ValueError(f"还有 {pending} 个匹配点需要核对。")


def mapped_time(points, ms):
    return mapped_position(points, ms)[0]


def mapped_position(points, ms):
    """同一段映射同时决定导出的时间码和联动预览时 B 相对 A 的播放速度。"""
    if not points:
        return ms, 1.0
    idx = bisect_right(points, ms, key=lambda p: p.source)
    if idx == 0 or idx == len(points):
        return ms + (points[0] if idx == 0 else points[-1]).offset, 1.0
    left, right = points[idx-1:idx+1]
    if left.skip_until_next:
        return left.target, 0.0
    span = right.source - left.source
    delta = right.target - left.target
    return left.target + round((ms-left.source) / span * delta), delta / span


def read_srt(path):
    data = Path(path).read_bytes()
    encoding = "utf-16" if data.startswith((b'\xff\xfe', b'\xfe\xff')) else "utf-8-sig"
    try:
        subs = pysrt.from_string(data.decode(encoding), error_handling=pysrt.ERROR_RAISE)
    except Exception as exc:
        raise ValueError(f"请检查 SRT 格式及编码（UTF-8 或 UTF-16） · {exc}") from exc
    if not subs:
        raise ValueError("没有读到字幕，请检查识别区域、语言或 SRT。")
    last = -1
    for i, sub in enumerate(subs, 1):
        if not sub.text.strip() or sub.start.ordinal < last or sub.end <= sub.start or sub.start.ordinal < 0:
            raise ValueError(f"第 {i} 条字幕为空或时间码无效，请修订 SRT。")
        last = sub.start.ordinal
    return subs


def read_subtitle(path):
    return AssDocument(path).cues if Path(path).suffix.lower() == ".ass" else read_srt(path)


def align(source, output, points, duration):
    """只在明确标记的删减区间内跳过完整台词，跨界台词交由用户处理。"""
    validate(points, duration)
    doc = AssDocument(source) if Path(source).suffix.lower() == ".ass" else None
    subs = doc.cues if doc else read_srt(source)
    times = {}
    cuts = [(p.source, q.source) for p, q in zip(points, points[1:]) if p.skip_until_next]
    result = pysrt.SubRipFile()
    for i, sub in enumerate(subs, 1):
        start, end = sub.start.ordinal, sub.end.ordinal
        if any(l <= start and end <= r for l, r in cuts):
            continue
        if any(start < r and end > l for l, r in cuts):
            raise ValueError(f"第 {i} 条字幕跨越删减边界，请调整边界或修订原始字幕。")
        start, end = mapped_time(points, start), mapped_time(points, end)
        if start < 0 or end > duration or start >= end:
            raise ValueError(f"第 {i} 条校时后越界或时长无效，请重新匹配或检查 SRT。")
        if doc:
            times[sub.index] = (start, end)
        result.append(pysrt.SubRipItem(len(result)+1, start, end, sub.text))
    if not result:
        raise ValueError("删减后没有可用的字幕。")
    if doc:
        doc.save(output, times)
    else:
        result.save(str(output), encoding="utf-8")
    return len(subs)-len(result)
