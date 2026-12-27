"""独立的 macOS 设置窗口，修改时保存，不打断工作区。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLabel, QTabWidget,
                               QVBoxLayout, QWidget)
from backend.config import config, tr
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
        general.addRow("", self.toggle(config.checkUpdateOnStartup, "启动时检查更新"))
        general.addRow("", QLabel("界面语言在重新启动后生效。任务中指定的输出目录优先。"))
        ocr = self.section("OCR 识别")
        ocr.addRow("默认识别模式", self.options(config.mode, [tr["Mode"][k] for k in config.mode.validator.options]))
        for item, title in [(config.hardwareAcceleration, "启用硬件加速"),
                            (config.wordSegmentation, "重新分词"),
                            (config.generateTxt, "默认另存 TXT 纯文本")]:
            ocr.addRow("", self.toggle(item, title))
        ocr.addRow("", QLabel("识别模式和 TXT 选项可在加入队列前单独调整。"))
        video = QWidget()
        layout = QVBoxLayout(video)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(self.advanced.video_sub_finder_group)
        layout.addStretch()
        self.tabs.addTab(video, "视频处理")
        self.tabs.addTab(self.advanced, "高级")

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
