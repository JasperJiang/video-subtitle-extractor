"""字幕迁移的本地视频预览与全片时间轴。"""
from pathlib import Path
from time import monotonic_ns

from PySide6.QtCore import Qt, QUrl, Signal, QRect, QRectF, QSignalBlocker, QSettings, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QColor, QFont, QPainter, QPen, QImage
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoSink, QMediaMetaData
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
                               QSlider, QComboBox, QDialog, QScrollArea, QFileDialog, QSizePolicy, QToolTip, QDoubleSpinBox)
from backend.config import config
from backend.migration.style import SubtitleStyle
from ui.extraction_box import ExtractionBox
from ui.import_directory import import_directory, remember_import


def stamp(ms):
    sec, ms = divmod(int(ms), 1000)
    minutes, sec = divmod(sec, 60)
    return f"{minutes:02}:{sec:02}.{ms//100}"


def button(title, handler=None):
    btn = QPushButton(title)
    btn.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    if handler is not None:
        btn.clicked.connect(handler)
    return btn


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(7)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


class SeekSteps(QWidget):
    """快退和快进分别保存，设置只影响预览导航。"""
    changed = Signal()

    def __init__(self):
        super().__init__()
        path = Path(config.file).with_name("migration-preview.ini")
        self.prefs = QSettings(str(path), QSettings.IniFormat)
        self.backward = self._seconds("backward", "快退步长")
        self.forward = self._seconds("forward", "快进步长")
        layout = row(QLabel("快退"), self.backward, QLabel("快进"), self.forward)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

    def _seconds(self, key, label):
        box = QDoubleSpinBox()
        box.setAccessibleName(label)
        box.setDecimals(1)
        box.setRange(.1, 600)
        box.setSingleStep(.1)
        box.setSuffix(" 秒")
        box.setKeyboardTracking(False)
        try:
            seconds = float(self.prefs.value(key, 5))
        except (ValueError, TypeError):
            seconds = 5
        box.setValue(seconds if box.minimum() <= seconds <= box.maximum() else 5)
        box.valueChanged.connect(lambda value: self.prefs.setValue(key, value))
        box.valueChanged.connect(lambda _: self.changed.emit())
        return box


class Picture(QWidget):
    clicked = Signal()

    def __init__(self, caption, *, extraction=False):
        super().__init__()
        self.caption = caption
        self.subtitle = ""
        self.blocks = None
        self.block_styles = None
        self.subtitle_style = SubtitleStyle()
        self.show_sample = False
        self.frame = QImage()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(240, 145)
        self.setMaximumHeight(390)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.ClickFocus)
        self.box = ExtractionBox(self) if extraction else None
        if self.box:
            self.box.clicked.connect(self.clicked)

    def show_frame(self, frame=None):
        old_size = self.frame.size()
        self.frame = frame.toImage() if frame is not None else QImage()
        if self.box and self.frame.size() != old_size:
            self.box.setGeometry(self.image_rect())
        self.update()

    def image_rect(self):
        if self.frame.isNull():
            return QRect()
        rect = self.rect()
        rect.setSize(self.frame.size().scaled(self.size(), Qt.KeepAspectRatio))
        rect.moveCenter(self.rect().center())
        return rect

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.box:
            self.box.setGeometry(self.image_rect())

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        rect = self.rect()
        painter.fillRect(self.rect(), QColor("#172533"))
        if self.frame.isNull():
            painter.setPen(QColor("#d3e4f5"))
            painter.drawText(self.rect(), Qt.AlignCenter, self.caption)
        else:
            rect = self.image_rect()
            painter.drawImage(rect, self.frame)
        text = self.subtitle or ("字幕样式预览  Aa" if self.show_sample else "")
        if self.block_styles and (self.blocks or self.show_sample):
            blocks = self.blocks or ("上区字幕  Aa", "下区字幕  あ")
            offset = 0
            for block, style in reversed(list(zip(blocks, self.block_styles))):
                if block and style:
                    offset += self._draw_caption(painter, rect, block, style, offset) + 3
        elif text:
            self._draw_caption(painter, rect, text, self.subtitle_style)

    def _draw_caption(self, painter, rect, text, style, offset=0):
        scale = rect.height()/1080
        font = QFont(style.family)
        font.setPixelSize(max(6, round(style.size*scale)))
        font.setBold(style.bold)
        painter.setFont(font)
        painter.setClipRect(rect)
        flags = Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap | Qt.TextWrapAnywhere
        margin = round(rect.width()*.035)
        area = rect.adjusted(margin, 0, -margin, -round(54*scale)-offset)
        box = painter.boundingRect(area, flags, text)
        if style.opacity:
            shade = QColor(style.background)
            shade.setAlphaF(style.opacity/100)
            pad = max(2, round(6*scale))
            painter.fillRect(box.adjusted(-pad, -pad, pad, pad), shade)
        else:
            painter.setPen(Qt.black)
            weight = max(1, round(2*scale))
            for x, y in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                painter.drawText(area.translated(x*weight, y*weight), flags, text)
        painter.setPen(QColor(style.color))
        painter.drawText(area, flags, text)
        return box.height()


