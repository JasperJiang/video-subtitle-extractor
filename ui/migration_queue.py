"""字幕迁移的有序任务列表。只有等待中的任务会参与下一轮执行。"""
from dataclasses import replace
from pathlib import Path
import sqlite3
from uuid import uuid4
from showinfm import show_in_file_manager
from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QHeaderView, QLabel, QSizePolicy, QTreeWidget, QTreeWidgetItem, QMenu,
                               QVBoxLayout, QWidget)

from ui.migration_preview import button, row
from backend.config import config
from backend.tools.ocr_common import ENGINES
from backend.migration.bilingual import MODES
from backend.migration.storage import Entry, QueueStore


class TaskItem(QTreeWidgetItem):
    def __init__(self, plan):
        super().__init__()
        self.configure(plan)

    def configure(self, plan):
        self.uid = uuid4().hex
        self.plan = plan
        self.result = None
        source = plan.subtitle or plan.source
        for col, path in enumerate((source, plan.target, plan.output), 1):
            self.setText(col, path.name if path else "—")
            self.setToolTip(col, str(path or ""))
        self.setText(5, plan.operation.value)
        self.finish("等待中")

    def exported(self, path, detail):
        self.result = path
        self.setText(3, path.name)
        self.setToolTip(3, str(path))
        self.finish("已完成", detail)

    def finish(self, state, detail=""):
        self.state = state
        self.detail = detail
        self.setText(4, state)
        self.setToolTip(4, detail or state)


