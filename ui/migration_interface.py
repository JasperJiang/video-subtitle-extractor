"""Mac 字幕迁移。默认手动对照画面，按需自动匹配。"""
from bisect import bisect_right
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import QThread, QTimer, Signal, QUrl, Qt, QSignalBlocker
from PySide6.QtMultimedia import QMediaMetaData
from PySide6.QtGui import QPixmap, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFileDialog, QGroupBox, QLabel, QProgressBar,
                               QLineEdit, QPlainTextEdit, QSizePolicy)

from backend.config import config, tr
from backend.tools.ocr_common import ENGINES
from backend.migration.ocr_preview import Preview
from ui.ocr_preview import OcrPreview
from backend.migration import media
from backend.migration.ass import AssDocument
from backend.migration.bilingual import Bilingual, DEFAULT_AREA, MODES
from backend.migration.matching import scan
from backend.migration.queue import MigrationPlan, Operation, align_tracks
from backend.migration.style import SubtitleStyle
from backend.migration.timeline import Point, Status, mapped_position, mapped_time, read_subtitle, validate
from ui.import_directory import import_directory, remember_import
from ui.migration_preview import Clip, SeekSteps, Timeline, stamp, button, row
from ui.migration_queue import MigrationQueue
from ui.subtitle_style import SubtitleStylePanel
from ui.subtitle_source import SubtitleSource


class Cancelled(Exception):
    pass


class Job(QThread):
    progress = Signal(int, object)

    def __init__(self, stage, fn, *, output_dir=None, video=False):
        super().__init__()
        self.stage = stage
        self.fn = fn
        self.output_dir = output_dir
        self.video = video
        self.result = None
        self.error = ""
        self.stopping = False
        self.output_blocked = False

    def stop(self):
        self.stopping = True
        self.requestInterruption()

    def check(self):
        if self.stopping or self.isInterruptionRequested():
            raise Cancelled()

    def run(self):
        try:
            if self.output_dir is not None:
                media.check_output_directory(self.output_dir, self.progress.emit, self.check, video=self.video)
            self.result = self.fn(report=self.progress.emit, check=self.check)
        except media.OutputAccessError as exc:
            self.output_blocked = True
            self.error = str(exc)
        except Cancelled:
            self.error = "已取消，之前完成的步骤仍可复用。"
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


def prepare_subtitle(source, raw, target, language, area, prefer, report, check, *, mode, txt,
                     bilingual=None, style=None, ocr_engine="paddle", embedded=()):
    if bilingual:
        raw = bilingual.extract(source, raw.with_suffix(".ass"), area, language, style, mode, report, check,
                                ocr_engine=ocr_engine)
    else:
        raw = media.extract(source, raw, language, area, prefer, report, check, preserve_ass=True, mode=mode,
                            ocr_engine=ocr_engine, tracks=embedded)
    check()
    return media.publish_subtitles(raw, target.with_suffix(media.files(raw)[0].suffix), txt) if target else raw


def retime(raw, output, points, duration, target, report, check, *, txt):
    check()
    synced, skipped = align_tracks(raw, output, points, duration, check)
    check()
    return (media.publish_subtitles(synced, target, txt) if target else synced), skipped


def combo(items):
    box = QComboBox()
    box.addItems(items)
    return box


DEFAULT_CUSTOM_AREA = (.72, .94, .1, .9)


