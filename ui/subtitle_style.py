"""字幕迁移页的行内样式设置。"""
from dataclasses import asdict
import json
from pathlib import Path

from PySide6.QtCore import QSettings, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QFontComboBox, QFrame, QLabel,
                               QPushButton, QSpinBox, QVBoxLayout)

from backend.config import config
from backend.migration.style import SubtitleStyle
from ui.migration_preview import button, row


class ColorButton(QPushButton):
    changed = Signal()

    def __init__(self, title):
        super().__init__()
        self.title = title
        self.setAccessibleName(title)
        self.setFixedSize(86, 24)
        self.clicked.connect(self._choose)

    def set_color(self, value):
        self.color = value
        self.setText(value.upper())
        ink = "#101010" if QColor(value).lightness() > 130 else "#ffffff"
        self.setStyleSheet(f"QPushButton {{background-color:{value};color:{ink};"
                           "border:1px solid #8996a6;border-radius:6px;font-size:12px;}")
        self.changed.emit()

    def _choose(self):
        color = QColorDialog.getColor(QColor(self.color), self, self.title)
        if color.isValid():
            self.set_color(color.name())


class SubtitleStylePanel(QFrame):
    changed = Signal(object)

    def __init__(self):
        super().__init__()
        path = Path(config.file).with_name("subtitle-style.ini")
        self.prefs = QSettings(str(path), QSettings.IniFormat)
        self.setFrameShape(QFrame.StyledPanel)
        layout = QVBoxLayout(self)
        self.font_box = QFontComboBox()
        self.font_box.setEditable(False)
        self.font_box.setMaximumWidth(235)
        self.font_box.setMinimumWidth(150)
        self.font_box.setAccessibleName("字幕字体")
        self.size_box = QSpinBox()
        self.size_box.setRange(20, 120)
        self.size_box.setSuffix(" px")
        self.size_box.setToolTip("按 1080p 画面设置字号，随视频高度缩放")
        self.size_box.setAccessibleName("字幕字号")
        self.bold = QCheckBox("加粗")
        self.text_color = ColorButton("文字颜色")
        self.background = QCheckBox("背景色")
        self.back_color = ColorButton("背景颜色")
        self.opacity = QSpinBox()
        self.opacity.setRange(1, 100)
        self.opacity.setSuffix("%")
        self.opacity.setAccessibleName("背景不透明度")
        self.reset = button("恢复默认", lambda: self._apply(SubtitleStyle()))
        self.keep_ass = QCheckBox("另存 ASS")
        self.keep_ass.setToolTip("额外保留带字体和背景样式的字幕文件")
        layout.addLayout(row(QLabel("字体"), self.font_box, QLabel("字号"), self.size_box,
                             self.bold, QLabel("文字颜色"), self.text_color, None, self.reset))
        layout.addLayout(row(self.background, self.back_color, QLabel("不透明度"), self.opacity,
                             None, self.keep_ass))
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        try:
            initial = SubtitleStyle(**json.loads(self.prefs.value("style", "{}")))
        except (ValueError, TypeError, AttributeError):
            initial = SubtitleStyle()
        self._apply(initial, save=False)
        self.font_box.currentFontChanged.connect(self._update)
        self.size_box.valueChanged.connect(self._update)
        self.bold.toggled.connect(self._update)
        self.text_color.changed.connect(self._update)
        self.background.toggled.connect(self._update)
        self.back_color.changed.connect(self._update)
        self.opacity.valueChanged.connect(self._update)

    def _apply(self, style, save=True):
        self.loading = True
        self.font_box.setCurrentFont(QFont(style.family))
        self.size_box.setValue(style.size)
        self.bold.setChecked(style.bold)
        self.text_color.set_color(style.color)
        self.background.setChecked(style.opacity > 0)
        self.back_color.set_color(style.background)
        self.opacity.setValue(style.opacity or 65)
        self.loading = False
        self._update(save=save)

    def _update(self, *_, save=True):
        if self.loading:
            return
        enabled = self.background.isChecked()
        self.back_color.setEnabled(enabled)
        self.opacity.setEnabled(enabled)
        family = self.font_box.currentFont().family()
        self.value = SubtitleStyle(family, self.size_box.value(), self.bold.isChecked(),
                                   self.text_color.color, self.back_color.color,
                                   self.opacity.value() if enabled else 0)
        if save:
            self.prefs.setValue("style", json.dumps(asdict(self.value), ensure_ascii=False))
        self.changed.emit(self.value)

    def use_source_style(self, preserve):
        for widget in (self.font_box, self.size_box, self.bold, self.text_color, self.background, self.reset):
            widget.setEnabled(not preserve)
        self.back_color.setEnabled(not preserve and self.background.isChecked())
        self.opacity.setEnabled(not preserve and self.background.isChecked())
        self.hint.setVisible(not preserve)

    def set_format(self, ext):
        if ext == "mkv":
            label = "MKV 内封 ASS 字幕，字体需在播放设备上可用。"
        elif ext == "webm":
            label = "WebM 内封 WebVTT，由播放器控制外观。可勾选「另存 ASS」保留样式。"
        elif ext in ("mp4", "mov", "m4v"):
            label = "字幕轨会写入字体与颜色，播放器可能覆盖样式。可选 MKV 保存 ASS 字幕轨。"
        else:
            label = "字号以 1080p 为基准，按视频高度缩放。"
        self.hint.setText(label+"  另存的 SRT 不包含这里设置的样式。")
