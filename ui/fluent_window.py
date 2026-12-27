"""Windows 和 Linux 沿用 Fluent 导航及无边框窗口。"""

from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition

from backend.config import tr


class DesktopWindow(FluentWindow):
    def __init__(self):
        super().__init__()
        self.setMicaEffectEnabled(False)
        self.navigationInterface.panel.minimumExpandWidth = 999999

    def install_pages(self, home, timeline, settings):
        timeline.setObjectName("TimelineSyncInterface")
        settings.setObjectName("AdvancedSettingInterface")
        self.addSubInterface(home, FluentIcon.HOME, tr["SubtitleExtractorGUI"]["Title"])
        self.addSubInterface(timeline, FluentIcon.FONT, tr["TimelineSync"]["Title"])
        self.addSubInterface(settings, FluentIcon.SETTING, tr["Setting"]["AdvancedSetting"],
                             NavigationItemPosition.BOTTOM)