class Clip(QWidget):
    selected = Signal(object)
    multiple = Signal(list)
    ready = Signal()
    failed = Signal(str)
    scrubbed = Signal(int)
    toggle = Signal()

    def __init__(self, name, *, extraction=False):
        super().__init__()
        self.setAcceptDrops(True)
        self.path = None
        self.allow_audio = False
        self.multi_import = False
        self.duration = 0
        self.name = name
        self.player = QMediaPlayer(self)
        self.audio = None
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.setLoops(1)
        self.title = QLabel(name)
        self.title.setStyleSheet("font-weight:600")
        self.filename = QLabel()
        self.filename.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.filename.setTextFormat(Qt.PlainText)
        self.choose = button("选择视频…", self.pick)
        self.zoom = button("放大选框", self.enlarge)
        self.zoom.hide()
        self.track = QComboBox()
        self.track.setMaximumWidth(210)
        self.track.setAccessibleName(name+" 音轨")
        self.track.hide()
        self.track.currentIndexChanged.connect(self.select_track)
        self.track.addItem("默认音轨", -1)
        self.clear = button("移除", lambda: self.selected.emit(None))
        self.picture = Picture("＋  拖入或选择" + name[3:], extraction=extraction)
        self.picture.clicked.connect(self._clicked)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self.scrubbed)
        self.time = QLabel("00:00.0")
        self.end = QLabel("00:00.0")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        layout.addLayout(row(self.title, self.filename, self.zoom, self.track, self.choose, self.clear))
        layout.addWidget(self.picture, 1)
        layout.addLayout(row(self.time, self.slider, self.end))
        self.sink.videoFrameChanged.connect(self.picture.show_frame)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.errorOccurred.connect(lambda _, error: self.failed.emit(name+" · "+error))
        self.player.positionChanged.connect(self._position)

    def tracks(self):
        with QSignalBlocker(self.track):
            self.track.clear()
            self.track.addItem("默认音轨", -1)
            self.default_audio = self.player.activeAudioTrack()
            for i, meta in enumerate(self.player.audioTracks()):
                title = meta.stringValue(QMediaMetaData.Title) or meta.stringValue(QMediaMetaData.Language)
                self.track.addItem(f"音轨 {i+1}  {title}", i)
            self.track.setCurrentIndex(0)
        self.select_track()

    def select_track(self):
        idx = self.track.currentData()
        if idx is not None and self.player.audioTracks():
            idx = self.default_audio if idx < 0 else idx
            if 0 <= idx < len(self.player.audioTracks()):
                self.player.setActiveAudioTrack(idx)

    def enlarge(self):
        if self.picture.frame.isNull() or self.picture.box is None:
            return
        self.picture.box.drag_started.emit()
        initial = self.player.position()
        dialog = RegionEditor(self.picture, self)
        accepted = dialog.exec()
        self.player.pause()
        if accepted:
            self.scrubbed.emit(self.player.position())
            self.picture.box.changed.emit(dialog.picture.box.region)
        else:
            self.seek(initial)
        dialog.deleteLater()

    def listen(self, enabled):
        if enabled and not self.audio:
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
        if self.audio:
            self.audio.setMuted(not enabled)

    def _clicked(self):
        if self.path:
            self.toggle.emit()
        else:
            self.pick()

    def pick(self):
        filters = "视频 (*.mov *.mp4 *.mkv *.m4v *.avi *.webm *.flv *.ts *.m2ts);;所有文件 (*)"
        if self.allow_audio:
            filters = "视频或音频 (*.wav *.m4a *.mp3 *.aac *.flac *.mov *.mp4 *.mkv *.m4v *.avi *.webm *.flv *.ts *.m2ts);;所有文件 (*)"
        if self.multi_import:
            paths, _ = QFileDialog.getOpenFileNames(self, self.name, import_directory(), filters)
            if len(paths) > 1:
                self.multiple.emit([Path(p) for p in paths])
            elif paths:
                self.selected.emit(Path(paths[0]))
            return
        path, _ = QFileDialog.getOpenFileName(self, self.name, import_directory(), filters)
        if path:
            self.selected.emit(Path(path))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and event.mimeData().urls()[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if len(paths) > 1 and self.multi_import:
            self.multiple.emit(paths)
        elif paths:
            self.selected.emit(paths[0])

    def load(self, path, *, imported=False):
        self.player.stop()
        self.picture.caption = "＋  拖入或选择" + self.name[3:]
        self.selected_at = monotonic_ns() if imported and path else None
        self.path = path
        self.duration = 0
        self.picture.show_frame()
        self.filename.setText(path.name if path else "")
        self.filename.setToolTip(str(path or ""))
        self.slider.setEnabled(False)
        self.end.setText(stamp(0))
        self._position(0)
        if not path:
            with QSignalBlocker(self.track):
                self.track.clear()
                self.track.addItem("默认音轨", -1)
        self.player.setSource(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def _status(self, status):
        if not self.path or status != QMediaPlayer.LoadedMedia or self.duration:
            return
        self.duration = self.player.duration()
        if not self.duration or not (self.player.hasVideo() or self.allow_audio and self.player.hasAudio()):
            self.duration = 0
            self.failed.emit("无法读取视频时长或视频轨道，请换一个片源。")
            return
        self.tracks()
        if not self.player.hasVideo():
            self.picture.caption = "♫  纯音频"
            self.picture.update()
        if self.selected_at is not None:
            remember_import(self.path, self.selected_at)
        self.end.setText(stamp(self.duration))
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, self.duration)
        self.slider.setEnabled(True)
        self.player.pause()
        self.ready.emit()

    def _position(self, ms):
        self.time.setText(stamp(ms))
        if not self.slider.isSliderDown():
            with QSignalBlocker(self.slider):
                self.slider.setValue(ms)

    def seek(self, ms):
        ms = max(0, min(self.duration, ms))
        self.player.setPosition(ms)
        self._position(ms)


class RegionEditor(QDialog):
    """对原始视频放大，确认后写回相对坐标，取消时恢复播放位置。"""
    def __init__(self, source, clip):
        super().__init__(source)
        self.clip = clip
        self.setWindowTitle("放大选取字幕区域")
        self.resize(self.screen().availableGeometry().size() * .88)
        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setStyleSheet("QScrollArea { background: #172533; border: none; }")
        self.picture = Picture("", extraction=True)
        self.picture.frame = source.frame
        clip.sink.videoFrameChanged.connect(self.picture.show_frame)
        self.picture.clicked.connect(self.toggle)
        self.picture.box.drag_started.connect(clip.player.pause)
        QShortcut(QKeySequence(Qt.Key_Space), self, activated=self.toggle).setAutoRepeat(False)
        self.picture.setFixedSize(self.picture.frame.size())
        self.scroll.setWidget(self.picture)
        box = self.picture.box
        box.set_region(source.box.region)
        box.changed.connect(self.select)
        box.cleared.connect(lambda: self.select(()))
        self.zoom = QComboBox()
        self.zoom.addItems(["适合窗口", "150%", "200%", "300%", "400%"])
        self.zoom.setCurrentIndex(0)
        self.zoom.currentIndexChanged.connect(self.fit)
        self.apply_button = button("应用提取框", self.accept)
        self.apply_button.setDefault(True)
        self.apply_button.setEnabled(bool(box.region))
        layout = QVBoxLayout(self)
        layout.addWidget(self.scroll, 1)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, clip.duration)
        self.time = QLabel()
        self.play = button("播放", self.toggle)
        clip.player.playbackStateChanged.connect(self.play_state)
        clip.player.positionChanged.connect(self.position)
        self.position(clip.player.position())
        self.seek.sliderPressed.connect(clip.player.pause)
        self.seek.valueChanged.connect(clip.seek)
        layout.addLayout(row(self.play, self.time, self.seek, QLabel(stamp(clip.duration))))
        layout.addLayout(row(self.zoom, button("定位选框", self.center), button("清除", lambda: self.select(())),
                             QLabel("滚动查看画面，按住 Shift 拖动重画"), None,
                             button("取消", self.reject), self.apply_button))

    def play_state(self, state):
        self.play.setText("暂停" if state == QMediaPlayer.PlayingState else "播放")

    def position(self, ms):
        self.time.setText(stamp(ms))
        if not self.seek.isSliderDown():
            with QSignalBlocker(self.seek):
                self.seek.setValue(ms)

    def toggle(self):
        player = self.clip.player
        if player.isPlaying():
            player.pause()
        else:
            player.play()

    def select(self, region):
        self.picture.box.set_region(region)
        self.apply_button.setEnabled(bool(region))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        view = self.scroll.maximumViewportSize()
        factor = (1, 1.5, 2, 3, 4)[self.zoom.currentIndex()]
        size = self.picture.frame.size().scaled(view, Qt.KeepAspectRatio)
        self.picture.setFixedSize(size * factor)
        self.picture.box.setGeometry(self.picture.image_rect())
        QTimer.singleShot(0, self, self.center)

    def center(self):
        box = self.picture.box
        pt = box.selection().center() if box.region else self.picture.rect().center()
        for coord, bar in [(pt.x(), self.scroll.horizontalScrollBar()),
                           (pt.y(), self.scroll.verticalScrollBar())]:
            bar.setValue(round(coord-bar.pageStep()/2))


