"""ASS 文稿保留原始行，预览只使用按时间排序的文本副本。"""
import re
from pathlib import Path

import pysrt

from .style import _time


def _ms(value):
    match = re.fullmatch(r"(\d+):([0-5]?\d):([0-5]?\d)\.(\d{1,3})", value.strip())
    if not match:
        raise ValueError(f"ASS 时间码无效 · {value}")
    h, m, s, fraction = match.groups()
    return ((int(h)*60 + int(m))*60 + int(s))*1000 + int(fraction.ljust(3, "0"))


def _plain(text):
    # 排除矢量绘图指令，保留同一行中恢复普通文本后的对白。
    parts = []
    drawing = False
    for part in re.split(r"(\{[^{}]*\})", text):
        if part.startswith("{"):
            for mode in re.findall(r"\\p(\d+)", part):
                drawing = int(mode) > 0
        elif not drawing:
            parts.append(part)
    return "".join(parts).replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ")


class AssDocument:
    def __init__(self, path):
        data = Path(path).read_bytes()
        encoding = "utf-16" if data.startswith((b'\xff\xfe', b'\xfe\xff')) else "utf-8-sig"
        try:
            self.lines = data.decode(encoding).splitlines()
        except UnicodeError:
            import chardet
            guess = chardet.detect(data)
            try:
                if not guess.get("encoding"):
                    raise ValueError()
                self.lines = data.decode(guess["encoding"]).splitlines()
            except (LookupError, ValueError) as exc:
                raise ValueError("无法识别 ASS 编码，请另存为 UTF-8。") from exc
        self.events = {}
        self.cues = pysrt.SubRipFile()
        in_events = False
        for index, line in enumerate(self.lines):
            if line.strip().startswith("["):
                in_events = line.strip().lower() == "[events]"
            if not in_events:
                continue
            tag, sep, value = line.partition(":")
            if tag.strip().lower() == "format":
                fields = [v.strip().lower() for v in value.split(",")]
                if len(fields) != 10 or fields[1:3] != ["start", "end"] or fields[-1] != "text":
                    raise ValueError("不支持此 ASS 事件格式，请另存为标准 ASS。")
            if tag.strip().lower() != "dialogue":
                continue
            fields = value.split(",", 9)
            if not sep or len(fields) != 10:
                raise ValueError(f"第 {index+1} 行 ASS 对白格式无效。")
            start, end = map(_ms, fields[1:3])
            if end <= start:
                raise ValueError(f"第 {index+1} 行 ASS 对白时长无效。")
            self.events[index] = fields
            self.cues.append(pysrt.SubRipItem(index, start, end, _plain(fields[-1])))
        if not self.events:
            raise ValueError("ASS 中没有可用的 Dialogue 对白。")
        self.cues.sort(key=lambda cue: cue.start.ordinal)

    def text_cues(self, *, regions=False):
        """在事件边界拆分重叠对白，兼容一次只能显示一条字幕的播放器。"""
        changes = {}
        for cue in self.cues:
            if cue.text.strip():
                changes.setdefault(cue.start.ordinal, []).append((cue.index, cue.text.strip()))
                changes.setdefault(cue.end.ordinal, []).append((cue.index, None))
        result = pysrt.SubRipFile()
        active = {}
        start = 0
        for end in sorted(changes):
            if active:
                parts = {"VSE_Upper": [], "VSE_Lower": []}
                if regions:
                    for index, text in active.items():
                        parts[self.events[index][3].strip()].append(text)
                blocks = tuple("\n".join(lines) for lines in parts.values())
                text = ("\n".join(filter(None, blocks)) if regions else
                        "\n".join(dict.fromkeys(active.values())))
                cue = pysrt.SubRipItem(len(result)+1, start, end, text)
                if regions:
                    cue.blocks = blocks
                result.append(cue)
            for index, text in changes[end]:
                if text is None:
                    active.pop(index)
                else:
                    active[index] = text
            start = end
        return result

    def save(self, output, times=None):
        lines = self.lines.copy()
        if times is not None:
            for index, fields in self.events.items():
                if index not in times:
                    lines[index] = ""
                    continue
                start, end = times[index]
                start, end = (start+5)//10, (end+5)//10
                if start >= end:
                    raise ValueError("校时后的对白不足一个 ASS 时间单位（0.01 秒）。")
                fields = fields.copy()
                fields[1:3] = [_time(start), _time(end)]
                lines[index] = "Dialogue:" + ",".join(fields)
        Path(output).write_text("\n".join(lines)+"\n", encoding="utf-8")
