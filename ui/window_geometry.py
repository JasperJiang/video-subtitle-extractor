"""窗口位置使用外框左上角，尺寸使用内容区大小，单位为 Qt 逻辑像素。"""

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QGuiApplication


def fit_window(saved, screens, margins, minimum):
    """选取与旧窗口重叠最多的屏幕。屏幕已断开时回到主屏。"""
    def overlap(screen):
        intersection = screen.intersected(saved)
        return intersection.width() * intersection.height()

    screen = max(screens, key=overlap)
    available = screen.size() - QSize(margins.left() + margins.right(),
                                      margins.top() + margins.bottom())
    size = saved.size().expandedTo(minimum).boundedTo(available)
    frame = QRect(QPoint(), size).marginsAdded(margins)
    frame.moveTopLeft(saved.topLeft())
    if not screen.intersects(saved):
        frame.moveCenter(screen.center())
    frame.moveLeft(max(screen.left(), min(frame.left(), screen.right() - frame.width() + 1)))
    frame.moveTop(max(screen.top(), min(frame.top(), screen.bottom() - frame.height() + 1)))
    return QRect(frame.topLeft(), size)


def restore_window(window, config):
    window.ensurePolished()
    window.winId()  # 在首次显示前取得系统标题栏尺寸，全屏时 frameMargins 会变成零。
    margins = window.windowHandle().frameMargins()
    screens = [screen.availableGeometry() for screen in QGuiApplication.screens()]
    x, y = config.windowX.value, config.windowY.value
    w, h = config.windowW.value, config.windowH.value
    if not all(type(v) is int and 0 < v < 100000 for v in (w, h)):
        w, h = 1200, 800
    if not all(type(v) is int and abs(v) < 100000 for v in (x, y)):
        primary = screens[0]
        w = min(1200, int(primary.width() * .92))
        h = min(800, int(primary.height() * .9))
        frame = QRect(0, 0, w, h).marginsAdded(margins)
        frame.moveCenter(primary.center())
        x, y = frame.x(), frame.y()
    minimum = window.minimumSizeHint().expandedTo(window.minimumSize())
    target = fit_window(QRect(x, y, w, h), screens, margins, minimum)
    window.resize(target.size())
    window.move(target.topLeft())
    return margins


def save_window(window, config, margins):
    rect = window.normalGeometry()
    if not rect.isValid():
        return
    pos = rect.marginsAdded(margins).topLeft()
    config.set(config.windowX, pos.x(), save=False)
    config.set(config.windowY, pos.y(), save=False)
    config.set(config.windowW, rect.width(), save=False)
    config.set(config.windowH, rect.height(), save=False)
    config.save()
