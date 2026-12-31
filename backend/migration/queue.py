"""一次确认过的迁移任务。工作线程只读取快照，不访问预览播放器或设置控件。"""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import TemporaryDirectory

from . import media
from .audio_sync import sync_audio
from .ass import AssDocument
from .bilingual import Bilingual
from .style import SubtitleStyle, write_ass
from .timeline import Point, align, read_srt, validate


class Operation(Enum):
    AUTO = "完整迁移"
    MANUAL = "分步执行"
    EXTRACT = "只提取字幕"
    SYNC = "只同步时间轴"
    MUX = "只封装视频"
    SYNC_MUX = "同步后封装"


@dataclass(frozen=True, kw_only=True)
class MigrationPlan:
    operation: Operation
    audio_sync: bool
    source: Path | None
    target: Path | None
    subtitle: Path | None
    duration: int
    source_duration: int
    points: tuple[Point, ...]
    language: str
    area: tuple[float, ...]
    area_index: int
    prefer: bool
    default: bool
    keep: bool
    style: SubtitleStyle
    keep_ass: bool
    folder: Path | None
    basename: str
    format_index: int
    output: Path
    mode: str = "fast"
    keep_txt: bool = False
    audio_tracks: tuple[int, int] = (-1, -1)
    bilingual: Bilingual | None = None

    def execute(self, report, check, *, checkpoint=None):
        check()
        extract_only = self.operation == Operation.EXTRACT
        if not extract_only and not self.target:
            raise ValueError("请先选择目标视频 B。")
        if not self.subtitle and (not self.source or self.operation not in (Operation.AUTO, Operation.EXTRACT)):
            raise ValueError("请先选择字幕文件。")
        for path in (self.source, self.target, self.subtitle):
            if path and not path.is_file():
                raise ValueError(f"找不到输入文件 · {path}")
        with TemporaryDirectory(prefix="vse-task-") as work:
            folder = Path(work)
            stage, cached, skipped = checkpoint.restore(folder) if checkpoint else (None, None, 0)
            if cached:
                report(-1, "已恢复校时字幕，继续导出" if stage == "aligned" else "已恢复提取字幕，继续处理")
            raw = cached or self.subtitle
            if not raw:
                ass = self.output.suffix.lower() == ".ass"
                if self.bilingual:
                    raw = self.bilingual.extract(self.source, folder/"original.ass", self.area, self.language,
                                                 self.style, self.mode, report, check)
                else:
                    raw = media.extract(self.source, folder/"original.srt", self.language, self.area,
                                        self.prefer, report, check, preserve_ass=not extract_only or ass, mode=self.mode)
                if checkpoint:
                    checkpoint.save("original", raw)
                check()
            if extract_only:
                if self.bilingual and self.output.suffix.lower() == ".srt":
                    plain = folder/"combined.srt"
                    AssDocument(raw).text_cues(regions=True).save(str(plain), encoding="utf-8")
                    raw = plain
                elif self.output.suffix.lower() == ".ass" and raw.suffix != ".ass":
                    _, size = media._probe(self.source, check)
                    write_ass(folder/"original.ass", read_srt(raw), self.style, *size)
                    raw = folder/"original.ass"
                check()
                return media.publish(raw, self.output, text=media.text_copy(raw, self.keep_txt)), 0
            synced = raw
            if self.operation != Operation.MUX:
                if stage != "aligned":
                    synced = folder/("aligned"+raw.suffix.lower())
                    if self.audio_sync:
                        sync_audio(self.source, self.target, raw, synced, self.duration, report, check, self.audio_tracks)
                    else:
                        report(-1, "正在应用时间轴")
                        validate(self.points, self.duration)
                        skipped = align(raw, synced, self.points, self.duration)
                    if checkpoint:
                        checkpoint.save("aligned", synced, skipped)
                check()
                if self.operation == Operation.SYNC:
                    return media.publish(synced, self.output, text=media.text_copy(synced, self.keep_txt)), skipped
            report(-1, "正在检查输出轨道")
            result = media.mux(self.target, synced, self.output, self.duration, self.language,
                               self.default, self.keep, report, check, style=self.style,
                               keep_ass=self.keep_ass, keep_txt=self.keep_txt, bilingual=self.bilingual)
            return result, skipped