class MigrationInterface(QWidget):
    def __init__(self):
        super().__init__()
        self.temp = TemporaryDirectory(prefix="vse-migration-")
        self.folder = self.external = self.raw = self.synced = self.result = None
        self.removed = None
        self.before_scan = None
        self.edit_item = self.restoring = None
        self.editor_job = self.queue_job = None
        self.comparison = None
        self.queue_percent = -1
        self.appending = False
        self.locked = self.playing = self.chain = False
        self.replay_from = None
        self.drift_since = None
        self.last_sync = 0
        self.cut_count = 0
        self.cues = []
        self.cue_path = None
        self.a, self.b = Clip("A  字幕来源", extraction=True), Clip("B  目标视频")
        self.rail = Timeline()
        self.clock = QTimer(self, interval=50)
        self.clock.timeout.connect(self._tick)
        self._build()
        self._reset_task_options()
        self._connect()
        self._refresh()
        self._note(self._instructions())
        if self.queue.items or self.queue.store.revision is None:
            self._show_queue()

    @property
    def job(self):
        return self.editor_job or self.queue_job

    @property
    def operation(self):
        return Operation(self.mode.currentText())

    @property
    def queue_by_default(self):
        return config.queueByDefault.value and self.operation != Operation.MANUAL

    @property
    def audio_sync(self):
        return self.operation in (Operation.SYNC, Operation.SYNC_MUX) and self.method.currentIndex() == 1

    @property
    def source(self):
        return self.a.path if self.operation != Operation.MUX else None

    @property
    def target(self):
        return self.b.path if self.operation != Operation.EXTRACT else None

    @property
    def dual(self):
        return bool(self.source and self.target)

    @property
    def visual(self):
        return self.dual and not self.audio_sync

    def _mode_changed(self):
        self._pause()
        if self.operation == Operation.EXTRACT and self.band_output.currentData() == "tracks":
            self.band_output.setCurrentIndex(0)
        self.cue_path = None
        self.result = None
        self._refresh()
        self._note(self._instructions())

    def _instructions(self):
        if self.audio_sync:
            return "选择原视频 A、目标 B 和 A 的 SRT / ASS，使用两版音轨自动校时。"
        if self.visual and not self.locked and not self.rail.points:
            return "先在 A 定位，再拖动 B 找到同一画面。点击「吻合」保存匹配点，也可以点击「自动匹配」。"
        return {
            Operation.AUTO: "选择 A 和 B 手动匹配画面，确认后依次提取、校时并封装。已有 SRT / ASS 可直接导入。",
            Operation.MANUAL: "按需选择下方的单独步骤。只放 A 可提取，只放 B 和字幕可封装。",
            Operation.EXTRACT: "选择视频 A 即可提取 SRT 或 ASS。字幕位置特殊时可调整绿色框。",
            Operation.SYNC: "导入 SRT / ASS 和 B，可整体偏移；加上 A 可对照画面校时。只导出同步字幕。",
            Operation.MUX: "选择 B 和已对齐的 SRT / ASS，沿用原时间码直接封装。",
            Operation.SYNC_MUX: "导入 SRT / ASS 和 B，按偏移或 A、B 匹配点校时，再自动封装。",
        }[self.operation]


    @property
    def point(self):
        return self.rail.points[self.rail.index] if self.rail.index >= 0 else None

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        self.queue = MigrationQueue()
        self.queue.hide()
        self.queue.start_requested.connect(self._start_queue)
        self.queue.edit_requested.connect(self._edit_task)
        self.queue.back_requested.connect(self.show_editor)
        self.queue.task_removed.connect(self._queue_status)
        layout.addWidget(self.queue, 1)
        self.editor = QWidget()
        layout.addWidget(self.editor, 1)
        root = QVBoxLayout(self.editor)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self.mode = combo([op.value for op in Operation])
        self.manual_option = self.mode.model().item(self.mode.findText(Operation.MANUAL.value))
        self.method = combo(["手动校时", "音轨同步"])
        self.extract_format = combo(["SRT", "ASS"])
        self.batch = button("批量提取…", self._open_batch)
        self.batch.setToolTip("多选视频，按当前字幕来源和提取设置加入任务列表")
        self.preferences = button("设置…")
        self.preferences.setToolTip("字幕工坊设置  ⌘,")
        self.swap = button("交换 A / B", self._swap)
        self.srt_btn = button("导入 SRT / ASS…", self._pick_srt)
        self.srt_name = QLabel()
        self.srt_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.srt_name.setTextFormat(Qt.PlainText)
        self.clear_srt = button("移除字幕", lambda: self._set_srt(None))
        self.show_queue = button("任务列表", self._show_queue)
        self.reset_draft = button("清空草稿", self._discard)
        root.addLayout(row(self.mode, self.method, self.batch, self.swap, self.srt_btn, self.srt_name, self.clear_srt,
                           self.reset_draft, self.show_queue, self.preferences))
        self.background_status = QLabel()
        self.background_status.setTextFormat(Qt.PlainText)
        self.background_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        root.addWidget(self.background_status)
        root.addLayout(row(self.a, self.b), 1)
        self.play = button("▶ 联动播放", self._toggle)
        self.replay = button("重播 5 秒", self._replay)
        self.seek_steps = SeekSteps()
        self.seek_steps.hide()
        self.step_toggle = button("步长 ▸", self._toggle_steps)
        self.step_toggle.setCheckable(True)
        self.step_toggle.setToolTip("分别设置左右方向键的跳转秒数")
        self.back = button("", lambda: self._jump(-1))
        self.forward = button("", lambda: self._jump(1))
        self.play.setToolTip("空格键播放或暂停预览")
        self.space_key = QShortcut(QKeySequence(Qt.Key_Space), self)
        self.space_key.setAutoRepeat(False)
        self.space_key.activated.connect(self.play.click)
        self.jump_keys = []
        for btn, key in ((self.back, Qt.Key_Left), (self.forward, Qt.Key_Right)):
            btn.setAutoRepeat(True)
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(btn.click)
            self.jump_keys.append(shortcut)
        for modifier, delta in (("Shift", None), ("Ctrl", 5000)):
            for key, direction in (("Left", -1), ("Right", 1)):
                shortcut = QShortcut(QKeySequence(modifier+"+"+key), self)
                shortcut.activated.connect(partial(self._precise_jump, direction, delta))
                self.jump_keys.append(shortcut)
        self.back.setToolTip("Shift + ← 后退一帧，⌘ + ← 后退 5 秒")
        self.forward.setToolTip("Shift + → 前进一帧，⌘ + → 前进 5 秒")
        self.seek_steps.changed.connect(self._step_labels)
        self._step_labels()
        self.audio = combo(["静音", "听 A", "听 B"])
        self.captions = QCheckBox("预览字幕")
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-99999, 99999)
        self.offset.setDecimals(3)
        self.offset.setKeyboardTracking(False)
        self.offset.setSingleStep(.1)
        self.offset.setSuffix(" 秒")
        self.offset.setMinimumWidth(122)
        self.minus = button("− 0.1", self.offset.stepDown)
        self.plus = button("+ 0.1", self.offset.stepUp)
        self.restore = button("还原建议", self._restore)
        self.uniform = button("偏移应用到全部", self._spread)
        root.addLayout(row(self.back, self.play, self.forward, self.step_toggle, self.replay,
                           None, self.audio, self.captions))
        self.offset_bar = QWidget()
        adjustments = row(QLabel("B 偏移"), self.minus, self.offset, self.plus, self.restore, self.uniform)
        adjustments.setContentsMargins(0, 0, 0, 0)
        self.offset_bar.setLayout(adjustments)
        root.addLayout(row(self.seek_steps, None, self.offset_bar))
        self.panel = QGroupBox("时间轴匹配")
        box = QVBoxLayout(self.panel)
        box.setSpacing(4)
        self.counts = QLabel()
        self.rescan = button("自动匹配", self._scan)
        self.rescan.setToolTip("抽查全片画面并生成建议点。可撤销并恢复匹配前的时间轴。")
        self.undo_scan = button("撤销自动匹配", self._undo_scan)
        self.undo_scan.setToolTip("恢复上次自动匹配前的时间轴，放弃此后的修改")
        self.next_issue = button("下一处待核对 →", self._next_issue)
        box.addLayout(row(self.counts, None, self.undo_scan, self.rescan, self.next_issue))
        box.addWidget(self.rail)
        self.where = QLabel()
        self.add = button("＋ 新增匹配点", self._add)
        self.delete = button("删除此点", self._delete)
        self.undo = button("撤销删除", self._undo)
        self.cut = QCheckBox("跳过此点到下一点的字幕")
        self.prev = button("‹", lambda: self._adjacent(-1))
        self.next = button("›", lambda: self._adjacent(1))
        box.addLayout(row(self.prev, self.where, self.next, None, self.add, self.delete, self.undo, self.cut))
        self.ratings = [button(text, partial(self._judge, text)) for text in ("吻合", "可接受", "不匹配")]
        for btn in self.ratings:
            btn.setCheckable(True)
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        box.addLayout(row(QLabel("我的判断"), *self.ratings, self.reason))
        root.addWidget(self.panel)
        self.confirmed = QWidget()
        bar = QHBoxLayout(self.confirmed)
        bar.setContentsMargins(0, 0, 0, 0)
        self.summary = QLabel()
        self.edit = button("重新匹配", self._edit)
        bar.addWidget(self.summary, 1)
        bar.addWidget(self.edit)
        root.addWidget(self.confirmed)
        self.settings = QWidget()
        opts = QVBoxLayout(self.settings)
        opts.setContentsMargins(0, 0, 0, 0)
        self.language = QComboBox()
        for code, name in tr["Language"].items():
            self.language.addItem(name, code)
        self.area = QComboBox()
        self.area.setAccessibleName("字幕提取区域")
        self.area.setToolTip("直接拖动 A 画面上的绿色提取框，或在此选择预设区域")
        self.area.addItem("底部 30%", (.7, 1., 0., 1.))
        self.area.addItem("顶部 30%", (0., .3, 0., 1.))
        self.area.addItem("全画面", (0., 1., 0., 1.))
        self.area.addItem("自定义选区", DEFAULT_CUSTOM_AREA)
        self.custom_area = self.area.count()-1
        self.area.addItem("未选区 · 拖动画框", ())
        self.erase = button("清除选框", self._clear_region)
        self.ocr_engine = QComboBox()
        self.ocr_engine.setAccessibleName("OCR 识别引擎")
        for code, name in ENGINES.items():
            self.ocr_engine.addItem(name, code)
        self.ocr_engine.setToolTip("只设置当前任务的画面识别引擎。")
        self.compare_ocr = button("对比识别效果…", self._compare_ocr)
        self.vision_hint = QLabel("精准识别 · 系统调度")
        self.ocr_mode = QComboBox()
        for code in config.mode.validator.options:
            self.ocr_mode.addItem("OCR · "+tr["Mode"][code], code)
        self.txt = QCheckBox("另存 TXT")
        self.subtitle_source = SubtitleSource()
        opts.addWidget(self.subtitle_source)
        self.default = QCheckBox("默认显示")
        self.default.setToolTip("勾选后，新增字幕中排在最前的一条默认显示。")
        self.keep = QCheckBox("另存 SRT")
        self.style_toggle = button("字幕样式 ▸", self._toggle_style)
        self.style_toggle.setCheckable(True)
        self.styles = SubtitleStylePanel()
        self.styles.hide()
        self.bilingual = QCheckBox("双语字幕")
        self.bilingual.setToolTip("自动区分上下两种语言，支持每种语言多行，无需分别画框。")
        self.edit_band = combo(["上方样式", "下方样式"])
        self.edit_band.setAccessibleName("当前编辑的字幕样式")
        self.band_output = QComboBox()
        for key, label in MODES.items():
            self.band_output.addItem(label, key)
        self.lower_language = QComboBox()
        for code, name in tr["Language"].items():
            self.lower_language.addItem(name, code)
        self.dual_options = QWidget()
        band_row = row(QLabel("输出"), self.band_output, self.edit_band,
                       QLabel("自动分组 · 上下两种语言都可以有多行。"), None)
        band_row.setContentsMargins(0, 0, 0, 0)
        self.dual_options.setLayout(band_row)
        self.lower_label = QLabel("下方语言")
        self.lower_styles = SubtitleStylePanel()
        self.lower_styles.keep_ass.toggled.connect(self.styles.keep_ass.setChecked)
        self.styles.keep_ass.toggled.connect(self.lower_styles.keep_ass.setChecked)
        self.band_hint = QLabel()
        self.band_hint.setWordWrap(True)
        self.language_label = QLabel("字幕语言")
        opts.addLayout(row(self.bilingual, self.language_label, self.language, self.lower_label,
                           self.lower_language, self.area, self.erase, None, self.style_toggle))
        self.ocr_options = QWidget()
        engine_row = row(QLabel("识别引擎"), self.ocr_engine, self.ocr_mode, self.vision_hint,
                         self.compare_ocr, None)
        engine_row.setContentsMargins(0, 0, 0, 0)
        self.ocr_options.setLayout(engine_row)
        opts.addWidget(self.ocr_options)
        opts.addWidget(self.dual_options)
        opts.addWidget(self.band_hint)
        opts.addWidget(self.styles)
        opts.addWidget(self.lower_styles)
        self.ass_note = QLabel()
        self.ass_note.setWordWrap(True)
        opts.addWidget(self.ass_note)
        self.format = combo(["跟随目标视频 B", "MP4", "MKV"])
        self.basename = QLineEdit()
        self.basename.setClearButtonEnabled(True)
        self.directory = button("输出目录…", self._pick_folder)
        self.reset_folder = button("恢复默认", self._reset_folder)
        self.reset_folder.setToolTip("恢复设置中的默认输出目录")
        self.open_output = button("打开目录", self._open_folder)
        opts.addLayout(row(self.format, self.extract_format, self.basename, self.default, self.keep,
                           self.txt, self.directory, self.reset_folder, self.open_output))
        root.addWidget(self.settings)
        self.activity = QWidget()
        activity = QHBoxLayout(self.activity)
        activity.setContentsMargins(0, 0, 0, 0)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedSize(240, 116)
        self.preview.hide()
        activity.addWidget(self.preview)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFixedHeight(116)
        self.log.hide()
        activity.addWidget(self.log, 1)
        self.activity.hide()
        layout.addWidget(self.activity)
        self.log_toggle = button("运行日志 ▸", self._toggle_log)
        self.log_toggle.setCheckable(True)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(12)
        layout.addWidget(self.progress)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.note)
        self.cancel = button("取消", self._cancel)
        self.steps = [button(name, partial(self._single, i)) for i, name in enumerate(
            ["单独提取", "单独对齐", "单独封装"])]
        self.start = button("确认匹配并开始", self._start)
        self.start.setDefault(True)
        self.start.setStyleSheet("QPushButton:enabled{background:#087cf0;color:white;border-radius:6px;"
                                 "padding:6px 16px;font-weight:bold}")
        self.queue.start.setStyleSheet(self.start.styleSheet())
        self.output = QLabel()
        self.output.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.output.setTextFormat(Qt.PlainText)
        self.enqueue = button("仅加入队列", self._enqueue)
        layout.addLayout(row(self.log_toggle, self.output, *self.steps, self.cancel, self.enqueue, self.start))

    def _connect(self):
        for clip in (self.a, self.b):
            clip.selected.connect(partial(self._replace, clip))
            clip.ready.connect(self._ready)
            clip.failed.connect(self._note)
            clip.toggle.connect(self._toggle)
        self.a.multiple.connect(self._batch_files)
        self.a.picture.box.cleared.connect(self._clear_region)
        self.a.picture.box.drag_started.connect(self._pause)
        self.a.picture.box.changed.connect(self._draw_region)
        self.a.scrubbed.connect(self._browse)
        self.b.scrubbed.connect(self._scrub_b)
        self.rail.selected.connect(self._select)
        self.rail.preview.connect(self._browse)
        self.b.player.positionChanged.connect(self._show_cue)
        self.a.player.positionChanged.connect(self._show_cue)
        self.captions.toggled.connect(self._show_cue)
        self.styles.changed.connect(self._change_style)
        self.lower_styles.changed.connect(self._change_style)
        self.bilingual.toggled.connect(self._invalidate_raw)
        self.band_output.currentIndexChanged.connect(self._band_output_changed)
        self.edit_band.currentIndexChanged.connect(self._refresh)
        self.lower_language.currentIndexChanged.connect(self._invalidate_raw)
        self.offset.valueChanged.connect(self._adjust)
        self.audio.currentIndexChanged.connect(self._audio)
        self.cut.clicked.connect(self._cut)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.method.currentIndexChanged.connect(self._mode_changed)
        self.extract_format.currentIndexChanged.connect(self._refresh)
        self.language.currentIndexChanged.connect(self._invalidate_raw)
        self.area.currentIndexChanged.connect(self._invalidate_raw)
        self.area.activated.connect(self._area_selected)
        self.ocr_mode.currentIndexChanged.connect(self._invalidate_raw)
        self.ocr_engine.currentIndexChanged.connect(self._invalidate_raw)
        config.saveDirectory.valueChanged.connect(self._refresh)
        config.queueByDefault.valueChanged.connect(self._refresh)
        for item in (config.language, config.mode, config.ocrEngine, config.generateTxt):
            item.valueChanged.connect(self._defaults)
        self.subtitle_source.changed.connect(self._invalidate_raw)
        self.subtitle_source.detected.connect(self._tracks_ready)
        self.format.currentIndexChanged.connect(self._refresh)
        self.basename.textChanged.connect(self._refresh)

    def _note(self, text):
        self.note.setText(text)
        self.note.setToolTip(text)

    def _defaults(self):
        if self.editor_job or self.edit_item:
            return
        setting = self.sender()
        if setting == config.language:
            self.language.setCurrentIndex(self.language.findData(setting.value))
        elif setting == config.ocrEngine:
            if not (self.a.path or self.b.path or self.external):
                self.ocr_engine.setCurrentIndex(self.ocr_engine.findData(setting.value))
        elif setting == config.mode:
            self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(setting.value))
        elif setting == config.generateTxt:
            self.txt.setChecked(setting.value)

    def _toggle_log(self):
        show = self.log_toggle.isChecked()
        self.log.setVisible(show)
        self.log_toggle.setText("运行日志 ▾" if show else "运行日志 ▸")
        self.activity.setVisible(show or not self.preview.isHidden())

    def _log(self, message):
        self.log.appendPlainText(f"{datetime.now():%H:%M:%S}  {message}")

    def _open_batch(self):
        self._pause()
        paths, _ = QFileDialog.getOpenFileNames(self, "按当前选区批量提取", import_directory(),
            "视频 (*.mov *.mp4 *.mkv *.m4v *.avi *.webm *.flv *.ts *.m2ts *.wmv);;所有文件 (*)")
        if paths:
            self._batch_files([Path(p) for p in paths])

    def _batch_files(self, paths):
        if self.editor_job or self.edit_item:
            return
        if self._band_problem():
            self._note(self._band_problem())
            return
        if self._embedded() and not self.subtitle_source.selected():
            self._note("请先勾选需要的内封字幕轨。")
            return
        if not self._band_settings() and not self._region() and not self._embedded():
            self._note("请先在 A 画面选取字幕位置。")
            return
        files = list(dict.fromkeys(p for p in paths if p.is_file() and p.suffix.lower() not in (".srt", ".ass")))
        if not files:
            self._note("请选择需要提取的视频。")
            return
        remember_import(files[-1])
        plans = []
        for path in files:
            dest = self.folder or self._default_folder() or path.parent
            target = dest/(path.stem+"."+self.extract_format.currentText().lower())
            plans.append(self._snapshot(Operation.EXTRACT, path, None, None, (), target, batch=True))
        self.queue.add_batch(plans)
        if self.appending:
            self._show_queue()
            self._start_queue()
            return
        self._show_queue()
        source = "使用所选内封字幕轨，轨道不一致时请逐项编辑。" if plans[0].embedded else "使用当前提取框，可逐项编辑或复用提取框。"
        self._note(f"已添加 {len(plans)} 项提取任务，{source}"
                   + ("编辑其他项前，请先处理当前草稿。" if self.queue.has_draft else ""))

    @staticmethod
    def _default_folder():
        return Path(config.saveDirectory.value) if config.saveDirectory.value else None

    def _destination(self):
        path = self.target or self.source
        return self.folder or self._default_folder() or (path.parent if path else Path.home())

    def _filename(self):
        stem = self.basename.text().strip() or self.basename.placeholderText()
        if self.operation == Operation.EXTRACT:
            return stem+"."+self.extract_format.currentText().lower()
        if self.operation == Operation.SYNC:
            return stem+(self.external.suffix.lower() if self.external else ".srt")
        ext = self.format.currentText().lower() if self.format.currentIndex() else (
            self.b.path.suffix[1:] if self.b.path else "")
        return f"{stem}.{ext}"

    def _pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "输出目录", str(self._destination()))
        if path:
            self.folder = Path(path)
            self._refresh()

    def _reset_folder(self):
        self.folder = None
        self._refresh()

    def _open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._destination())))

    def _pick_srt(self):
        name, _ = QFileDialog.getOpenFileName(self, "选择字幕文件", import_directory(),
                                              "字幕 (*.srt *.ass *.SRT *.ASS)")
        if name:
            self._set_srt(Path(name))

    def _set_srt(self, path):
        if path:
            try:
                read_subtitle(path)
            except (ValueError, OSError) as exc:
                self._note(str(exc))
                return
            remember_import(path)
        self.external = path
        self.cue_path = None
        self._invalidate_raw()
        self._note((self._block() or self._instructions()) if path else "已移除字幕。")

    def _invalidate_raw(self):
        self.raw = self.external
        self.synced = self.result = None
        self._refresh()

    def _replace(self, clip, path):
        if self.editor_job:
            return
        if path and path.suffix.lower() in (".srt", ".ass"):
            self._set_srt(path)
            return
        other = self.a if clip is self.b else self.b
        if (path and other.path and self.operation not in (Operation.EXTRACT, Operation.MUX)
                and path.resolve() == other.path.resolve()):
            self._note("两侧是同一个文件，请选择另一个版本。")
            return
        if path and path == clip.path and clip.duration:
            remember_import(path)
            return
        self._reset_pair()
        if clip is self.a:
            if clip.path and self.operation in (Operation.AUTO, Operation.MANUAL):
                self.external = None
            self.raw = self.external
        else:
            self.basename.clear()
        if clip is self.a:
            self.subtitle_source.load(path)
        clip.load(path, imported=True)
        self._note("正在载入视频…" if path else "已移除视频。")
        self._refresh()

    def _reset_pair(self):
        self.restoring = None
        self._pause()
        self.locked = False
        self.rail.points = []
        self.rail.index = -1
        self.rail.cursor_ms = 0
        self.before_scan = None
        self.removed = self.synced = self.result = None
        self.cut_count = 0
        with QSignalBlocker(self.offset):
            self.offset.setValue(0)

    def _swap(self):
        a, b = self.a.path, self.b.path
        self._reset_pair()
        self.raw = self.external = None
        self.basename.clear()
        self.subtitle_source.load(b)
        self.a.load(b)
        self.b.load(a)
        self._refresh()

    def _tracks_ready(self):
        if self.restoring:
            self._ready()
        else:
            self._refresh()

    def _ready(self):
        if self.restoring:
            plan = self.restoring
            if (plan.embedded or plan.prefer) and self.subtitle_source.probe:
                return
            if (plan.target and not self.b.duration) or (plan.source and not self.a.duration):
                return
            self.restoring = None
            for clip, idx in zip((self.a, self.b), plan.audio_tracks):
                if clip.track.findData(idx) < 0:
                    clip.track.addItem(f"音轨 {idx+1} 不可用", idx)
                clip.track.setCurrentIndex(clip.track.findData(idx))
            if plan.operation == Operation.EXTRACT or (self.a.duration, self.b.duration) == (plan.source_duration, plan.duration):
                if self.visual:
                    self.rail.duration = self.a.duration
                    self.rail.points = list(deepcopy(plan.points))
                    self._select(0)
                else:
                    self.offset.setValue(plan.points[0].offset/1000 if plan.points else 0)
                    self._refresh()
                self._note("已载入任务设置。保存修改后，任务仍在原来的位置。")
                return
        self._note(self._instructions())
        self._refresh()

    def _scan(self):
        if self.editor_job or not self.visual or self.locked or not (self.a.duration and self.b.duration):
            return
        self._pause()
        self._launch("scan", partial(scan, self.a.path, self.b.path, self.a.duration, self.b.duration))

    def _undo_scan(self):
        self._pause()
        points, index, self.removed, a_ms, b_ms = self.before_scan
        self.before_scan = None
        self.rail.points, self.rail.index = points, index
        self.rail.cursor_ms = a_ms
        self.a.seek(a_ms)
        self.b.seek(b_ms)
        self._refresh()
        self._note("已恢复自动匹配前的时间轴。" if points else self._instructions())

    def _audio(self):
        self.a.listen(self.audio.currentIndex() == 1)
        self.b.listen(self.audio.currentIndex() == 2)

    def _load_cues(self):
        path = self.synced or self.raw
        if self.operation in (Operation.SYNC, Operation.MUX, Operation.SYNC_MUX):
            path = self.external
        elif self.operation == Operation.EXTRACT:
            path = None
        path = media.files(path)[0]
        if path != self.cue_path:
            self.cue_path = path
            try:
                if path and path.suffix.lower() == ".ass":
                    self.cues = AssDocument(path).text_cues(regions=bool(self._band_settings()))
                else:
                    self.cues = read_subtitle(path) if path else []
            except (ValueError, OSError) as exc:
                self.cues = []
                self._note(str(exc))
        self.captions.setVisible(bool(self.cues and self.b.path))
        self._show_cue()

    def _toggle_style(self):
        expanded = self.style_toggle.isChecked()
        self.style_toggle.setText("字幕样式 ▾" if expanded else "字幕样式 ▸")
        self._refresh()

    def _change_style(self, value):
        self.b.picture.subtitle_style = self.styles.value
        self._update_block_styles()
        self.b.picture.update()
        self.result = None
        if self.synced:
            self._note("样式已调整，重新封装即可应用。已对齐的字幕可继续使用。")

    def _show_cue(self):
        text = ""
        blocks = None
        if self.cues and self.captions.isChecked() and self.b.path:
            pos = self.b.player.position()
            if self.operation != Operation.MUX and self.cue_path != media.files(self.synced)[0]:
                if self.dual:
                    pos = self.a.player.position()
                elif not self.audio_sync:
                    pos -= round(self.offset.value()*1000)
            i = bisect_right(self.cues, pos, key=lambda sub: sub.start.ordinal)-1
            if i >= 0 and pos < self.cues[i].end.ordinal:
                text = self.cues[i].text_without_tags
                blocks = getattr(self.cues[i], "blocks", None)
        sample = (self.style_toggle.isChecked() and not self.style_toggle.isHidden()
                  and self.ass_note.isHidden() and not self.playing
                  and (not self.cues or self.captions.isChecked()))
        if (text != self.b.picture.subtitle or sample != self.b.picture.show_sample
                or blocks != self.b.picture.blocks):
            self.b.picture.show_sample = sample
            self.b.picture.blocks = blocks
            self.b.picture.subtitle = text
            self.b.picture.update()

    def _pause(self):
        self.playing = False
        self.replay_from = None
        self.clock.stop()
        for c in (self.a, self.b):
            if c.duration:
                c.player.pause()
        if self.b.player.playbackRate() != 1:
            self.b.player.setPlaybackRate(1)
        self.play.setText("▶ 联动播放" if self.dual else "▶ 播放")
        self._show_cue()

    def _toggle(self):
        if self.playing:
            self._pause()
            if self.visual:
                ms = self.a.player.position()
                self.a.seek(ms)
                self.b.seek(mapped_time(self.rail.points, ms))
                self.rail.cursor_ms = ms
            self._refresh()
            return
        if self.editor_job or not self.play.isEnabled():
            return
        if self.visual:
            ms = self.a.player.position()
            if ms >= self.a.duration-25 or mapped_time(self.rail.points, ms) >= self.b.duration-25:
                ms = 0
                self.a.seek(ms)
            self._follow_b(ms, anchor=True)
            self.a.player.play()
        else:
            for clip in (self.a, self.b):
                if clip.duration and not clip.isHidden():
                    clip.player.play()
        self.playing = True
        self._show_cue()
        self.play.setText("暂停")
        self.clock.start()

    def _replay(self):
        self._pause()
        if self.point:
            self._select(self.rail.index)
        self.replay_from = self.a.player.position()
        self._toggle()

    def _toggle_steps(self):
        expanded = self.step_toggle.isChecked()
        self.step_toggle.setText("步长 ▾" if expanded else "步长 ▸")
        self.seek_steps.setVisible(expanded)
        if not expanded:
            self.play.setFocus()

    def _step_labels(self):
        self.back.setText(f"← 快退 {self.seek_steps.backward.value():g} 秒")
        self.forward.setText(f"快进 {self.seek_steps.forward.value():g} 秒 →")

    def _precise_jump(self, direction, delta):
        master = self.a if self.source else self.b
        if delta is None:
            self._pause()
            fps = master.player.metaData().value(QMediaMetaData.VideoFrameRate) or 0
            if fps <= 0:
                self._note("无法获取视频帧率。")
                return
            delta = 1000/fps
        self._jump(direction, delta)

    def _jump(self, direction, delta=None):
        if self.editor_job or not self.play.isEnabled():
            return
        step = self.seek_steps.forward if direction > 0 else self.seek_steps.backward
        master = self.a if self.source and self.a.duration else self.b
        if delta and delta < 1000:
            frame = round(master.player.position()/delta) + direction
            ms = round(frame*delta)
        else:
            ms = master.player.position() + direction * round(delta or step.value()*1000)
        ms = max(0, min(master.duration, ms))
        # 跳转取消限时重播；播放中继续播放，暂停时保持暂停。
        self.replay_from = None
        if ms == master.duration:
            self._pause()
        if master is self.a:
            self._seek_preview(ms, snap=False)
        else:
            self.b.seek(ms)

    @staticmethod
    def _frame_time(clip):
        # 跳转后解码器可能暂时仍显示旧帧，此时优先使用新位置。
        position = clip.player.position()
        pts = clip.sink.videoFrame().startTime()
        if pts >= 0 and abs(pts/1000-position) < 100:
            return round(pts/1000)
        return position

    def _follow_b(self, ms, *, anchor=False):
        """A 是主时钟。起播、跳转和越过删减区时立即对齐，其余时间让 B 连续解码。"""
        target, rate = mapped_position(self.rail.points, ms)
        player = self.b.player
        if target < 0 or target >= self.b.duration or rate == 0:
            if player.isPlaying():
                player.pause()
            if player.position() != max(0, min(target, self.b.duration)):
                self.b.seek(target)
            return

        # 尚未核对的倒序点不能交给播放器倒放，导出前仍需通过 validate。
        rate = rate if rate > 0 else 1.0
        if abs(player.playbackRate()-rate) > 1e-6:
            player.setPlaybackRate(rate)
        now = monotonic()
        start = not player.isPlaying()
        if anchor or start:
            if player.position() != target:
                self.b.seek(target)
            self.last_sync = now
            self.drift_since = None
            if start:
                player.play()
            return

        # 两个播放器的 position 更新并不同步。用解码帧时间判断持续偏差，
        # 避免高码率视频还未完成上一次定位就被下一次定位打断。
        drift = target - self._frame_time(self.b)
        if abs(drift) <= 50 or now-self.last_sync < .45:
            self.drift_since = None
        elif self.drift_since is None:
            self.drift_since = now
        elif now-self.drift_since >= .12:
            self.b.seek(target)
            self.last_sync = now
            self.drift_since = None

    def _preview_times(self, ms):
        target, rate = mapped_position(self.rail.points, ms)
        hint = "（等待片头）" if target < 0 else "（跳过删减段）" if rate == 0 else ""
        self.where.setText(f"A {stamp(ms)} → B {stamp(self.b.player.position())}{hint}")
        if not self.playing or not self.offset.hasFocus():
            with QSignalBlocker(self.offset):
                self.offset.setValue((target-ms)/1000)

    def _tick(self):
        ms = self._frame_time(self.a) if self.visual else self.a.player.position()
        if self.visual:
            self._follow_b(ms)
            self._preview_times(ms)
            self.rail.cursor_ms = ms
            self.rail.update()
        if self.replay_from is not None and ms-self.replay_from >= 5000:
            self._browse(self.replay_from)
        elif any(c.duration and c.player.position() >= c.duration-25 for c in (self.a, self.b) if not c.isHidden()):
            self._pause()
            self._refresh()

    def _select(self, index):
        self._pause()
        self.rail.index = index
        self.rail.cursor_ms = self.point.source
        self.a.seek(self.point.source)
        self.b.seek(self.point.target)
        self._refresh()

    def _browse(self, ms):
        self._pause()
        self._seek_preview(ms)

    def _seek_preview(self, ms, *, snap=True):
        self.rail.index = -1
        if self.visual and not self.locked:
            for i, p in enumerate(self.rail.points):
                if p.source == ms or (snap and abs(p.source-ms) < 10):
                    self.rail.index = i
                    ms = p.source
                    break
        self.a.seek(ms)
        self.rail.cursor_ms = ms
        if self.visual and self.playing:
            self._follow_b(ms, anchor=True)
        elif self.dual:
            self.b.seek(mapped_time(self.rail.points, ms) if self.visual else ms)
        self._refresh()

    def _scrub_b(self, ms):
        self._pause()
        if self.visual and not self.locked:
            self._adjust((ms-self.a.player.position())/1000)
        elif self.visual:
            # 已确认的时间轴单调递增。拖动 B 时反查 A，避免一起播放时跳回旧位置。
            source = bisect_right(range(self.a.duration+1), ms,
                                  key=lambda t: mapped_time(self.rail.points, t)) - 1
            self._seek_preview(max(0, source), snap=False)
        else:
            self.b.seek(ms)

    def _add(self):
        self._pause()
        ms = self.a.player.position()
        for i, p in enumerate(self.rail.points):
            if abs(p.source-ms) < 10:
                self._select(i)
                return
        self._insert(Point(ms, self.b.player.position()))

    def _insert(self, p):
        self.rail.points.append(p)
        self.rail.points.sort(key=lambda q: q.source)
        i = self.rail.points.index(p)
        if i:
            self.rail.points[i-1].skip_until_next = False
        self._select(i)

    def _delete(self):
        self.removed = self.rail.points.pop(self.rail.index)
        if self.rail.index:
            self.rail.points[self.rail.index-1].skip_until_next = False
        self.rail.index = -1
        self._browse(self.removed.source)

    def _undo(self):
        p, self.removed = self.removed, None
        p.skip_until_next = False
        self._insert(p)

    def _adjust(self, seconds):
        if not self.dual:
            self.synced = self.result = None
            self._refresh()
            return
        self._pause()
        # 联动播放后拖动 B 或微调偏移，都应在当前画面校时。
        if self.point and abs(self.point.source-self.a.player.position()) >= 10:
            self.rail.index = -1
        if not self.point:
            self._add()
        delta = round(seconds*1000)
        p = self.point
        p.adjust(max(0, min(p.source+delta, self.b.duration)))
        self.b.seek(self.a.player.position()+p.offset)
        self._refresh()
        self._note(self._block() or "请核对当前画面。")

    def _spread(self):
        value = self.point.offset
        for p in self.rail.points:
            p.adjust(max(0, min(p.source+value, self.b.duration)))
        self._select(self.rail.index)

    def _restore(self):
        self.point.adjust(self.point.suggested)
        self._select(self.rail.index)

    def _judge(self, text):
        self._pause()
        if not self.point:
            self._add()
        self.point.judge(text)
        self._refresh()
        self._note(self._block() or "匹配已通过，确认后即可开始。")

    def _cut(self, checked):
        self.point.skip_until_next = checked
        self._refresh()

    def _next_issue(self):
        n = len(self.rail.points)
        for step in range(1, n+1):
            i = (self.rail.index+step) % n
            if self.rail.points[i].status != Status.MATCH:
                self._select(i)
                return

    def _adjacent(self, step):
        self._select((self.rail.index+step) % len(self.rail.points))

    def _edit(self):
        self._pause()
        self.locked = False
        self.synced = self.result = None
        self._select(max(0, self.rail.index))
        self._note("重新确认后将应用新时间轴，已提取的原稿仍可使用。")

    def _block(self):
        if self.visual and not self.locked:
            if not self.rail.points:
                return self._instructions()
            try:
                validate(self.rail.points, self.b.duration)
            except ValueError as exc:
                return str(exc)
        return ""

    def _band_output_changed(self):
        mode = self.band_output.currentData()
        if mode in ("upper", "lower"):
            self.edit_band.setCurrentIndex(int(mode == "lower"))
        self._invalidate_raw()

    def _embedded(self):
        return (self.subtitle_source.embedded.isChecked()
                and self.operation in (Operation.AUTO, Operation.MANUAL, Operation.EXTRACT)
                and (self.operation == Operation.EXTRACT or not self.external))

    def _band_settings(self):
        if (self._embedded() or not self.bilingual.isChecked()
                or self.operation not in (Operation.AUTO, Operation.MANUAL, Operation.EXTRACT)
                or (self.external and self.operation != Operation.EXTRACT)):
            return None
        return Bilingual(self.band_output.currentData(),
                         self.lower_language.currentData(), self.lower_styles.value)

    def _band_problem(self):
        settings = self._band_settings()
        if settings:
            try:
                settings.validate(self.dual_area)
            except ValueError as exc:
                return str(exc)
        return ""

    def _update_block_styles(self):
        settings = self._band_settings()
        styles = None
        if settings:
            styles = (self.styles.value if settings.mode != "lower" else None,
                      settings.lower_style if settings.mode != "upper" else None)
        if self.b.picture.block_styles != styles:
            self.b.picture.block_styles = styles
            self.b.picture.update()

    def _refresh(self):
        busy = self.editor_job is not None
        listing = not self.queue.isHidden()
        draft = bool(self.a.path or self.b.path or self.external or self.basename.text())
        updating = self.edit_item is not None
        self.show_queue.setText(f"任务列表 ({self.queue.table.topLevelItemCount()})")
        loading = any(c.path and not c.duration for c in (self.a, self.b))
        self.show_queue.setEnabled(not busy and not updating and (not loading or bool(self.queue_job)))
        self.reset_draft.setVisible(draft or updating)
        self.reset_draft.setText("取消编辑" if updating else "清空草稿")
        self.reset_draft.setEnabled(not busy)
        self.queue.busy = self.queue_job is not None or (updating and self.appending)
        self.manual_option.setEnabled(not self.queue.busy)
        self.manual_option.setToolTip("分步执行需要等队列结束。可选择单项操作追加到队尾。" if self.queue.busy else "")
        self.background_status.setVisible(self.appending and not listing)
        if listing:
            self.queue.back.setEnabled(self.queue.store.revision is not None and
                                       (not self.queue_job or not self.queue_job.stopping))
            self.queue.has_draft = draft
            self.queue.refresh()
        op = self.operation
        extracting = op == Operation.EXTRACT
        syncing = op in (Operation.SYNC, Operation.SYNC_MUX)
        exporting = op not in (Operation.EXTRACT, Operation.SYNC)
        dual, editing = self.dual, self.visual and not self.locked
        ready = bool(dual and self.a.duration and self.b.duration)
        self.method.setVisible(syncing)
        self.method.setEnabled(not busy)
        for clip in (self.a, self.b):
            clip.allow_audio = self.audio_sync
            clip.track.setVisible(bool(self.audio_sync and clip.duration))
        self.a.multi_import = extracting and not updating
        self.batch.setVisible(op in (Operation.AUTO, Operation.MANUAL, Operation.EXTRACT))
        self.batch.setEnabled(not busy and not updating and (extracting or not self.external))
        self.a.setVisible(op != Operation.MUX)
        self.b.setVisible(not extracting)
        self.swap.setVisible(not extracting and op != Operation.MUX)
        self.srt_btn.setVisible(not extracting)
        self.extract_format.setVisible(extracting)
        self.format.setVisible(exporting)
        self.default.setVisible(exporting)
        self.keep.setVisible(exporting)
        self.styles.keep_ass.setVisible(exporting)
        self.lower_styles.keep_ass.setVisible(exporting)
        show_area = op in (Operation.AUTO, Operation.MANUAL, Operation.EXTRACT)
        choose_source = show_area and (extracting or not self.external)
        embedded = self._embedded()
        self.subtitle_source.setVisible(bool(choose_source and self.a.path))
        editable = choose_source and not embedded
        self.language.setVisible(not embedded and op != Operation.SYNC)
        self.language_label.setVisible(not embedded and op != Operation.SYNC)
        bands = self._band_settings()
        lower = bool(bands and self.edit_band.currentIndex())
        self.bilingual.setVisible(editable)
        self.dual_options.setVisible(bool(bands))
        self.lower_label.setVisible(bool(bands))
        self.lower_language.setVisible(bool(bands))
        self.language_label.setText("上方语言" if bands else "字幕语言")
        self.band_output.model().item(self.band_output.findData("tracks")).setEnabled(not extracting)
        self.area.setVisible(editable and not bands)
        self._update_block_styles()
        self.a.zoom.setVisible(bool(editable and self.a.duration))
        region = self._region()
        self.erase.setText("恢复默认范围" if bands else "清除选框")
        self.erase.setVisible(editable and (not bands or region != DEFAULT_AREA))
        self.erase.setEnabled(bool(editable and region))
        vision = self.ocr_engine.currentData() == "vision"
        self.ocr_options.setVisible(editable)
        self.ocr_mode.setVisible(not vision)
        self.vision_hint.setVisible(vision)
        self.compare_ocr.setEnabled(bool(self.a.duration and region and not busy))
        self.compare_ocr.setToolTip("对比相同画面的识别文字，不写入任务列表" if self.a.duration and region
                                    else "请先载入 A 视频并选择字幕范围")
        self.a.picture.box.set_region(region if editable and self.a.duration else None)
        styled = exporting or (extracting and self.extract_format.currentIndex() == 1)
        self.edit_band.setVisible(bool(bands and bands.mode in ("both", "tracks") and styled and self.style_toggle.isChecked()))
        self.style_toggle.setVisible(styled)
        self.styles.setVisible(styled and self.style_toggle.isChecked() and not lower)
        self.lower_styles.setVisible(styled and self.style_toggle.isChecked() and lower)
        manual = op == Operation.MANUAL
        points, p = self.rail.points, self.point
        band_problem = self._band_problem()
        problem = band_problem or self._block()
        self.band_hint.setVisible(bool(bands))
        if bands:
            note = "播放器可切换两条字幕轨。勾选「默认显示」时优先显示上方语言。" if bands.mode == "tracks" else (
                "双语按原上下顺序显示。选择 ASS 或 MKV 可保留两套样式。" if bands.mode == "both" else
                "自动分组后仅保留所选语言和原有换行。")
            self.band_hint.setText(band_problem or note)
            self.band_hint.setStyleSheet("color:#d9534f" if band_problem else "")
        self._load_cues()
        for widget in (self.mode, self.a, self.b, self.settings, self.srt_btn,
                       self.clear_srt, self.panel, self.edit):
            widget.setEnabled(not busy)
        self.swap.setEnabled(ready and not busy)
        self.clear_srt.setVisible(bool(self.external) and not extracting)
        self.srt_name.setText(("A 时间轴 · " if self.source else "B 时间轴 · ")+self.external.name
                              if self.external and not extracting else "")
        self.srt_name.setToolTip(str(self.external or ""))
        self.area.setEnabled(editable)
        can_play = not listing and not busy and (ready if dual else bool((self.source and self.a.duration) or (self.target and self.b.duration)))
        for btn in (self.play, self.back, self.forward):
            btn.setEnabled(can_play)
        for key in (*self.jump_keys, self.space_key):
            key.setEnabled(can_play)
        if not self.playing:
            self.play.setText("▶ 联动播放" if dual else "▶ 播放")
        self.replay.setEnabled(not busy and ready)
        offset_only = not self.source and self.external and not self.audio_sync and op not in (Operation.MUX, Operation.EXTRACT)
        self.offset_bar.setVisible(editing or bool(offset_only))
        self.uniform.setVisible(editing)
        self.restore.setVisible(editing)
        self.restore.setEnabled(not busy and bool(p and p.target != p.suggested))
        self.uniform.setEnabled(not busy and bool(p) and not any(q.skip_until_next for q in points))
        for widget in self.minus, self.offset, self.plus:
            widget.setEnabled(not busy and ((editing and ready) or (not self.a.path and bool(self.external))))
        self.panel.setVisible(editing)
        self.confirmed.setVisible(self.locked and self.visual)
        self.summary.setText(f"✓ 已确认 {len(points)} 个匹配点 · 手动核对 {sum(bool(q.judgement) for q in points)} 个")
        self.rail.duration = max(1, self.a.duration)
        self.rail.update()
        if editing:
            counts = [sum(q.status == level for q in points) for level in Status]
            if points:
                self.counts.setText(f'{len(points)} 个匹配点　<span style="color:#139a72">●</span> 通过 {counts[0]}　'
                                    f'<span style="color:#dc930e">●</span> 待核对 {counts[1]}　'
                                    f'<span style="color:#dd544e">●</span> 不匹配 {counts[2]}')
            else:
                self.counts.setText("手动匹配 · 尚未添加匹配点")
            self.rescan.setEnabled(ready and not self.restoring)
            self.undo_scan.setVisible(self.before_scan is not None)
            self.next_issue.setEnabled(bool(counts[1]+counts[2]))
            self.prev.setEnabled(bool(points))
            self.next.setEnabled(bool(points))
            self.delete.setEnabled(bool(p))
            self.undo.setVisible(self.removed is not None)
            self.undo.setEnabled(not self.removed or all(abs(q.source-self.removed.source) >= 10 for q in points))
            self.cut.setEnabled(bool(p and (p.skip_until_next or self.rail.index < len(points)-1)))
            self.cut.setChecked(bool(p and p.skip_until_next))
            self._preview_times(self.a.player.position())
            self.add.setEnabled(ready and all(abs(q.source-self.a.player.position()) >= 10 for q in points))
            for btn in self.ratings:
                btn.setEnabled(bool(p) or (ready and not points))
                btn.setChecked(bool(p and p.judgement == btn.text()))
            self.reason.setText((p.judgement or p.reason) if p else
                                "点击时间轴预览，微调 B 或新增匹配点。" if points else
                                "点击「吻合」或「可接受」保存第一个匹配点。")
        stem = self.target.stem if self.target else "目标视频"
        if extracting:
            stem = self.source.stem if self.source else "字幕来源"
        else:
            stem += "_同步" if op == Operation.SYNC else "-C"
        self.basename.setPlaceholderText(stem)
        self.styles.set_format(self._filename().rsplit(".", 1)[-1].lower())
        self.lower_styles.set_format(self._filename().rsplit(".", 1)[-1].lower())
        if bands and bands.mode == "both" and exporting and not self._filename().lower().endswith(".mkv"):
            for panel in (self.styles, self.lower_styles):
                panel.hint.setText("当前视频格式会合并为多行纯文本。要保留两区样式，请选择 MKV 或勾选「另存 ASS」。")
        if embedded:
            formats = [track.codec for track in self.subtitle_source.selected()]
        else:
            formats = [self.raw.suffix.lower()[1:]] if self.raw and not bands and not extracting and not isinstance(self.raw, tuple) else []
        ass_input = "ass" in formats
        self.styles.use_source_style(ass_input and all(fmt == "ass" for fmt in formats))
        self.ass_note.setVisible(ass_input)
        if ass_input:
            if extracting:
                self.ass_note.setText("选择 ASS 可保留内封 ASS 的样式和特效。")
            elif op == Operation.SYNC or self._filename().lower().endswith(".mkv"):
                self.ass_note.setText("ASS 预览仅显示文本，导出保留原样式和特效。")
            else:
                self.ass_note.setText("当前容器将 ASS 转为文本字幕。选择 MKV 可保留原样式和特效，也可在「字幕样式」中勾选「另存 ASS」。")
        destination = self._destination()
        self.output.setText(str(destination/self._filename()) if self.target or extracting and self.source else str(destination))
        self.output.setToolTip(self.output.text())
        self.output.setVisible(not listing)
        self.reset_folder.setVisible(bool(self.folder))
        visible_job = self.queue_job if listing else self.editor_job
        self.progress.setVisible(visible_job is not None)
        self.cancel.setVisible(visible_job is not None)
        self.cancel.setText("停止队列" if listing else
                            "停止匹配" if busy and self.editor_job.stage == "scan" else "取消任务")
        self.cancel.setEnabled(bool(visible_job and not visible_job.stopping))
        for i, btn in enumerate(self.steps):
            btn.setVisible(manual and not listing and not updating)
            btn.setEnabled(not busy and not self.queue_job and not editing and (
                bool(self.a.duration) if i == 0 else bool(self.b.duration and self.raw) if i == 1
                else bool(self.b.duration and (self.synced or (self.external and not self.a.path)))))
        self.start.setVisible(not listing and not updating and (not manual or editing))
        self.enqueue.setVisible(not listing and (updating or (not self.appending and not manual)))
        self.enqueue.setText("保存修改" if updating else "仅加入队列")
        self.enqueue.setToolTip("保留原来的排队位置，按新设置执行。" if updating else
                                "保存本项设置，稍后在任务列表中开始执行。")
        self.mode.setEnabled(not busy and not updating)
        can_run = bool(self.b.duration and (ready if dual else self.external))
        if extracting:
            can_run = bool(self.a.duration)
        elif syncing:
            can_run = bool(can_run and self.external and (ready or not self.audio_sync))
        hint = ""
        if self.appending and not manual:
            label = "追加到队尾" if self.queue_job else "加入并开始队列"
            hint = "确认后按顺序自动执行，无需再次启动队列。"
        elif self.queue_by_default:
            pending = sum(item.state == "等待中" for item in self.queue.items)
            label = "加入并开始队列" + (f"（{pending+1} 项）" if pending else "")
            hint = "将当前任务加到队尾，按列表顺序执行所有等待中的任务。"
        elif op in (Operation.AUTO, Operation.MANUAL):
            label = ("确认匹配" if manual else "确认匹配并开始") if editing else (
                "确认字幕并封装" if not self.a.path else "开始迁移")
        else:
            label = ("确认并" if editing else "") + {
                Operation.EXTRACT: "提取字幕", Operation.SYNC: "同步时间轴",
                Operation.MUX: "直接封装", Operation.SYNC_MUX: "同步后封装"}[op]
        if choose_source and self.subtitle_source.probe and self.subtitle_source.saved:
            problem = "正在核对已选字幕轨。"
            self.steps[0].setEnabled(False)
        if embedded and not self.subtitle_source.selected():
            problem = "请至少勾选一条内封字幕轨。"
            self.steps[0].setEnabled(False)
        if band_problem or (editable and not bands and not self._region()):
            can_run = False
            self.steps[0].setEnabled(False)
        if not self.audio_sync and any(c.duration and not c.player.hasVideo()
                                       for c in (self.a, self.b) if not c.isHidden()):
            problem = "纯音频仅支持音轨同步，请更换视频或切换同步方式。"
            for step in self.steps:
                step.setEnabled(False)
        if op == Operation.SYNC_MUX and self.target and not self.b.player.hasVideo():
            problem = "封装需要目标视频 B。"
        self.start.setText(label)
        self.start.setEnabled(not busy and not problem and can_run and not self.restoring)
        self.start.setToolTip(problem or hint)
        self.enqueue.setEnabled(self.start.isEnabled() and not self.restoring)
        if editing and not listing and not busy and (problem.startswith("第 ") or "删减范围" in problem):
            self._note(problem)

    def _points(self):
        if self.dual:
            return tuple(deepcopy(self.rail.points))
        offset = round(self.offset.value()*1000)
        return (Point(max(0, -offset), max(0, offset), Status.MATCH),)

    def _output_path(self):
        name = self._filename()
        if Path(name).name != name or "\x00" in name:
            raise ValueError("视频名称不能包含路径。请用「输出目录」选择文件夹。")
        return self._destination()/name

    def _show_queue(self):
        self._pause()
        self.appending = False
        self.editor.hide()
        self.queue.show()
        self._refresh()
        if self.queue_job:
            self._set_progress(self.queue_percent)
            self._queue_status()
        else:
            self._note("当前草稿未加入队列，返回后可继续设置。" if self.queue.has_draft else "")

    def show_editor(self):
        if self.queue.store.revision is None or (self.queue_job and self.queue_job.stopping):
            return
        self.appending = self.queue_job is not None
        self.preview.hide()
        self._toggle_log()
        if not self.queue.has_draft and not self.edit_item:
            self._reset_task_options()
        self.queue.hide()
        self.editor.show()
        self._queue_status()
        self._refresh()
        self._note(self._block() or self._instructions())

    def _reset_task_options(self):
        """新任务只读取应用设置，导入目录和预览步长独立保留。"""
        self.folder = None
        self.dual_area = DEFAULT_AREA
        # 避免重置到一半时触发模式切换、预览和校验。
        with ExitStack() as stack:
            for control in (self.mode, self.method, self.extract_format, self.format, self.area,
                            self.language, self.ocr_mode, self.ocr_engine, self.bilingual, self.band_output,
                            self.lower_language, self.edit_band, self.styles, self.lower_styles):
                stack.enter_context(QSignalBlocker(control))
            for combo_box in (self.mode, self.method, self.extract_format, self.format, self.area,
                              self.band_output, self.edit_band):
                combo_box.setCurrentIndex(0)
            self.area.setItemData(self.custom_area, DEFAULT_CUSTOM_AREA)
            self.language.setCurrentIndex(max(0, self.language.findData(config.language.value)))
            self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(config.mode.value))
            self.ocr_engine.setCurrentIndex(self.ocr_engine.findData(config.ocrEngine.value))
            self.lower_language.setCurrentIndex(self.lower_language.findData("japan"))
            self.bilingual.setChecked(False)
            self.subtitle_source.ocr.setChecked(True)
            self.default.setChecked(True)
            self.keep.setChecked(False)
            self.txt.setChecked(config.generateTxt.value)
            for panel in (self.styles, self.lower_styles):
                panel.set_style(SubtitleStyle())
                panel.keep_ass.setChecked(False)
        self.b.picture.subtitle_style = self.styles.value
        self.style_toggle.setChecked(False)
        self.style_toggle.setText("字幕样式 ▸")
        self.audio.setCurrentIndex(0)
        self.captions.setChecked(True)

    def _clear_editor(self):
        self._reset_pair()
        self.edit_item = self.external = self.raw = self.cue_path = None
        self.cues = []
        self.subtitle_source.load(None)
        self.a.load(None)
        self.b.load(None)
        self.basename.clear()
        self._refresh()

    def _discard(self):
        updating = self.edit_item is not None
        resume = self.appending
        self._clear_editor()
        if updating:
            self._show_queue()
            if resume:
                self._start_queue()
        else:
            self._reset_task_options()
            self._refresh()
            self._note("已清空草稿，列表中的任务没有变化。")

    def _plan(self):
        op = self.operation
        output = self._output_path()
        if op not in (Operation.SYNC, Operation.EXTRACT) and output.suffix[1:].lower() not in media.CODECS:
            raise ValueError("当前容器不支持新增软字幕，请手动选择 MKV 或 MP4。")
        points = ()
        if op not in (Operation.MUX, Operation.EXTRACT) and not self.audio_sync:
            points = self._points()
            validate(points, self.b.duration)
        subtitle = None if op == Operation.EXTRACT else self.external
        if op == Operation.AUTO and not self._embedded() and not self._band_settings() and self.raw and not self.raw.is_relative_to(self.temp.name):
            subtitle = self.raw
        if subtitle:
            read_subtitle(subtitle)
        return self._snapshot(op, self.source, self.target, subtitle, points, output)

    def _snapshot(self, op, source, target, subtitle, points, output, *, batch=False):
        embedded = self.subtitle_source.selected() if self._embedded() and not subtitle else ()
        if self._embedded() and not embedded:
            raise ValueError("请至少勾选一条内封字幕轨。")
        bands = self._band_settings() if not subtitle else None
        if bands:
            bands.validate(self.dual_area)
            if op == Operation.EXTRACT and bands.mode == "tracks":
                bands = replace(bands, mode="both")
        return MigrationPlan(
            operation=op, audio_sync=self.audio_sync and not batch, source=source, target=target, subtitle=subtitle,
            duration=self.b.duration if target else 0, source_duration=self.a.duration if source and not batch else 0,
            mode=self.ocr_mode.currentData(), ocr_engine=self.ocr_engine.currentData(), keep_txt=self.txt.isChecked(),
            audio_tracks=(self.a.track.currentData(), self.b.track.currentData()),
            points=points, language=self.language.currentData(), area=tuple(self._region()) if not subtitle and not embedded else (), bilingual=bands,
            area_index=0 if bands else self.area.currentIndex(), prefer=False, embedded=embedded,
            default=self.default.isChecked(), keep=self.keep.isChecked(), style=self.styles.value,
            keep_ass=self.styles.keep_ass.isChecked(), folder=self.folder,
            basename="" if batch else self.basename.text(), format_index=self.format.currentIndex(), output=output)

    def _enqueue(self, *, start=False):
        if self.editor_job or not self.queue.isHidden() or not self.enqueue.isEnabled():
            return
        try:
            plan = self._plan()
        except (ValueError, OSError) as exc:
            self._note(str(exc))
            return
        start = start or self.appending
        self.queue.save(plan, self.edit_item)
        self._clear_editor()
        self._show_queue()
        if start:
            self._start_queue()

    def _edit_task(self):
        if self.queue.isHidden() or not self.queue.can_edit(self.queue.current):
            return
        if self.queue_job and self.queue_job.stopping:
            return
        self._reset_task_options()
        self.edit_item = self.queue.current
        plan = self.edit_item.plan
        self.mode.setCurrentText(plan.operation.value)
        self.method.setCurrentIndex(int(plan.audio_sync))
        if plan.operation == Operation.EXTRACT:
            self.extract_format.setCurrentText(plan.output.suffix[1:].upper())
        self.folder = plan.folder
        self.basename.setText(plan.basename)
        self.format.setCurrentIndex(plan.format_index)
        self.language.setCurrentIndex(self.language.findData(plan.language))
        if plan.bilingual:
            self.dual_area = plan.area
            self.band_output.setCurrentIndex(self.band_output.findData(plan.bilingual.mode))
            self.lower_language.setCurrentIndex(self.lower_language.findData(plan.bilingual.lower_language))
            self.lower_styles.set_style(plan.bilingual.lower_style)
            self.edit_band.setCurrentIndex(int(plan.bilingual.mode == "lower"))
        self.bilingual.setChecked(bool(plan.bilingual))
        if not plan.bilingual:
            if plan.area_index == self.custom_area and plan.area:
                self.area.setItemData(self.custom_area, plan.area)
            self.area.setCurrentIndex(plan.area_index)
        self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(plan.mode))
        self.ocr_engine.setCurrentIndex(self.ocr_engine.findData(plan.ocr_engine))
        self.txt.setChecked(plan.keep_txt)
        self.default.setChecked(plan.default)
        self.keep.setChecked(plan.keep)
        self.styles.set_style(plan.style)
        self.styles.keep_ass.setChecked(plan.keep_ass)
        self.external = self.raw = plan.subtitle
        self.restoring = plan
        self.show_editor()
        self._note("正在载入任务…")
        self.subtitle_source.load(plan.source, plan)
        self.a.load(plan.source)
        self.b.load(plan.target)
        self._refresh()

    def _start_queue(self):
        # 仅在上一个队列线程结束后取下一项。编辑器可以同时预览或扫描另一对视频。
        if self.queue_job or (self.editor_job and self.editor_job.stage != "scan"):
            return
        item = self.queue.next_task(held=self.edit_item)
        if not item:
            self._refresh()
            if not self.queue.retry_storage.isHidden():
                self._note("队列尚未保存，已暂停启动新任务。")
            elif self.queue.isHidden():
                self.background_status.setText(
                    "已轮到当前任务，保存修改或取消编辑后队列将继续。" if self.edit_item else
                    "队列已结束。确认新任务后会自动开始。")
                self.background_status.setToolTip(self.queue.summary.text())
            else:
                self._note("队列执行结束。"+self.queue.summary.text())
            return
        plan = item.plan
        self._log(f"开始 · {plan.operation.value} · {plan.source or plan.target}")
        self.queue_job = Job("queue", partial(self.queue.store.run, item.uid, plan))
        self.queue_job.progress.connect(self._queue_progress)
        self.queue_job.finished.connect(self._queue_complete)
        self._queue_progress(-1, "正在准备任务…")
        if not self.queue.isHidden():
            self._refresh()
        self.queue_job.start()

    def _queue_complete(self):
        if not self.queue_job:
            return
        job, self.queue_job = self.queue_job, None
        job.deleteLater()
        self.preview.hide()
        self._toggle_log()
        self._log(job.error or f"完成 · {job.result[0]}")
        self.queue.complete(job.result, job.error, job.stopping, output_blocked=job.output_blocked)
        if job.stopping or job.output_blocked:
            self.appending = False
            self._refresh()
            self._note("队列已暂停。"+job.error if job.output_blocked
                       else "队列已停止。重新开始会按顺序执行剩余任务。")
        else:
            self._start_queue()

    def _start(self):
        if self.editor_job or self.edit_item or not self.queue.isHidden():
            return
        if self.operation != Operation.MANUAL and (self.appending or self.queue_by_default):
            self._enqueue(start=True)
            return
        if self.operation not in (Operation.AUTO, Operation.MANUAL):
            self._pause()
            try:
                plan = self._plan()
            except (ValueError, OSError) as exc:
                self._note(str(exc))
                return
            self.chain = False
            self.result = None
            self._launch("plan", plan.execute)
            return
        if self.dual:
            if self._block():
                self._note(self._block())
                return
            self.locked = True
            self._refresh()
            if self.operation == Operation.MANUAL:
                self._note("已保存当前匹配，请选择要执行的步骤。")
                return
        self.chain = True
        self._run_stage(0 if not self.raw else 1 if not self.synced else 2)

    def _single(self, index):
        if self.queue_job or self.editor_job:
            return
        self.chain = False
        self._run_stage(index)

    def _clear_region(self):
        if self._band_settings():
            self._draw_region(())
            return
        self.area.setCurrentIndex(self.area.count()-1)
        self.subtitle_source.ocr.setChecked(True)
        self._note("提取框已清除。请在 A 上拖动画框或选择预设区域。")

    def _area_selected(self, index):
        if not self.area.itemData(index):
            self._clear_region()

    def _draw_region(self, region):
        if self._band_settings():
            self.dual_area = tuple(region) or DEFAULT_AREA
            self._invalidate_raw()
            self._note(self._band_problem() or "将自动区分范围内的两种语言。")
            return
        with QSignalBlocker(self.area):
            self.area.setItemData(self.custom_area, tuple(region))
            self.area.setCurrentIndex(self.custom_area)
            self.subtitle_source.ocr.setChecked(True)
        self._invalidate_raw()
        self._note("已更新提取框，将使用 OCR 识别框内字幕。")

    def _compare_ocr(self):
        if not self.a.path or not self.a.duration or not self._region() or self.editor_job or self.comparison:
            return
        self._pause()
        bands = self._band_settings()
        languages = (self.language.currentData(),)
        if bands:
            languages += (bands.lower_language,)
        spec = Preview(self.a.path, self._frame_time(self.a), self.a.duration, tuple(self._region()),
                       languages, config.dropScore.value/100, config.subtitleAreaDeviationRate.value/100)
        current = "vision" if self.ocr_engine.currentData() == "vision" else self.ocr_mode.currentData()
        dialog = self.comparison = OcrPreview(spec, "accurate" if current == "auto" else current, self)
        try:
            if dialog.exec() and dialog.selection and self.a.path == spec.source:
                method = dialog.selection
                engine = "vision" if method == "vision" else "paddle"
                self.ocr_engine.setCurrentIndex(self.ocr_engine.findData(engine))
                if engine == "paddle":
                    self.ocr_mode.setCurrentIndex(self.ocr_mode.findData(method))
                self.subtitle_source.ocr.setChecked(True)
                self._note("本任务将使用 "+ENGINES[engine]+" 识别画面字幕。")
        finally:
            dialog.stop()
            dialog.deleteLater()
            self.comparison = None

    def _region(self):
        return self.dual_area if self._band_settings() else self.area.currentData()

    def _run_stage(self, index, *, continuing=False):
        self._pause()
        try:
            output = self._destination()
            language = self.language.currentData()
            if index == 0:
                raw = Path(self.temp.name)/"original.srt"
                for path in raw.parent.glob("original*"):
                    if path.suffix in (".ass", ".srt"):
                        path.unlink(missing_ok=True)
                target = None if self.chain else output/(self.a.path.stem+"_原稿.srt")
                bands = self._band_settings()
                fn = partial(prepare_subtitle, self.a.path, raw, target, language,
                             self._region(), False, embedded=self.subtitle_source.selected() if self._embedded() else (),
                             mode=self.ocr_mode.currentData(), txt=self.txt.isChecked(),
                             bilingual=bands, style=self.styles.value, ocr_engine=self.ocr_engine.currentData())
                self.raw = self.external = self.synced = self.result = None
            elif index == 1:
                points = self._points()
                suffix = media.files(self.raw)[0].suffix.lower()
                target = None if self.chain else output/(self.b.path.stem+"_同步"+suffix)
                fn = partial(retime, self.raw, Path(self.temp.name)/("aligned"+suffix), points,
                             self.b.duration, target, txt=self.txt.isChecked())
                self.synced = self.result = None
            else:
                if not self.synced:
                    self.chain = True
                    self._run_stage(1)
                    return
                fn = partial(media.mux, self.b.path, self.synced, self._output_path(), self.b.duration,
                             language, self.default.isChecked(), self.keep.isChecked(),
                             style=self.styles.value, keep_ass=self.styles.keep_ass.isChecked(),
                             keep_txt=self.txt.isChecked(), bilingual=self._band_settings(),
                             embedded=self.subtitle_source.selected() if self._embedded() else ())
                self.result = None
            self._launch(index, fn, output_dir=None if continuing else output)
        except (ValueError, OSError) as exc:
            self.chain = False
            self._note(str(exc))
            self._refresh()

    def _launch(self, stage, fn, *, output_dir=None):
        self.editor_job = Job(stage, fn, output_dir=output_dir, video=self.chain or stage == 2)
        self._log(f"开始 · {self.operation.value} · {self.source or self.target}")
        self.editor_job.progress.connect(self._progress)
        self.editor_job.finished.connect(self._complete)
        self._progress(-1, "正在准备任务…" if stage == "plan" else
                       "正在抽查两版画面…" if stage == "scan" else
                       ["正在准备字幕…", "正在应用时间轴…", "正在检查输出轨道…"][stage])
        self._refresh()
        self.editor_job.start()

    def _report(self, progress, text, *, background=False):
        if progress == media.LOG:
            self._log(text)
            return
        if progress == media.PREVIEW:
            if background:
                return
            pixmap = QPixmap()
            if pixmap.loadFromData(text):
                self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.preview.show()
                self.activity.show()
            return
        if progress < 0 or progress % 10 == 0:
            entry = text if progress < 0 else f"{text} · {progress}%"
            if entry != getattr(self, "_last_progress", None):
                self._last_progress = entry
                self._log(entry)
        if not background:
            self._set_progress(progress)
        return f"{text} · {progress}%" if progress >= 0 else text

    def _set_progress(self, progress):
        self.progress.setRange(0, 0 if progress < 0 else 100)
        if progress >= 0:
            self.progress.setValue(progress)

    def _progress(self, progress, text):
        status = self._report(progress, text)
        if status:
            self._note(status)

    def _queue_progress(self, progress, text):
        if not self.queue_job:
            return
        status = self._report(progress, text, background=self.queue.isHidden())
        if status:
            self.queue_percent = progress
            item = self.queue.active
            item.setText(4, status)
            item.setToolTip(4, text)
            self._queue_status()

    def _queue_status(self):
        item = self.queue.active
        if item and self.queue_job and not self.queue_job.stopping:
            name = (item.plan.target or item.plan.source).name
            status = f"第 {item.text(0)}/{self.queue.table.topLevelItemCount()} 项 · {name} · {item.text(4)}"
            if self.queue.isHidden():
                self.background_status.setText("后台队列 · " + status)
                self.background_status.setToolTip(status)
            else:
                self._note(status)

    def _complete(self):
        job, self.editor_job = self.editor_job, None
        job.deleteLater()
        self.preview.hide()
        self._toggle_log()
        if job.error:
            self._log(job.error)
        elif job.stage != "scan":
            self._log(f"完成 · {job.result[0] if isinstance(job.result, tuple) else job.result}")
        if job.stage == "scan" and job.stopping:
            self._note("已停止自动匹配，当前时间轴保持不变。")
        elif job.error:
            self.chain = False
            self._note(job.error)
        elif job.stage == "plan":
            self.result, self.cut_count = job.result
            self._note(f"✓ 已完成 · {self.result} · 已跳过 {self.cut_count} 条")
        elif job.stage == "scan":
            self.before_scan = (self.rail.points, self.rail.index, self.removed,
                                self.a.player.position(), self.b.player.position())
            self.rail.points = job.result
            self.removed = None
            self.rail.index = -1
            self._select(next((i for i, p in enumerate(job.result) if p.status != Status.MATCH), 0))
            self._note(self._block() or "自动匹配完成。请对照画面确认，或点击「撤销自动匹配」恢复原时间轴。")
        elif job.stage == 0:
            self.raw = job.result
            self.cue_path = None
            self._note(f"已提取 · {media.files(self.raw)[0]}" if not isinstance(self.raw, tuple) else f"已分别提取 {len(self.raw)} 条字幕轨 · {self.raw[0].parent}")
        elif job.stage == 1:
            self.synced, self.cut_count = job.result
            self.cue_path = None
            self._note(f"已对齐 · {media.files(self.synced)[0]} · 已跳过 {self.cut_count} 条")
        else:
            self.result = job.result
            self._note(f"✓ 已回读验证 · {self.result} · 已跳过 {self.cut_count} 条")
            self.chain = False
        self._refresh()
        if self.chain:
            self._run_stage(job.stage+1, continuing=True)

    def _cancel(self):
        job = self.editor_job if self.queue.isHidden() else self.queue_job
        if job:
            self.chain = False
            job.stop()
            self.cancel.setEnabled(False)
            if job is self.queue_job:
                self.queue.back.setEnabled(False)
            self._note("正在取消…")

    def hideEvent(self, event):
        self._pause()
        super().hideEvent(event)

    def shutdown(self):
        self.subtitle_source.stop()
        if self.comparison:
            self.comparison.reject()
        self._pause()
        jobs = [job for job in (self.editor_job, self.queue_job) if job]
        self.chain = False
        for job in jobs:
            job.stop()
        for job in jobs:
            job.wait()
        # 退出期间事件循环可能已停止，不依赖排队中的 finished 信号。
        if self.queue_job:
            job, self.queue_job = self.queue_job, None
            self.queue.complete(job.result, job.error, True)
            job.deleteLater()
        for clip in (self.a, self.b):
            clip.player.stop()
            clip.player.setSource(QUrl())
        self.temp.cleanup()