class MigrationQueue(QWidget):
    edit_requested = Signal()
    start_requested = Signal()
    back_requested = Signal()
    task_removed = Signal()

    def __init__(self):
        super().__init__()
        self.active = None
        self.busy = self.has_draft = False
        self.store = QueueStore(Path(config.file).with_name("migration-queue.sqlite3"))
        self.recovered = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.back = button("＋ 添加任务", self.back_requested.emit)
        self.summary = QLabel()
        self.start = button("开始队列", self.start_requested.emit)
        root.addLayout(row(self.back, self.summary, None, self.start))
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.setAlternatingRowColors(True)
        self.table.setUniformRowHeights(True)
        self.table.setStyleSheet("QTreeView::item { padding: 6px 3px; }")
        self.table.setHeaderLabels(["顺序", "字幕来源", "目标视频 B", "输出文件", "状态", "操作"])
        header = self.table.header()
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 54)
        self.table.setColumnWidth(4, 190)
        self.table.setColumnWidth(5, 108)
        root.addWidget(self.table, 1)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setWordWrap(True)
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        root.addWidget(self.detail)
        self.up = button("上移", lambda: self._move(-1))
        self.down = button("下移", lambda: self._move(1))
        self.edit = button("编辑任务", self.edit_requested.emit)
        self.apply_area = button("复用提取框", self.apply_region)
        self.apply_area.setToolTip("复用到同为单语或同为双语的等待任务，保留每项的语言和样式")
        self.retry = button("重新排队", self._retry)
        self.remove = button("移出队列", self._remove)
        self.remove.setToolTip("运行期间可移除等待中的任务。原文件和已导出的文件都会保留。")
        self.clear = button("清除已完成", self._clear_done)
        self.open = button("打开目录", self._open)
        root.addLayout(row(self.up, self.down, self.edit, self.apply_area, self.retry, self.remove,
                           None, self.open, self.clear))
        self.notice = QLabel()
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setWordWrap(True)
        self.retry_storage = button("重试保存", self._retry_storage)
        root.addLayout(row(self.notice, self.retry_storage))
        self.table.currentItemChanged.connect(self._selection)
        self._restore()

    def _restore(self):
        try:
            tasks = []
            for entry in self.store.load():
                item = TaskItem(entry.plan)
                item.uid = entry.uid
                if entry.result:
                    item.exported(entry.result, entry.detail)
                else:
                    item.finish(entry.state, entry.detail)
                tasks.append(item)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as error:
            self.store.revision = None
            self.notice.setText(f"无法读取本地队列，已保留原文件。{error}")
            self.retry_storage.setText("重新读取")
            self.retry_storage.show()
        else:
            self.table.addTopLevelItems(tasks)
            self.back.setEnabled(True)
            pending = next((t for t in tasks if t.state == "等待中"), None)
            self.recovered = pending is not None
            if tasks:
                self.table.setCurrentItem(pending or tasks[-1])
            self._saved()
        self.refresh()

    def _saved(self):
        self.retry_storage.hide()
        self.notice.setText("队列已保存在本机。点击「继续队列」按顺序执行等待项，已完成项不会重复运行。"
                            if self.recovered else
                            "队列自动保存在本机。移除任务只清理记录和临时字幕，保留源文件和导出结果。")

    def _retry_storage(self):
        if self.store.revision is None:
            self._restore()
        else:
            self._persist()

    def _persist(self):
        try:
            self.store.save([Entry(t.uid, t.plan, t.state, t.detail, t.result) for t in self.items])
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.notice.setText(f"队列更改尚未保存，请先不要退出。{error}")
            self.retry_storage.setText("重试保存")
            self.retry_storage.show()
            return False
        self._saved()
        return True

    def _changed(self):
        if not any(t.state == "等待中" for t in self.items):
            self.recovered = False
        self._persist()
        self.refresh()

    @property
    def items(self):
        return [self.table.topLevelItem(i) for i in range(self.table.topLevelItemCount())]

    @property
    def current(self):
        return self.table.currentItem()

    def add_batch(self, plans):
        tasks = [TaskItem(plan) for plan in plans]
        self.table.addTopLevelItems(tasks)
        self.table.setCurrentItem(tasks[0])
        self._changed()

    def save(self, plan, item=None):
        if item is None:
            item = TaskItem(plan)
            self.table.addTopLevelItem(item)
        else:
            item.configure(plan)
        self.table.setCurrentItem(item)
        self.table.scrollToItem(item)
        self._changed()

    def _move_target(self, step):
        item = self.current
        if not self._can_change(item):
            return None
        index = self.table.indexOfTopLevelItem(item) + step
        while 0 <= index < self.table.topLevelItemCount():
            if self._can_change(self.table.topLevelItem(index)):
                return index
            index += step
        return None

    def _move(self, step):
        target = self._move_target(step)
        if target is None:
            return
        item = self.current
        # 重试时等待项之间可能夹着已完成的任务，只交换两个可移动的位置。
        low, high = sorted((self.table.indexOfTopLevelItem(item), target))
        latter = self.table.takeTopLevelItem(high)
        former = self.table.takeTopLevelItem(low)
        self.table.insertTopLevelItem(low, latter)
        self.table.insertTopLevelItem(high, former)
        self.table.setCurrentItem(item)
        self.table.scrollToItem(item)
        self._changed()

    def _can_change(self, item):
        return (item is not None and item is not self.active
                and (not self.busy or item.state == "等待中"))

    def can_edit(self, item):
        return self._can_change(item) and not item.result and not self.has_draft

    def _remove(self):
        item = self.current
        if not self._can_change(item):
            return
        self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))
        self._changed()
        self.task_removed.emit()

    def _clear_done(self):
        for item in reversed(self.items):
            if item.result:
                self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))
        self._changed()

    def context_menu(self, pos):
        item = self.table.itemAt(pos)
        if item is None:
            return
        self.table.setCurrentItem(item)
        menu = QMenu(self)
        paths = {}
        for title, path in (("来源 A", item.plan.source), ("字幕", item.plan.subtitle),
                            ("目标 B", item.plan.target), ("导出结果", item.result)):
            if path:
                action = menu.addAction("在 Finder 中显示"+title)
                action.setEnabled(path.exists())
                paths[action] = path
        menu.addSeparator()
        remove = menu.addAction("移出队列")
        remove.setEnabled(self._can_change(item))
        state = item.state
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen in paths:
            show_in_file_manager(str(paths[chosen]))
        elif chosen is remove and self.current is item and item.state == state:
            # 菜单打开期间队列可能已经启动下一项。
            self._remove()
        menu.deleteLater()

    def _region_targets(self):
        source = self.current.plan
        return [item for item in self.items if item is not self.current and item.state == "等待中"
                and item.plan.area
                and bool(item.plan.bilingual) == bool(source.bilingual)]

    def apply_region(self):
        selected = self.current.plan
        count = 0
        for item in self._region_targets():
            item.configure(replace(item.plan, area=selected.area, area_index=selected.area_index,
                                   prefer=False, embedded=()))
            count += 1
        self._changed()
        self.detail.setText(f"已将选区应用到其他 {count} 项，将使用 OCR 识别。")

    def _retry(self):
        if self.current.result:
            self.current.configure(self.current.plan)
        else:
            self.current.finish("等待中")
        self._changed()

    def _open(self):
        path = self.current.result or self.current.plan.output
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def refresh(self):
        tasks = self.items
        for index, item in enumerate(tasks, 1):
            item.setText(0, str(index))
        pending = sum(t.state == "等待中" for t in tasks)
        failed = sum(t.state == "失败" for t in tasks)
        done = sum(bool(t.result) for t in tasks)
        self.summary.setText(f"共 {len(tasks)} 项　等待 {pending}　完成 {done}　失败 {failed}")
        self.start.setEnabled(not self.busy and pending > 0)
        self.start.setText("继续队列" if self.recovered and pending else "开始队列")
        self.back.setText("返回当前任务" if self.has_draft else "＋ 添加任务")
        self.back.setToolTip("可继续配置新任务，确认后自动排到队尾。" if self.busy else "")
        self.clear.setEnabled(not self.busy and done > 0)
        self._selection()

    def _selection(self):
        item = self.current
        enabled = not self.busy and item is not None
        self.up.setEnabled(self._move_target(-1) is not None)
        self.down.setEnabled(self._move_target(1) is not None)
        self.edit.setEnabled(self.can_edit(item))
        self.edit.setToolTip("请先加入或清空当前草稿" if self.has_draft else "")
        self.retry.setEnabled(enabled and item.state in ("失败", "已完成"))
        self.apply_area.setEnabled(bool(enabled and item.plan.area and self._region_targets()))
        self.remove.setEnabled(self._can_change(item))
        self.open.setEnabled(item is not None)
        if item:
            plan = item.plan
            timing = ("音轨同步" if plan.audio_sync else plan.operation.value if not plan.points else
                      f"{len(plan.points)} 个匹配点" if plan.source else
                      f"偏移 {plan.points[0].offset/1000:+g} 秒")
            style = ("ASS 原样式" if plan.subtitle and plan.subtitle.suffix.lower() == ".ass"
                     else f"{plan.style.family} {plan.style.size}px")
            if plan.bilingual:
                style = f"{MODES[plan.bilingual.mode]} · 上区 {plan.language} / 下区 {plan.bilingual.lower_language}"
            if plan.embedded:
                timing += " · 内封字幕 " + " / ".join(t.label for t in plan.embedded)
            elif plan.prefer and not plan.bilingual and plan.source and not plan.subtitle:
                timing += " · 优先内封字幕（旧任务）"
            elif plan.source and not plan.subtitle:
                timing += " · " + ENGINES.get(plan.ocr_engine, plan.ocr_engine)
            self.detail.setText(f"{timing} · {style} · {item.result or plan.output}"
                                + ("\n" + item.detail if item.detail else ""))
        else:
            self.detail.setText("选择任务查看详情。" if self.table.topLevelItemCount()
                                else "还没有任务。点击「＋ 添加任务」设置第一项。")

    def next_task(self, held=None):
        first = next((t for t in self.items if t.state == "等待中"), None)
        # 轮到正在修改的任务时保留原位，后续任务也不能越过它。
        self.active = None if first is held else first
        if self.active:
            previous = first.detail
            self.active.finish("执行中")
            self.recovered = False
            if not self._persist():
                first.finish("等待中", previous)
                self.active = None
                self.refresh()
                return None
            if not self.busy or not self.current or self.current.state != "等待中":
                self.table.setCurrentItem(self.active)
                self.table.scrollToItem(self.active)
        self.refresh()
        return self.active

    def complete(self, result, error, stopped, *, output_blocked=False):
        item, self.active = self.active, None
        if result:
            path, skipped = result
            item.exported(path, f"已跳过 {skipped} 条字幕。" if skipped else "已导出。")
        elif stopped or output_blocked:
            item.finish("等待中", error if output_blocked else "已停止。继续时会检查可复用的字幕。")
            self.recovered = True
        else:
            item.finish("失败", error)
        self._changed()
