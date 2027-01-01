"""独立的 macOS 设置窗口，修改时保存，不打断工作区。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QLabel, QSpinBox,
                               QTabWidget, QPushButton, QSizePolicy, QVBoxLayout, QWidget)
from backend.tools.ocr_common import ENGINES
from backend.config import BUILD_NUMBER, config, tr, VERSION
from backend.branding import PROJECT_ISSUES_URL, PROJECT_RELEASES_URL
from backend.migration.performance import PROFILES, current_profile
from backend.tools.constant import VideoSubFinderDecoder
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
        general = self.section("通用")
        general.addRow("界面语言", self.options(config.interface, config.intefaceTexts.keys()))
        general.addRow("默认字幕语言", self.options(config.language, [tr["Language"][k] for k in config.language.validator.options]))
        self.folder = QLabel()
        self.folder.setTextFormat(Qt.PlainText)
        self.folder.setWordWrap(True)
        self.folder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.set_folder(config.saveDirectory.value)
        config.saveDirectory.valueChanged.connect(self.set_folder)
        general.addRow("默认输出目录", self.folder)
        self.choose_folder = button("选择文件夹…", self._choose_folder)
        general.addRow("", row(self.choose_folder,
                               button("恢复默认目录", lambda: config.set(config.saveDirectory, "")), None))
        self.queue_default = self.toggle(config.queueByDefault, "默认加入并开始队列")
        self.queue_default.setToolTip("关闭后，主按钮只执行当前任务。分步执行始终由你手动控制。")
        general.addRow("任务执行", self.queue_default)
        general.addRow("", self.toggle(config.generateTxt, "默认另存 TXT 纯文本"))
        self.update_button = QPushButton("检查更新")
        self.update_button.setToolTip("有新版时自动下载，空闲后重启安装")
        self.cancel_update = QPushButton("取消更新")
        self.cancel_update.hide()
        self.update_status = QLabel("手动检查会下载新版，空闲后自动重启安装。")
        self.update_status.setWordWrap(True)
        self.update_status.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.update_status.setTextFormat(Qt.PlainText)
        link = QLabel(f'<a href="{PROJECT_RELEASES_URL}">发布页</a>　<a href="{PROJECT_ISSUES_URL}">反馈</a>')
        link.setOpenExternalLinks(True)
        self.version_label = QLabel(f"v{VERSION}（构建号 {BUILD_NUMBER}）")
        self.version_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        general.addRow("软件更新", row(self.version_label, self.update_button, self.cancel_update, link, None))
        general.addRow("", self.update_status)
        general.addRow("", self.toggle(config.checkUpdateOnStartup, "启动时检查更新（仅提示）"))
        general.addRow("", QLabel("界面语言在重新启动后生效。任务中指定的输出目录优先。"))
        ocr = self.section("OCR 识别")
        self.ocr_mode = self.options(config.mode, [tr["Mode"][k] for k in config.mode.validator.options])
        self.ocr_engine = self.options(config.ocrEngine, [ENGINES[k] for k in config.ocrEngine.validator.options])
        self.ocr_engine.setAccessibleName("默认识别引擎")
        ocr.addRow("默认识别引擎", self.ocr_engine)
        self.drop_score = self.number(config.dropScore, "%")
        self.drop_score.setToolTip("PaddleOCR 会忽略置信度低于此值的文字。")
        ocr.addRow("PaddleOCR 模式", self.ocr_mode)
        ocr.addRow("PaddleOCR 最低置信度", self.drop_score)
        self.similarity = self.number(config.thresholdTextSimilarity, "%")
        self.similarity.setToolTip("相邻字幕的文字相似度达到此值时合并。数值越高，越不容易合并。")
        ocr.addRow("相邻字幕合并阈值", self.similarity)
        self.deviation = self.number(config.subtitleAreaDeviationRate, "%")
        self.deviation.setToolTip("允许单语文字框超出提取范围的比例。双语字幕按文字框中心分组。")
        ocr.addRow("单语选框容差", self.deviation)
        ocr.addRow("", self.toggle(config.wordSegmentation, "尝试分开连写的英文单词"))
        self.engine_hint = QLabel()
        self.engine_hint.setWordWrap(True)
        ocr.addRow(self.engine_hint)
        self.ocr_engine.currentIndexChanged.connect(self._refresh_engine)
        self._refresh_engine()

        video = self.section("视频处理")
        self.performance = self.options(config.performanceMode, [
            PROFILES[key].label for key in config.performanceMode.validator.options])
        self.performance.setAccessibleName("性能模式")
        video.addRow("性能模式", self.performance)
        self.performance_hint = QLabel()
        self.performance_hint.setWordWrap(True)
        self.performance_hint.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        video.addRow("", self.performance_hint)
        self.thread_limit = self.number(config.videoSubFinderCpuCores)
        self.thread_limit.setSpecialValueText("跟随性能模式")
        self.thread_limit.setToolTip("设为 0 跟随性能模式，其他数值可以进一步限制字幕定位线程数。")
        video.addRow("字幕定位线程上限", self.thread_limit)
        self.decoder = self.options(config.videoSubFinderDecoder, [item.value for item in VideoSubFinderDecoder])
        video.addRow("字幕定位解码器", self.decoder)
        self.acceleration = self.toggle(config.hardwareAcceleration, "启用硬件加速")
        video.addRow("", self.acceleration)
        self.decoder_hint = QLabel()
        self.decoder_hint.setWordWrap(True)
        video.addRow(self.decoder_hint)
        video.addRow(QLabel("更改从下一次提取生效。Apple Vision 的计算资源由 macOS 调度。"))
        config.performanceMode.valueChanged.connect(self._refresh_performance)
        config.videoSubFinderCpuCores.valueChanged.connect(self._refresh_performance)
        self.decoder.currentIndexChanged.connect(self._refresh_decoder)
        self.acceleration.toggled.connect(self._refresh_decoder)
        self._refresh_performance()
        self._refresh_decoder()

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择默认输出目录", config.saveDirectory.value)
        if folder:
            config.set(config.saveDirectory, folder)

    def _refresh_engine(self):
        paddle = self.ocr_engine.currentData() == "paddle"
        self.ocr_mode.setEnabled(paddle)
        self.drop_score.setEnabled(paddle)
        self.engine_hint.setText(
            ("PaddleOCR 可调整识别模式和最低置信度。" if paddle else "Apple Vision 使用系统精准识别，忽略 PaddleOCR 的模式和置信度。")
            + "在字幕迁移中可对比识别效果。更改默认引擎不会修改已有任务。")

    def _refresh_decoder(self):
        if self.decoder.currentData() != VideoSubFinderDecoder.OPENCV:
            text = "FFmpeg 用于兼容部分视频。切换到 OpenCV 并启用硬件加速，可在兼容视频上使用 VideoToolbox。"
        elif self.acceleration.isChecked():
            text = "兼容视频会尝试使用 VideoToolbox 解码并复用画面。校验失败时自动改用原解码方式。"
        else:
            text = "已关闭硬件加速。启用后可在兼容视频上使用 VideoToolbox 解码。"
        self.decoder_hint.setText(text)

    @staticmethod
    def number(item, suffix=""):
        control = QSpinBox()
        control.setRange(*item.range)
        control.setSuffix(suffix)
        control.setValue(item.value)
        control.setMinimumWidth(150)
        control.setKeyboardTracking(False)
        control.valueChanged.connect(lambda value: config.set(item, value))
        return control

    def _refresh_performance(self):
        profile = current_profile()
        priority = "后台低优先级" if profile.nice else "正常优先级"
        self.performance_hint.setText(f"{profile.summary()} · {priority}")

    def set_folder(self, folder):
        self.folder.setText(folder or "跟随目标视频，单独提取时跟随来源视频")

    def section(self, title):
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(28, 24, 28, 20)
        form.setVerticalSpacing(14)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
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
