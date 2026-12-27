"""A 视频上的 OCR 提取框。坐标相对于实际视频画面，不含预览黑边。"""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class ExtractionBox(QWidget):
    clicked = Signal()
    drag_started = Signal()
    changed = Signal(tuple)
    cleared = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.region = None
        self.origin = None
        self.preview = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAccessibleName("字幕提取框")
        self.setToolTip("拖动框内移动，拖动边角缩放。在框外拖动或按住 Shift 拖动可重新画框。")
        self.hide()

    def set_region(self, region):
        if self.region != region:
            self.region = region
            self.origin = self.preview = None
            self.setVisible(region is not None)
            self.update()

    def selection(self):
        if not self.region:
            return QRectF()
        top, bottom, left, right = self.region
        return QRectF(left*self.width(), top*self.height(),
                      (right-left)*self.width(), (bottom-top)*self.height())

    def _hit(self, pos):
        rect = self.selection()
        if rect.isEmpty() or not rect.adjusted(-6, -6, 6, 6).contains(pos):
            return "draw"
        dx = pos.x()-rect.center().x()
        dy = pos.y()-rect.center().y()
        sides = ""
        if abs(abs(dx)-rect.width()/2) <= min(6, rect.width()/3):
            sides += "l" if dx < 0 else "r"
        if abs(abs(dy)-rect.height()/2) <= min(6, rect.height()/3):
            sides += "t" if dy < 0 else "b"
        return sides or "move"

    def _cursor(self, action):
        if action == "draw":
            cursor = Qt.CrossCursor
        elif action == "move":
            cursor = Qt.SizeAllCursor
        elif len(action) == 1:
            cursor = Qt.SizeHorCursor if action in ("l", "r") else Qt.SizeVerCursor
        else:
            cursor = Qt.SizeFDiagCursor if action in ("lt", "rb") else Qt.SizeBDiagCursor
        self.setCursor(cursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.origin = event.position()
        self.action = "draw" if event.modifiers() & Qt.ShiftModifier else self._hit(self.origin)
        self._cursor(self.action)

    def mouseMoveEvent(self, event):
        if self.origin is None:
            self._cursor("draw" if event.modifiers() & Qt.ShiftModifier else self._hit(event.position()))
            return
        self._drag(event.position())

    def _drag(self, pos):
        delta = pos-self.origin
        if self.preview is None:
            if delta.manhattanLength() < 4:
                return
            self.drag_started.emit()
        rect = self.selection()
        w, h = self.width(), self.height()
        x, y = min(w, max(0, pos.x())), min(h, max(0, pos.y()))
        if self.action == "draw":
            rect = QRectF(self.origin, QPointF(x, y)).normalized()
        elif self.action == "move":
            rect.moveTo(min(w-rect.width(), max(0, rect.left()+delta.x())),
                        min(h-rect.height(), max(0, rect.top()+delta.y())))
        else:
            if "l" in self.action:
                rect.setLeft(min(x, rect.right()-8))
            if "r" in self.action:
                rect.setRight(max(x, rect.left()+8))
            if "t" in self.action:
                rect.setTop(min(y, rect.bottom()-8))
            if "b" in self.action:
                rect.setBottom(max(y, rect.top()+8))
        self.preview = rect.intersected(QRectF(self.rect()))
        self.update()

    def mouseReleaseEvent(self, event):
        if self.origin is None or event.button() != Qt.LeftButton:
            return
        self._drag(event.position())
        rect = self.preview
        self.origin = self.preview = None
        if rect is None:
            self.clicked.emit()
        elif rect.width() >= 8 and rect.height() >= 8:
            region = (rect.top()/self.height(), rect.bottom()/self.height(),
                      rect.left()/self.width(), rect.right()/self.width())
            self.changed.emit(region)
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Backspace, Qt.Key_Delete):
            self.cleared.emit()
        elif event.key() == Qt.Key_Escape and self.origin is not None:
            self.origin = self.preview = None
            self.update()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        if not self.region and self.preview is None:
            return
        rect = self.preview if self.preview is not None else self.selection()
        painter = QPainter(self)
        frame = rect.adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(0, 0, 0, 145), 3))
        painter.drawRect(frame)
        painter.setPen(QPen(QColor("#37ef99"), 1.5))
        painter.drawRect(frame)
        painter.setBrush(QColor("white"))
        painter.setPen(QPen(QColor("#087951"), 1))
        for x in (frame.left(), frame.center().x(), frame.right()):
            for y in (frame.top(), frame.center().y(), frame.bottom()):
                if x == frame.center().x() and y == frame.center().y():
                    continue
                x0 = max(0, min(self.width()-7, x-3))
                y0 = max(0, min(self.height()-7, y-3))
                painter.drawRect(QRectF(x0, y0, 6, 6))
