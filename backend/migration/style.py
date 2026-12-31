"""字幕预览与封装共用的样式。尺寸以 1080 行画面为基准。"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class SubtitleStyle:
    family: str = "PingFang SC"
    size: int = 60
    bold: bool = True
    color: str = "#ffffff"
    background: str = "#000000"
    opacity: int = 0

    def __post_init__(self):
        if not self.family.strip() or any(c in self.family for c in ",\r\n\x00"):
            raise ValueError("请选择有效的字体。")
        if not 20 <= self.size <= 120 or not 0 <= self.opacity <= 100:
            raise ValueError("请检查字幕字号和背景不透明度。")
        if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in (self.color, self.background)):
            raise ValueError("请检查字幕颜色。")


def _color(rgb, opacity=100):
    # ASS 使用 AABBGGRR，FF 表示完全透明。
    alpha = 255-round(255*opacity/100)
    return f"&H{alpha:02X}{rgb[5:7]}{rgb[3:5]}{rgb[1:3]}".upper()


def _time(cs):
    hours, rest = divmod(cs, 360000)
    minutes, rest = divmod(rest, 6000)
    return f"{hours}:{minutes:02d}:{rest//100:02d}.{rest%100:02d}"


def write_ass(path, subs, style, width=1920, height=1080):
    write_layers(path, [("Default", subs, style, 54)], width, height)


def _style_line(name, style, margin, bottom):
    foreground = _color(style.color)
    background = _color(style.background, style.opacity)
    border = background if style.opacity else _color("#000000")
    mode, thickness = (3, 6) if style.opacity else (1, 2)
    return f"Style: {name},{style.family},{style.size},{foreground},{foreground},{border},{background},{-int(style.bold)},0,0,0,100,100,0,0,{mode},{thickness},0,2,{margin},{margin},{bottom},1"


def write_layers(path, layers, width=1920, height=1080, *, margins=None):
    resolution = round(1080*width/height)
    margin = round(resolution*.035)
    styles = "\n".join(_style_line(name, style, margin, bottom) for name, _, style, bottom in layers)
    with path.open("w", encoding="utf-8") as f:
        f.write(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {resolution}
PlayResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""")
        events = [(sub, layer, name) for layer, (name, subs, _, _) in enumerate(layers) for sub in subs]
        for sub, layer, name in sorted(events, key=lambda row: row[0].start.ordinal):
            # 按纯文本写入，避免来源字幕的样式标记覆盖用户选择。
            text = sub.text_without_tags.replace("\\", "\\\u2060").replace("{", r"\{").replace("}", r"\}")
            text = text.replace("\n", r"\N")
            start = (sub.start.ordinal+5)//10
            end = max(start+1, (sub.end.ordinal+5)//10)
            bottom = margins.get(sub.index, 0) if margins and layer == 0 else 0
            f.write(f"Dialogue: {layer},{_time(start)},{_time(end)},{name},,0,0,{bottom},,{text}\n")
