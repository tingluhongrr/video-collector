"""Download history view over the existing reports, metadata and archive."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QProcess, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QStackedWidget, QTableView,
    QVBoxLayout, QWidget,
)

from download_history import available_files, load_history, search_history
from persistence import atomic_json
from qt_shell import GlassMenu
from localization import format_count, tr


HIDDEN_HISTORY_FILENAME = 'history-hidden.json'
HISTORY_STATES = {'available': '已完成', 'missing': '原文件未找到', 'unknown': '仅有下载记录'}


def history_key(row):
    """Keep separate downloaded copies visible unless each is dismissed."""
    directory = row.get('directory') or row.get('output') or ''
    identity = (os.path.normcase(directory), row.get('platform', ''),
                row.get('video_id') or row.get('url', ''))
    if row.get('output_layout') == 'flat' and row.get('files'):
        identity += tuple(sorted(os.path.normcase(path) for path in row['files']))
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode('utf-8')).hexdigest()


def _read_hidden(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return set()
    records = data.get('hidden') if isinstance(data, dict) else None
    if not isinstance(records, list):
        return set()
    return {key for key in records if isinstance(key, str) and len(key) == 64
            and all(char in '0123456789abcdef' for char in key)}


class HistoryModel(QAbstractTableModel):
    columns = ('视频名称', '下载结果', '下载时间', '保存位置')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def replace_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(self.columns[section])
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        row = self.rows[index.row()]
        values = (row['title'], tr(HISTORY_STATES.get(row['availability'], '仅有下载记录')),
                  row.get('download_date') or '—', row.get('directory') or row.get('output') or '—')
        return values[index.column()]


class QtHistory(QWidget):
    _scan_result = Signal(object, str)

    def __init__(self, shell, *, root_dir, roots, add_root, redownload, busy_reason,
                 data_roots=None, hidden_path=None):
        super().__init__()
        self.shell = shell
        self.roots = roots
        self.add_root = add_root
        self.redownload = redownload
        self.busy_reason = busy_reason
        self.data_roots = data_roots
        self.hidden_path = Path(hidden_path) if hidden_path is not None else Path(root_dir) / HIDDEN_HISTORY_FILENAME
        self.hidden = _read_hidden(self.hidden_path)
        self.rows = []
        self._remaining_count = 0
        self._worker = None
        self._loading = self._pending = self._closed = False
        self._scan_result.connect(self._loaded)

        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('搜索标题、链接、编号或路径'))
        self.search.setAccessibleName(tr('搜索下载历史'))
        self.search.setClearButtonEnabled(True)
        self.filter_delay = QTimer(self)
        self.filter_delay.setSingleShot(True)
        self.filter_delay.setInterval(100)
        self.filter_delay.timeout.connect(self._filter)
        self.search.textChanged.connect(lambda: self.filter_delay.start())
        self.add_button = self._button(tr('添加旧目录'), self.add_directory)
        self.add_button.setToolTip(tr('添加以前保存视频的根目录。'))
        self.refresh_button = self._button(tr('刷新'), self.refresh)
        self.toolbar = QGridLayout()
        self.toolbar.setColumnStretch(0, 1)
        self.toolbar.addWidget(self.search, 0, 0)
        self.toolbar.addWidget(self.add_button, 0, 1)
        self.toolbar.addWidget(self.refresh_button, 0, 2)
        self.recover_button = self._button(tr('批量补下载'), self.recover_missing)
        self.toolbar.addWidget(self.recover_button, 0, 3)
        self.outer.addLayout(self.toolbar)

        self.card = QFrame()
        self.card.setProperty('role', 'card')
        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setSpacing(0)
        self.content = QStackedWidget()
        self.table = QTableView()
        self.table.setAccessibleName(tr('下载历史记录'))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.model = HistoryModel(self.table)
        self.table.setModel(self.model)
        self.content.addWidget(self.table)
        self.empty = self._label(tr('还没有下载记录。完成下载后可在这里查找文件。'))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.content.addWidget(self.empty)
        self.content.setCurrentWidget(self.empty)
        self.card_layout.addWidget(self.content)
        self.outer.addWidget(self.card, 1)
        self.summary = self._label(tr('进入此页时会读取下载历史。'))
        self.outer.addWidget(self.summary)
        self.details = self._label('')
        self.details.hide()
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.outer.addWidget(self.details)

        self.open_button = self._button(tr('打开文件'), self.open_selected)
        self.locate_button = self._button(tr('定位文件夹'), self.locate_selected)
        self.copy_button = self._button(tr('复制路径'), self.copy_path)
        self.redownload_button = self._button(tr('重新下载'), self.redownload_selected, 'primary')
        self.delete_button = self._button(tr('移除记录'), self.delete_selected)
        self.clear_button = self._button(tr('清空历史'), self.clear_history, 'danger')
        self.actions = QGridLayout()
        for index, button in enumerate((self.open_button, self.locate_button, self.copy_button,
                                        self.redownload_button, self.delete_button, self.clear_button)):
            self.actions.addWidget(button, index // 3, index % 3)
        self.outer.addLayout(self.actions)
        self.table.selectionModel().selectionChanged.connect(self.update_actions)
        self.table.doubleClicked.connect(lambda _: self.locate_selected())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.search_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self.search_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.search_shortcut.activated.connect(self.search.setFocus)
        self.clear_search_shortcut = QShortcut(QKeySequence('Esc'), self.search)
        self.clear_search_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.clear_search_shortcut.activated.connect(self.search.clear)
        self.shell.appearance_changed.connect(self.update_appearance)
        self.update_appearance()
        self.update_actions()

    @staticmethod
    def _button(text, callback, role=''):
        button = QPushButton(text)
        if role:
            button.setProperty('role', role)
        button.clicked.connect(callback)
        return button

    @staticmethod
    def _label(text):
        label = QLabel(text)
        label.setProperty('role', 'muted')
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def update_appearance(self):
        m = self.shell.metrics
        for layout in (self.outer, self.toolbar, self.actions):
            layout.setSpacing(m.px(8))
        margin = m.px(5)
        self.card_layout.setContentsMargins(margin, margin, margin, margin)
        self.empty.setContentsMargins(m.px(12), 0, m.px(12), 0)
        self.content.setMinimumHeight(m.px(220))
        row_height = m.px(36)
        self.table.verticalHeader().setMinimumSectionSize(row_height)
        self.table.verticalHeader().setDefaultSectionSize(row_height)
        for column, width in enumerate((232, 133, 125, 180)):
            self.table.setColumnWidth(column, m.px(width))

    def workers_alive(self):
        return self._worker is not None and self._worker.is_alive()

    def refresh(self):
        if self._closed:
            return
        if self._loading:
            self._pending = True
            return
        roots = tuple(self.roots())
        data_roots = tuple(self.data_roots()) if self.data_roots else ()
        self._loading = True
        self.summary.setText(tr('正在读取下载历史…'))
        self.empty.setText(tr('正在读取下载历史…'))
        self.update_actions()

        def scan():
            try:
                rows = load_history(roots, data_roots=data_roots) if data_roots else load_history(roots)
                error = ''
            except Exception:
                rows, error = [], tr('无法读取历史记录。请检查下载目录和访问权限后刷新。')
            self._scan_result.emit(rows, error)

        self._worker = threading.Thread(target=scan, name='download-history', daemon=True)
        self._worker.start()

    def cancel_refresh(self):
        self._closed, self._pending = True, False
        self.filter_delay.stop()

    def _loaded(self, rows, error):
        if self._closed:
            return
        self._loading = False
        if error:
            self.summary.setText(error)
            self.update_actions()
            if not self.rows:
                self.empty.setText(error)
        else:
            self.rows = rows
            self.hidden.update(_read_hidden(self.hidden_path))
            self._filter()
        if self._pending:
            self._pending = False
            self.refresh()

    def _filter(self):
        selection = {history_key(row) for row in self._selected()}
        rows = [row for row in self.rows if history_key(row) not in self.hidden]
        self._remaining_count = len(rows)
        query = self.search.text()
        visible = search_history(rows, query)
        self.model.replace_rows(visible)
        if selection:
            retained = QItemSelection()
            for index, row in enumerate(visible):
                if history_key(row) in selection:
                    cell = self.model.index(index, 0)
                    retained.select(cell, cell)
            flags = QItemSelectionModel.SelectionFlag
            self.table.selectionModel().select(retained, flags.Select | flags.Rows)
        self.empty.setText(tr('没有匹配的记录。可尝试其他关键词。') if query.strip()
                           else tr('还没有下载记录。完成下载后可在这里查找文件。'))
        self.content.setCurrentWidget(self.table if visible else self.empty)
        if not self._loading:
            self.summary.setText(format_count('显示 {0} / {1} 条记录', len(visible), len(rows)))
        self.update_actions()

    def _selected(self):
        return [self.model.rows[index.row()] for index in self.table.selectionModel().selectedRows()]

    def _single(self):
        selected = self._selected()
        return selected[0] if len(selected) == 1 else None

    @staticmethod
    def _action(widget, description, reason):
        widget.setEnabled(not reason)
        widget.setToolTip(reason or description)

    def update_actions(self, *_):
        selected = self._selected()
        row = selected[0] if len(selected) == 1 else {}
        single = '' if row else tr('请选择一条记录。')
        full_file = row.get('availability') == 'available'
        has_path = bool(row.get('files') or row.get('directory'))
        self._action(self.open_button, tr('打开已下载的 MP4 文件。'), single or ('' if full_file else tr('原位置未找到视频文件。')))
        self._action(self.locate_button, tr('在文件资源管理器中定位。'), single or ('' if has_path else tr('记录没有保存路径。')))
        self._action(self.copy_button, tr('将保存路径复制到剪贴板。'), single or ('' if has_path else tr('记录没有保存路径。')))
        redownload_reason = single or (tr('旧记录没有原始链接。') if not row.get('url') else self.busy_reason())
        self._action(self.redownload_button, tr('使用原链接重新下载。'), redownload_reason)
        loading = tr('历史记录正在读取。') if self._loading else ''
        self._action(self.recover_button, tr('检查所选记录。未选择时检查当前搜索结果。'),
                     loading or self.busy_reason() or ('' if self.model.rows else tr('没有匹配的记录。可尝试其他关键词。')))
        self._action(self.refresh_button, tr('重新读取已知保存目录。'), loading)
        self._action(self.delete_button, tr('移除所选记录，保留下载文件。'), loading or ('' if selected else tr('请至少选择一条记录。')))
        self._action(self.clear_button, tr('移除全部历史记录，保留下载文件。'),
                     loading or ('' if self._remaining_count else tr('没有可清空的记录。')))
        message = ''
        if row:
            source = row.get('url') or tr('旧记录未保留原链接')
            location = row.get('directory') or row.get('output') or tr('旧记录未保留保存位置')
            message = f'{source}\n{location}'
        elif selected:
            message = format_count('已选择 {0} 条记录。', len(selected))
        self.details.setText(message)
        self.details.setVisible(bool(message))

    def _context_menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        if not self.table.selectionModel().isRowSelected(index.row(), QModelIndex()):
            self.table.selectRow(index.row())
        self.update_actions()
        if previous := getattr(self, '_history_menu', None):
            previous.close()
        menu = self._history_menu = GlassMenu(self.shell, self)
        menu.setToolTipsVisible(True)
        for button in (self.open_button, self.locate_button, self.copy_button, self.redownload_button, self.delete_button):
            action = menu.addAction(button.text())
            action.setToolTip(button.toolTip())
            action.setEnabled(button.isEnabled())
            action.triggered.connect(button.click)
        export = menu.addAction(tr('本地转码'))
        export.setEnabled(any(available_files(row) for row in self._selected()))
        export.triggered.connect(self.convert_selected)
        def dismiss():
            if self._history_menu is menu:
                self._history_menu = None
            menu.deleteLater()

        menu.aboutToHide.connect(dismiss)
        menu.popup_at(self.table.viewport().mapToGlobal(position))

    def convert_selected(self):
        from qt_media_tools import open_tools
        sources = [path for row in self._selected() for path in available_files(row)]
        if sources:
            return open_tools(self.shell, 'local', local_files=sources)

    def add_directory(self):
        selected = QFileDialog.getExistingDirectory(
            self, tr('选择以前的视频保存根目录'), '',
            options=QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog,
        )
        if selected:
            self.add_root(Path(selected))
            self.refresh()

    def open_selected(self):
        if row := self._single():
            files = available_files(row)
            if not files or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0]))):
                self.shell.set_status(tr('无法打开视频文件。请检查保存目录，或从历史页重新下载。'))

    def locate_selected(self):
        if row := self._single():
            files = available_files(row)
            if files and os.name == 'nt':
                started, _ = QProcess.startDetached('explorer.exe', ['/select,' + str(files[0])])
                if started:
                    return
            directory = files[0].parent if files else row.get('directory')
            try:
                if directory and Path(directory).is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                    return
            except (OSError, ValueError):
                pass
            self.shell.set_status(tr('原文件夹未找到。可添加移动后的视频所在目录，再刷新历史。'))

    def copy_path(self):
        if row := self._single():
            path = row['files'][0] if row.get('files') else row.get('directory')
            if path:
                QApplication.clipboard().setText(path)
                self.shell.set_status(tr('保存路径已复制。'))

    def recover_missing(self):
        from qt_preflight import show_check
        if self.recover_button.isEnabled():
            return show_check(self.shell, self._selected() or list(self.model.rows))

    def redownload_selected(self):
        if (row := self._single()) and row.get('url') and not self.busy_reason():
            self.redownload(row)
        self.update_actions()

    def delete_selected(self):
        self._hide_rows(self._selected(), tr('移除记录'))

    def clear_history(self):
        self._hide_rows(self.rows, tr('清空历史'))

    def _hide_rows(self, rows, title):
        if self._loading:
            return
        keys = {history_key(row) for row in rows} - self.hidden
        if not keys:
            return
        answer = QMessageBox.question(self, title, format_count('从列表隐藏 {0} 条记录？视频和原始报告将保留。', len(keys)),
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        hidden = self.hidden | _read_hidden(self.hidden_path) | keys
        try:
            atomic_json(self.hidden_path, {'hidden': sorted(hidden)})
        except OSError:
            self.shell.set_status(tr('无法保存历史变更。请检查程序目录权限。'))
            return
        self.hidden = hidden
        self._filter()
        self.shell.set_status(format_count('已从历史移除 {0} 条记录。下载文件已保留。', len(keys)))