class Timeline(QWidget):
    selected = Signal(int)
    preview = Signal(int)
    colors = ("#139a72", "#e79a17", "#dd544e")

    def __init__(self):
        super().__init__()
        self.points = []
        self.duration = 1
        self.cursor_ms = 0
        self.index = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFixedHeight(56)
        self.setAccessibleName("全片匹配时间轴")

    def x(self, ms):
        return round(12 + (self.width()-24)*ms/max(1, self.duration))

    def time_at(self, x):
        return max(0, min(self.duration, round((x-12)*self.duration/max(1, self.width()-24))))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ced9e5"))
        painter.drawRoundedRect(12, 14, self.width()-24, 12, 4, 4)
        for i, p in enumerate(self.points):
            prev = self.points[i-1] if i else None
            nxt = self.points[i+1] if i+1 < len(self.points) else None
            left = self.x((p.source+prev.source)//2 if prev else 0)
            right = self.x((p.source+nxt.source)//2 if nxt else self.duration)
            painter.fillRect(left, 14, max(1, right-left-1), 12, QColor(self.colors[p.status]).lighter(145))
        for i, p in enumerate(self.points[:-1]):
            if p.skip_until_next:
                painter.fillRect(self.x(p.source), 12, self.x(self.points[i+1].source)-self.x(p.source),
                                 16, Qt.BDiagPattern)
        cursor = self.x(self.cursor_ms)
        painter.setPen(QPen(QColor("#117dff"), 2))
        painter.drawLine(cursor, 2, cursor, 34)
        for i, point in enumerate(self.points):
            painter.setBrush(QColor(self.colors[point.status]))
            painter.setPen(QPen(QColor("#147bf4" if self.index == i else "white"), 3 if self.index == i else 1.5))
            painter.drawEllipse(QRectF(self.x(point.source)-7, 13, 14, 14))
        painter.setPen(self.palette().text().color())
        n = min(10, max(2, self.width()//110))
        for i in range(n+1):
            ms = round(i*self.duration/n)
            x = min(self.width()-74, max(0, self.x(ms)-37))
            painter.drawText(x, 34, 74, 20, Qt.AlignCenter, stamp(ms))

    def mousePressEvent(self, event):
        x = event.position().x()
        if self.points and event.position().y() < 32:
            nearest = min(range(len(self.points)), key=lambda i: abs(self.x(self.points[i].source)-x))
            if abs(self.x(self.points[nearest].source)-x) < 10:
                self.selected.emit(nearest)
                return
        self.preview.emit(self.time_at(x))

    def mouseMoveEvent(self, event):
        ms = self.time_at(event.position().x())
        if event.buttons() & Qt.LeftButton:
            self.preview.emit(ms)
        else:
            QToolTip.showText(event.globalPosition().toPoint(), stamp(ms), self)
