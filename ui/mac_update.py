"""Mac 更新全程使用设置页内联状态，不打断队列或草稿。"""
from pathlib import Path
import shutil
import time

import requests
from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication

from backend.config import MAC_BUNDLE, VERSION
from backend import mac_update as update


class Cancelled(Exception):
    pass


class Download(QThread):
    progress = Signal(str)

    def __init__(self, manual, installed):
        super().__init__()
        self.manual = manual
        self.installed = installed
        self.work = self.identity = self.release = None
        self.message = ""

    def check(self):
        if self.isInterruptionRequested():
            raise Cancelled()

    def run(self):
        try:
            with requests.Session() as session:
                self.release = update.latest(session, VERSION)
                self.check()
                if not self.release:
                    self.message = f"已是最新版本 v{VERSION}"
                elif not self.manual or not self.installed:
                    hint = "点击检查更新即可下载安装。" if self.installed else "请前往发布页下载安装。"
                    self.message = f"发现 v{self.release.version}，{hint}"
                else:
                    self.identity = self.installed.stat().st_ino
                    self.work = update.stage(session, self.release, self.installed, self.progress.emit, self.check)
        except Cancelled:
            self.message = "已取消更新。"
        except update.UpdateError as exc:
            self.message = str(exc)
        except requests.RequestException:
            self.message = "无法从 GitHub 获取更新，请检查网络后重试。"
        except PermissionError:
            self.message = "没有安装权限，请从发布页下载并手动安装。"
        except Exception as exc:
            self.message = f"更新失败（{type(exc).__name__}），请重试或手动安装。"


def blocked(page):
    if page.job or page.queue.active or page.playing:
        return "正在处理任务或预览，结束后自动安装。"
    if not page.queue.retry_storage.isHidden():
        return "请先解决队列保存问题。"
    if page.edit_item or page.a.path or page.b.path or page.external or page.basename.text():
        return "请先保存或清空当前草稿。"
    if QApplication.activeModalWidget() or QApplication.activePopupWidget():
        return "等待当前操作完成。"
    return ""


class MacUpdater(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.prefs = window.preferences
        self.installed = Path(__file__).resolve().parents[4] if MAC_BUNDLE else None
        self.job = self.pending = self.deadline = None
        self.closing = self.cancelling = False
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self._install_when_idle)
        self.prefs.update_button.clicked.connect(self.check)
        self.prefs.cancel_update.clicked.connect(self.cancel)
        self.prefs.advanced.update_requested.connect(self.check)

    def check(self, automatic=False):
        if self.closing:
            return
        if not automatic:
            self.prefs.tabs.setCurrentIndex(0)
            self.window.show_settings()
        if self.job or self.pending:
            return
        self.cancelling = False
        self.prefs.update_button.setEnabled(False)
        self.prefs.cancel_update.setVisible(True)
        self.prefs.update_status.setText("正在检查 GitHub 正式版…")
        self.job = Download(not automatic, self.installed)
        self.job.progress.connect(self.prefs.update_status.setText)
        self.job.finished.connect(self._finished)
        self.job.start()

    def _finished(self):
        job, self.job = self.job, None
        if not job:
            return
        if self.cancelling:
            if job.work:
                shutil.rmtree(job.work, ignore_errors=True)
            self._reset("已取消更新。")
        elif job.work:
            self.pending = job
            self.timer.start()
            self._install_when_idle()
        else:
            self._reset(job.message)

    def _reset(self, message):
        self.timer.stop()
        self.pending = self.deadline = None
        self.prefs.update_status.setText(message)
        self.prefs.update_button.setEnabled(True)
        self.prefs.cancel_update.hide()

    def _install_when_idle(self):
        task = self.pending
        if not task or self.closing:
            return
        reason = blocked(self.window.migration)
        if reason:
            self.deadline = None
            self.prefs.update_status.setText(f"v{task.release.version} 已就绪。{reason}")
            return
        if self.deadline is None:
            self.deadline = time.monotonic()+5
        left = self.deadline-time.monotonic()
        if left > 0:
            self.prefs.update_status.setText(f"v{task.release.version} 已验证，{int(left)+1} 秒后重启安装。")
            return
        try:
            update.launch_installer(task.installed, task.work, task.identity)
        except (OSError, update.UpdateError):
            self.cancel()
            self._reset("无法启动安装程序，请从发布页手动安装。")
            return
        self.pending = None
        self.timer.stop()
        self.closing = True
        QApplication.quit()

    def cancel(self):
        if self.job:
            self.cancelling = True
            self.job.requestInterruption()
            self.prefs.update_status.setText("正在取消…")
        elif self.pending:
            shutil.rmtree(self.pending.work, ignore_errors=True)
            self._reset("已取消更新。")

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        if self.job:
            self.job.requestInterruption()
            self.job.wait()
            if self.job.work:
                shutil.rmtree(self.job.work, ignore_errors=True)
            self.job = None
        self.cancel()
