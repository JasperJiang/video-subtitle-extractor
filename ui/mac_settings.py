"""独立的 macOS 设置窗口，修改时保存，不打断工作区。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLabel, QTabWidget, QPushButton,
                               QVBoxLayout, QWidget)
from backend.config import config, tr, VERSION, PROJECT_RELEASES_URL
from backend.migration.performance import PROFILES, current_profile
from ui.advanced_setting_interface import AdvancedSettingInterface
from ui.migration_preview import row, button


class SettingsWindow(QWidget):
    def __init__(self, parent):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("字幕工坊设置")
        self.resize(700, 530)
        self.setMinimumSize(620, 410)
        QShortcut(QKeySequence.Close, self, activated=self.close)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.close)
        self.tabs = QTabWidget()
        QVBoxLayout(self).addWidget(self.tabs)
        self.advanced = AdvancedSettingInterface(self)
        general = self.section("通用")
        general.addRow("界面语言", self.options(config.interface, config.intefaceTexts.keys()))
        general.addRow("默认字幕语言", self.options(config.language, [tr["Language"][k] for k in config.language.validator.options]))
        self.folder = QLabel()
        self.folder.setTextFormat(Qt.PlainText)
        self.folder.setWordWrap(True)
        self.folder.setMinimumWidth(350)
        self.set_folder(config.saveDirectory.value)
        config.saveDirectory.valueChanged.connect(self.set_folder)
        general.addRow("默认输出目录", self.folder)
        general.addRow("", row(button("选择文件夹…", self.advanced.choose_save_directory),
                               button("跟随源文件", lambda: config.set(config.saveDirectory, "")), None))
        self.queue_default = self.toggle(config.queueByDefault, "默认加入并开始队列")
        self.queue_default.setToolTip("关闭后，主按钮只执行当前任务。分步执行始终由你手动控制。")
        general.addRow("任务执行", self.queue_default)
        self.update_button = QPushButton("检查更新")
        self.update_button.setToolTip("有新版时自动下载，空闲后重启安装")
        self.cancel_update = QPushButton("取消更新")
        self.cancel_update.hide()
        self.update_status = QLabel("手动检查会下载新版，空闲后自动重启安装。")
        self.update_status.setWordWrap(True)
        self.update_status.setTextFormat(Qt.PlainText)
        link = QLabel(f'<a href="{PROJECT_RELEASES_URL}">发布页</a>')
        link.setOpenExternalLinks(True)
        general.addRow("软件更新", row(QLabel(f"v{VERSION}"), self.update_button, self.cancel_update, link, None))
        general.addRow("", self.update_status)
        general.addRow("", self.toggle(config.checkUpdateOnStartup, "启动时检查更新（仅提示）"))
        general.addRow("", QLabel("界面语言在重新启动后生效。任务中指定的输出目录优先。"))
        ocr = self.section("OCR 识别")
        ocr.addRow("默认识别模式", self.options(config.mode, [tr["Mode"][k] for k in config.mode.validator.options]))
        for item, title in [(config.hardwareAcceleration, "启用硬件加速"),
                            (config.wordSegmentation, "重新分词"),
                            (config.generateTxt, "默认另存 TXT 纯文本")]:
            ocr.addRow("", self.toggle(item, title))
        ocr.addRow("", QLabel("识别模式和 TXT 选项可在加入队列前单独调整。"))
        video = self.section("视频处理")
        self.performance = self.options(config.performanceMode, [
            PROFILES[key].label for key in config.performanceMode.validator.options])
        self.performance.setAccessibleName("性能模式")
        video.addRow("性能模式", self.performance)
        self.performance_hint = QLabel()
        video.addRow("", self.performance_hint)
        video.addRow("", QLabel("从下一次提取生效，不改变 OCR 识别模式。"))
        limit = self.advanced.video_sub_finder_cpu_cores
        limit.setTitle("字幕定位线程上限")
        limit.setContent("0 跟随性能模式，非零值可进一步限制线程数")
        self.advanced.video_sub_finder_decoder.setContent("推荐 OpenCV。切换 FFmpeg 后请检查字幕时间。")
        video.addRow(self.advanced.video_sub_finder_group)
        config.performanceMode.valueChanged.connect(self._refresh_performance)
        config.videoSubFinderCpuCores.valueChanged.connect(self._refresh_performance)
        self._refresh_performance()
        self.tabs.addTab(self.advanced, "高级")

    def _refresh_performance(self):
        profile = current_profile()
        priority = "后台低优先级" if profile.nice else "正常优先级"
        self.performance_hint.setText(f"{profile.summary()} · {priority}")

    def set_folder(self, folder):
        self.folder.setText(folder or "跟随目标视频，单独提取时跟随来源视频")

    def section(self, title):
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(30, 32, 30, 24)
        form.setVerticalSpacing(18)
        form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.tabs.addTab(page, title)
        return form

    @staticmethod
    def toggle(item, title):
        control = QCheckBox(title)
        control.setChecked(item.value)
        control.toggled.connect(lambda value: config.set(item, value))
        return control

    @staticmethod
    def options(item, labels):
        control = QComboBox()
        for label, value in zip(labels, item.validator.options):
            control.addItem(label, value)
        control.setCurrentIndex(control.findData(item.value))
        control.currentIndexChanged.connect(lambda i: config.set(item, control.itemData(i)))
        return control
