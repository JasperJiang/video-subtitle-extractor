"""视频 A 的字幕来源。只在载入时读取流信息，不预先提取字幕。"""
import imageio_ffmpeg
from PySide6.QtCore import QProcess, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QRadioButton, QVBoxLayout, QWidget

from backend.migration.media import parse_subtitles
from ui.migration_preview import row


class SubtitleSource(QWidget):
    changed = Signal()
    detected = Signal()

    def __init__(self):
        super().__init__()
        self.probe = None
        self.timeout = QTimer(self, interval=15000, singleShot=True)
        self.timeout.timeout.connect(self._timeout)
        self.ocr = QRadioButton("OCR 识别画面")
        self.ocr.setChecked(True)
        self.embedded = QRadioButton("内封字幕")
        self.hint = QLabel()
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        self.tracks = QListWidget()
        self.tracks.setAccessibleName("要提取的内封字幕轨道，可多选")
        self.tracks.setSelectionMode(QListWidget.NoSelection)
        self.tracks.setAlternatingRowColors(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        choices = row(QLabel("字幕来源"), self.ocr, self.embedded, self.hint)
        choices.setStretch(3, 1)
        layout.addLayout(choices)
        layout.addWidget(self.tracks)
        self.embedded.toggled.connect(self._change)
        self.tracks.itemChanged.connect(self._change)
        self.load(None)

    def selected(self):
        if not self.embedded.isChecked():
            return ()
        return tuple(self.tracks.item(i).data(Qt.UserRole) for i in range(self.tracks.count())
                     if self.tracks.item(i).checkState() == Qt.Checked)

    def _change(self):
        self._update_hint()
        self.changed.emit()

    def _update_hint(self):
        active = self.embedded.isChecked()
        self.tracks.setVisible(active)
        if active:
            count = len(self.selected())
            self.hint.setText(f"已选 {count} 条 · 按原顺序独立输出，预览第一条"
                              if count else "请至少勾选一条字幕轨，可多选")
        else:
            self.hint.setText(self.message)

    def stop(self):
        self.timeout.stop()
        proc, self.probe = self.probe, None
        if proc:
            proc.kill()
            proc.waitForFinished(1000)
            proc.deleteLater()

    def _timeout(self):
        self.stop()
        self._populate((), 0, "检测字幕轨超时，可使用 OCR")

    def load(self, path, plan=None):
        self.stop()
        self.saved = plan.embedded if plan else ()
        self.legacy = bool(plan and plan.prefer and not plan.bilingual)
        self.message = "正在检测内封字幕…" if path else ""
        with QSignalBlocker(self.embedded), QSignalBlocker(self.tracks):
            self.ocr.setChecked(True)
            self.tracks.clear()
        self.embedded.hide()
        self.tracks.hide()
        self.hint.setText(self.message)
        if not path:
            return
        proc = self.probe = QProcess(self)
        proc.finished.connect(lambda *_: self._finished(proc))
        proc.errorOccurred.connect(lambda error: self._finished(proc) if error == QProcess.FailedToStart else None)
        self.timeout.start()
        # FFmpeg 只读输入信息，未指定输出时会返回非零状态，按实际读到的流判断。
        proc.start(imageio_ffmpeg.get_ffmpeg_exe(), ["-nostdin", "-hide_banner", "-i", str(path)])

    def _finished(self, proc):
        if proc is not self.probe:
            return
        self.timeout.stop()
        self.probe = None
        log = bytes(proc.readAllStandardError()).decode("utf-8", "replace")
        proc.deleteLater()
        tracks, unsupported = parse_subtitles(log)
        self._populate(tracks, unsupported, "" if "Stream #0:" in log else "未能读取字幕轨，可使用 OCR")

    def _populate(self, tracks, unsupported, error):
        self.message = error or (f"检测到 {len(tracks)} 条文本轨" if tracks else "未检测到内封文本字幕")
        if unsupported:
            self.message += f" · 另有 {unsupported} 条图片或不支持的字幕轨"
        selected = self.saved or (tracks[:1] if self.legacy or len(tracks) == 1 else ())
        missing = any(track not in tracks for track in self.saved)
        with QSignalBlocker(self.tracks), QSignalBlocker(self.embedded):
            self.tracks.clear()
            for track in tracks:
                item = QListWidgetItem(track.label, self.tracks)
                item.setToolTip(track.label)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setData(Qt.UserRole, track)
                item.setCheckState(Qt.Checked if not missing and track in selected else Qt.Unchecked)
            self.embedded.setVisible(bool(tracks))
            if tracks:
                self.tracks.setFixedHeight(min(4, len(tracks)) * max(24, self.tracks.sizeHintForRow(0)) + 6)
                if self.saved or self.legacy:
                    self.embedded.setChecked(True)
        if missing and not tracks and not error:
            self.message = "原任务选择的字幕轨已不可用，当前仅可使用 OCR"
        self._update_hint()
        if missing and tracks:
            self.hint.setText("原任务选择的字幕轨已变化，请重新勾选")
        self.detected.emit()
