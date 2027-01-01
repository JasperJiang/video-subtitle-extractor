"""用户主动打开的 OCR 对比窗口。只把明确选中的引擎写回草稿。"""
from difflib import SequenceMatcher
import multiprocessing

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPixmap, QShortcut, QTextCursor
from PySide6.QtWidgets import (QDialog, QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit,
                               QSizePolicy, QTextEdit, QVBoxLayout)

from backend.migration.ocr_preview import preview_worker
from ui.migration_preview import button, row, stamp


METHODS = {"fast": "PaddleOCR · 快速", "vision": "Apple Vision · 精准", "accurate": "PaddleOCR · 精准"}


def differences(text, others):
    """按字符比较同帧结果。QTextCursor 使用 UTF-16 偏移量。"""
    spans = set()
    for other in others:
        if not other or other == text:
            continue
        for op, a, b, _, _ in SequenceMatcher(None, text, other, autojunk=False).get_opcodes():
            if op != "equal" and a < b:
                spans.add((len(text[:a].encode("utf-16-le"))//2, len(text[:b].encode("utf-16-le"))//2))
    return sorted(spans)


def highlight(display, spans):
    marks = []
    for start, end in spans:
        mark = QTextEdit.ExtraSelection()
        mark.cursor = display.textCursor()
        mark.cursor.setPosition(start)
        mark.cursor.setPosition(end, QTextCursor.KeepAnchor)
        mark.format.setBackground(QColor("#ffe29c"))
        mark.format.setForeground(QColor("#422710"))
        marks.append(mark)
    display.setExtraSelections(marks)


class OcrPreview(QDialog):
    def __init__(self, spec, current, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.selection = None
        self.process = self.pipe = None
        self.samples, self.results, self.errors = [], {}, {}
        self.index = 0
        self.timer = QTimer(self, interval=80)
        self.timer.timeout.connect(self._poll)
        self.setWindowTitle("对比识别效果")
        self.resize(920, 550)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        self.previous = button("← 上一帧", lambda: self._move(-1))
        self.next = button("下一帧 →", lambda: self._move(1))
        QShortcut(QKeySequence(Qt.Key_Left), self, activated=lambda: self._move(-1))
        QShortcut(QKeySequence(Qt.Key_Right), self, activated=lambda: self._move(1))
        self.position = QLabel("正在读取 A 视频…")
        layout.addLayout(row(QLabel("A  ·  字幕选区"), None, self.previous, self.position, self.next))
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setMinimumHeight(110)
        self.picture.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.picture.setStyleSheet("background: #16181c; border-radius: 8px")
        layout.addWidget(self.picture, 3)
        self.texts, self.buttons = {}, {}
        cards = QHBoxLayout()
        for key, title in METHODS.items():
            box = QGroupBox(title+("（当前）" if key == current else ""))
            column = QVBoxLayout(box)
            text = self.texts[key] = QPlainTextEdit()
            text.setReadOnly(True)
            text.setMinimumHeight(98)
            text.setStyleSheet("font-size: 15px; padding: 5px;")
            column.addWidget(text)
            use = self.buttons[key] = button("用于本任务", lambda _, k=key: self._choose(k))
            use.setAutoDefault(False)
            column.addWidget(use, 0, Qt.AlignCenter)
            cards.addWidget(box, 1)
        layout.addLayout(cards, 3)
        note = QLabel("首帧取自当前播放位置，其他画面从视频中抽取。选择后仅修改当前任务的 OCR 引擎和模式。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        close = button("关闭", self.reject)
        close.setDefault(True)
        controls = row(self.status, close)
        controls.setStretch(0, 1)
        layout.addLayout(controls)
        self.finished.connect(self.stop)
        other = "accurate" if current == "accurate" else "fast"
        self._start(("vision", other))

    def _start(self, methods):
        self.methods = methods
        self.ids = []
        self.resampling = bool(self.samples)
        self.status.setText("正在抽取画面…")
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe(duplex=False)
        self.process = ctx.Process(target=preview_worker, args=(child, self.spec, methods), daemon=True)
        try:
            self.process.start()
        except Exception as exc:
            self._failed(str(exc))
        finally:
            child.close()
        if self.process:
            self._render()
            self.timer.start()

    def _poll(self):
        try:
            while self.pipe.poll():
                kind, *values = self.pipe.recv()
                if kind == "sample":
                    ms, jpg = values
                    self.ids.append(ms)
                    if not self.resampling:
                        pic = QPixmap()
                        pic.loadFromData(jpg)
                        self.samples.append((ms, pic))
                elif kind == "progress":
                    method, index = values
                    self.status.setText(f"{METHODS[method]}　正在识别第 {index+1} / {len(self.samples)} 帧…")
                elif kind == "result":
                    key, texts = values
                    if self.ids == [ms for ms, _ in self.samples]:
                        self.results[key] = texts
                    else:
                        self.errors[key] = "视频读取位置变化，请重新打开对比。"
                elif kind == "error":
                    key, message = values
                    self.errors[key] = message
                elif kind == "failure":
                    self._failed(values[0])
                    return
                self._render()
        except (EOFError, OSError):
            if any(m not in self.results and m not in self.errors for m in self.methods):
                self._failed("预览进程中断，请重试。")
            else:
                self.stop()
                self.status.setText("黄色标记不同文字，不代表识别错误。可返回 A 视频更换预览位置。")
                self._render()

    def _failed(self, error):
        for method in self.methods:
            if method not in self.results:
                self.errors[method] = error
        self.stop()
        self.status.setText("部分画面或引擎无法预览。")
        self._render()

    def stop(self):
        self.timer.stop()
        if self.pipe:
            self.pipe.close()
            self.pipe = None
        if self.process and self.process.pid:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(.3)
            if self.process.is_alive():
                self.process.kill()
                self.process.join()
            self.process.close()
        self.process = None

    def _choose(self, method):
        if method in self.results:
            self.selection = method
            self.accept()
        elif not self.process:
            self.errors.pop(method, None)
            self._start((method,))

    def _move(self, delta):
        if self.samples:
            self.index = (self.index+delta) % len(self.samples)
            self._render()

    def _render(self):
        self.previous.setEnabled(len(self.samples) > 1)
        self.next.setEnabled(len(self.samples) > 1)
        if self.samples:
            ms = self.samples[self.index][0]
            self.position.setText(f"{self.index+1} / {len(self.samples)}　{stamp(ms)}")
            self._scale()
        for key, display in self.texts.items():
            values = self.results.get(key)
            ready = values is not None and self.index < len(values)
            if ready:
                text = values[self.index] or "未检出字幕"
            elif key in self.errors:
                text = self.errors[key]
            elif key in self.methods:
                text = "等待识别…"
            else:
                text = "可按需加测。精准模型需要更多时间和内存。" if key == "accurate" else "可按需加测。"
            if display.toPlainText() != text:
                display.setPlainText(text)
            if ready and values[self.index]:
                others = [r[self.index] for k, r in self.results.items() if k != key and self.index < len(r)]
                highlight(display, differences(values[self.index], others))
            else:
                display.setExtraSelections([])
            use = self.buttons[key]
            use.setText("用于本任务" if ready else "重试" if key in self.errors else "开始对比")
            use.setEnabled(ready or self.process is None and (key not in self.methods or key in self.errors))

    def _scale(self):
        if self.samples:
            image = self.samples[self.index][1]
            self.picture.setPixmap(image.scaled(self.picture.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._scale()
