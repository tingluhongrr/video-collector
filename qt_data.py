"""Data settings for the current pair of video and data directories."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGridLayout, QMessageBox, QWidget

from data_usage import inspect_data, remove_reviewed
from download_history import load_history
from path_manager import PathManager
from qt_collection import size
from qt_history import history_key
from localization import format_count, tr


class DataPage(QWidget):
    finished = Signal(object, object, str)

    def __init__(self, settings, parent_layout):
        super().__init__()
        self.settings = settings
        self.shell = settings.shell
        self._worker = None
        self.busy = False
        self.cleaning = False
        self._seen_paths = None
        self.items = {}
        self.values = {}
        self.actions = {}
        self.finished.connect(self._loaded)
        parent_layout.addWidget(self)
        panel = settings._column(self)
        card = settings._card(panel, tr('本机数据'), tr('清理仅影响当前数据目录。下载视频、临时分段和登录信息不会被清理。'))
        rows = QGridLayout()
        rows.setColumnStretch(1, 1)
        settings._layout_metrics.append((rows, 10, 0))
        for i, (key, name, action, callback) in enumerate((
                ('covers', tr('封面缓存'), tr('清理封面'), lambda: self.clean('covers')),
                ('logs', tr('磁盘日志'), tr('清理旧日志'), lambda: self.clean('logs')),
                ('parts', tr('临时下载'), tr('视频目录'), lambda: self.open_folder(True)),
                ('history', tr('下载历史'), tr('查看历史'), lambda: self.shell.navigate('history')),
                ('cookies', tr('Cookie 文件'), tr('站点设置'), lambda: settings.select_category('sites')))):
            rows.addWidget(settings._label(name, 'body'), i, 0)
            self.values[key] = settings._label('—')
            rows.addWidget(self.values[key], i, 1)
            self.actions[key] = settings._button(action, callback)
            rows.addWidget(self.actions[key], i, 2, Qt.AlignmentFlag.AlignRight)
        card.addLayout(rows)
        self.note = settings._label('')
        card.addWidget(self.note)
        self.refresh_button = settings._button(tr('刷新统计'), self.refresh)
        card.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignLeft)
        folders = settings._card(panel, tr('数据位置'),
                                 tr('临时下载统计传输缓存和视频目录前两层中的分段及 .part 文件。清理日志会保留当天的文件。'))
        self.location = settings._label('')
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        folders.addWidget(self.location)
        folders.addWidget(settings._button(tr('打开数据目录'), lambda: self.open_folder(False)),
                          0, Qt.AlignmentFlag.AlignLeft)
        self.update_actions()

    def paths(self):
        return self.settings.path_manager() if self.settings.path_manager else PathManager.legacy(self.settings.root_dir)

    def open_folder(self, videos):
        paths = self.paths()
        path = paths.video_dir if videos else paths.data_dir
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.shell.set_status(tr('无法打开该目录。'))

    def update_actions(self):
        flow = getattr(self.shell, 'workflow', None)
        busy = self.busy or self.settings._migration_busy or self.settings._cookie_busy
        self.refresh_button.setEnabled(not busy)
        for key in ('covers', 'logs'):
            active = flow and (flow.running or flow.preview_busy or flow._closing)
            self.actions[key].setEnabled(not busy and not active and bool(self.items.get(key)))
            self.actions[key].setToolTip(tr('请等待解析和下载任务结束。') if active else '')

    def refresh(self):
        if not self.busy and not self.settings._migration_busy:
            self._start()

    def clean(self, kind):
        self.update_actions()
        if not self.actions[kind].isEnabled() or self._seen_paths != self.paths():
            return
        selected = tuple(self.items[kind])
        title = self.actions[kind].text()
        prompt = format_count('将永久删除 {0} 个文件，约 {1}。确定继续吗？', len(selected), size(sum(x.size for x in selected)))
        answer = QMessageBox.question(self, title, prompt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        self.update_actions()
        if (answer == QMessageBox.StandardButton.Yes and self.actions[kind].isEnabled()
                and self._seen_paths == self.paths() and not self.shell._is_closing):
            self._start(kind, selected)

    def _start(self, kind=None, selected=()):
        paths = self.paths()
        history = self.shell.history
        roots = tuple(history.roots())
        data_roots = tuple(history.data_roots()) if history.data_roots else ()
        hidden = set(history.hidden)
        self.busy = True
        self.cleaning = kind is not None
        self.note.setText(tr('正在清理…') if kind else tr('正在统计…'))
        self.location.setText(str(paths.data_dir))
        self.items = {}
        self.update_actions()
        self.settings.update_actions()
        if self.cleaning:
            self.settings.migration_busy_changed.emit()

        def work():
            result = None
            details = ''
            try:
                if kind:
                    removed, freed, skipped = remove_reviewed(paths, kind, selected)
                    details = format_count('已清理 {0} 个文件，释放 {1}，跳过 {2} 个。', removed, size(freed), skipped)
                totals, removable, incomplete = inspect_data(paths)
                try:
                    rows = load_history(roots, data_roots=data_roots) if data_roots else load_history(roots)
                    count = sum(history_key(row) not in hidden for row in rows)
                except Exception:
                    count = None
                    incomplete.add('history')
                result = totals, removable, count
                if incomplete:
                    details += tr('部分目录无法读取，统计可能不完整。')
            except Exception:
                details += tr('操作未完成，请检查目录权限。')
            self.finished.emit(paths, result, details)

        self._worker = threading.Thread(target=work, name='local-data-usage', daemon=True)
        self._worker.start()

    def _loaded(self, paths, result, details):
        was_cleaning = self.cleaning
        self.busy = self.cleaning = False
        if self.shell._is_closing:
            return
        if was_cleaning:
            self.settings.migration_busy_changed.emit()
        if paths != self.paths():
            self.refresh()
            return
        self._seen_paths = paths
        self.note.setText(details)
        for value in self.values.values():
            value.setText('—')
        if result:
            totals, self.items, count = result
            for key, (amount, length) in totals.items():
                self.values[key].setText(format_count('{0} 个文件 · {1}', amount, size(length)))
            self.values['history'].setText('—' if count is None else format_count('{0} 条记录', count))
        self.settings.update_actions()

    def workers_alive(self):
        return self.busy or bool(self._worker and self._worker.is_alive())
