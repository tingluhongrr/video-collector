"""Video collection workbench with a shared task table."""
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QPointF, QRect, QRectF, QSize, Qt, QSignalBlocker, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFrame, QGridLayout, QHeaderView, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSplitter, QStackedLayout, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTabBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from collector import local_download_date, parse_inputs
from download_history import available_files
from download_plan import estimate, render_name, totals
from qt_shell import GlassMenu, StatusLabel
from site_config import DEFAULT_LAYOUT, directory_preference, download_file_preferences, layout_preferences
from localization import format_count, tr

PLATFORMS = {'youtube': 'YouTube', 'bilibili': '哔哩哔哩', 'douyin': '抖音'}
KEY = Qt.ItemDataRole.UserRole
RUNNING_STATES = {'download_waiting', 'download_active', 'paused'}
STAGES = {
    'extracting': '正在解析', 'downloading': '下载中', 'processing': '媒体处理中',
    'encoding': '兼容编码中', 'verifying': '校验中', 'downloaded': '已完成',
    'metadata_saved': '信息已保存', 'failed': '下载失败', 'paused': '已暂停',
    'cancelled': '已取消', 'skipped_archive': '已完成 · 命中历史',
}


def label(text='', role='muted'):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty('role', role)
    widget.setWordWrap(True)
    widget.setMinimumWidth(0)
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return widget


def button(text, on_click, role=None):
    widget = QPushButton(text)
    if role:
        widget.setProperty('role', role)
    widget.clicked.connect(on_click)
    return widget


def card():
    frame = QFrame()
    frame.setProperty('role', 'card')
    return frame, QVBoxLayout(frame)


def duration(seconds):
    if seconds is None:
        return '—'
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}:{minutes:02}:{seconds:02}' if hours else f'{minutes}:{seconds:02}'


def size(value):
    if not isinstance(value, (int, float)) or value < 0:
        return '—'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024


def fraction(done, total):
    if isinstance(done, (int, float)) and isinstance(total, (int, float)) and total > 0:
        return min(100, max(0, round(done * 100 / total)))
    return None


def location(item):
    if item.get('state') in RUNNING_STATES:
        return [], ''
    result = item.get('download_result') or {}
    files = available_files(result)
    directory = result.get('directory') or (str(files[0].parent) if files else '')
    return files, directory


def open_path(shell, target):
    try:
        os.startfile(str(target))
    except (OSError, ValueError) as exc:
        shell.set_status(tr('无法打开该位置。') + str(exc))


def status_tone(text):
    if any(word in text for word in ('失败', '无效', '错误')):
        return 'error'
    if any(word in text for word in ('暂停', '取消', '未找到', '重复', '部分', '待确认', '画质已跳过')):
        return 'warning'
    if any(word in text for word in ('成功', '完成', '已下载', '已保存')):
        return 'success'
    if any(word in text for word in ('正在', '下载中', '解析中', '验证', '校验', '处理', '保存中')):
        return 'info'
    return ''


class WorkbenchRowDelegate(QStyledItemDelegate):
    """Paint visible task rows while leaving selection and data in the Qt model."""

    def __init__(self, page):
        super().__init__(page.table)
        self.page = page

    def paint(self, painter, option, index):
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        original_text, thumbnail = item.text, QIcon(item.icon)
        status_column = 1 if self.page.transfer else 3
        operation = not self.page.transfer and index.column() == 4
        title = index.column() == 0
        state = index.column() == status_column
        if title or state or operation:
            item.text = ''
            item.icon = QIcon()
        table = self.page.table
        table.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, table)

        m = self.page.shell.metrics
        c, px = m.colors, m.px
        painter.save()
        painter.setClipRect(item.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(c.separator))
        painter.drawLine(item.rect.bottomLeft(), item.rect.bottomRight())
        rect = item.rect.adjusted(px(8), 0, -px(8), -1)
        if rect.width() > 0 and title:
            self._paint_title(painter, item, rect, original_text, thumbnail)
        elif rect.width() > 0 and state:
            self._paint_state(painter, item, rect, original_text, index.data(KEY + 1) or '')
        elif rect.width() > 0 and operation:
            self._paint_operation(painter, item, rect)
        painter.restore()

    def _paint_title(self, painter, item, rect, title, thumbnail):
        m = self.page.shell.metrics
        width = min(m.px(56), rect.width() - m.px(46))
        height = round(width * 9 / 16)
        if not thumbnail.isNull() and width >= m.px(32):
            frame = QRect(rect.x(), rect.center().y() - height // 2, width, height)
            dpr = item.widget.devicePixelRatioF()
            image = thumbnail.pixmap(QSize(round(width * dpr), round(height * dpr)))
            if not image.isNull():
                rendered = image.size().scaled(frame.size(), Qt.AspectRatioMode.KeepAspectRatio)
                target = QRect(0, 0, rendered.width(), rendered.height())
                target.moveCenter(frame.center())
                corners = QPainterPath()
                corners.addRoundedRect(QRectF(frame), m.px(6), m.px(6))
                painter.save()
                painter.setClipPath(corners, Qt.ClipOperation.IntersectClip)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.fillRect(frame, QColor(m.colors.preview))
                painter.drawPixmap(target, image, image.rect())
                painter.restore()
                rect.setLeft(frame.right() + m.px(9))
        font = QFont(item.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(m.colors.ink))
        text = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    def _paint_state(self, painter, item, rect, text, tone):
        m = self.page.shell.metrics
        c = m.colors
        if tone:
            foreground = c.accent if tone == 'info' else getattr(c, tone)
            background = getattr(c, f'{tone}_tint')
        else:
            foreground, background = c.muted, c.control
        painter.setFont(item.font)
        padding = m.px(7)
        text = item.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width() - 2 * padding)
        if not text:
            return
        height = min(rect.height(), item.fontMetrics.height() + m.px(4))
        chip = QRectF(rect.x(), rect.center().y() - height / 2,
                      item.fontMetrics.horizontalAdvance(text) + 2 * padding, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(chip, height / 2, height / 2)
        painter.setPen(QColor(foreground))
        painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_operation(self, painter, item, rect):
        m = self.page.shell.metrics
        size = min(rect.width(), m.px(25))
        hit = QRectF(0, 0, size, size)
        hit.moveCenter(QPointF(rect.center()))
        hovered = bool(item.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(m.colors.hover if hovered else m.colors.control))
        painter.drawRoundedRect(hit, m.px(7), m.px(7))
        painter.setBrush(QColor(m.colors.ink))
        radius = min(size / 10, m.px(2))
        for offset in (-1, 0, 1):
            painter.drawEllipse(hit.center() + QPointF(offset * 3 * radius, 0), radius, radius)


class TasksPage(QWidget):
    def __init__(self, shell, workflow, *, transfer):
        super().__init__()
        self.shell, self.workflow, self.transfer = shell, workflow, transfer
        self._rows, self._row_data, self._icons = (), {}, {}
        self._verified_sizes = {}
        self._spacing, self._cards = [], []
        self.layout_root = QVBoxLayout(self)
        self.layout_root.setContentsMargins(0, 0, 0, 0)
        self._spacing.append(self.layout_root)
        self.table = QTableWidget(self)
        self.table.setObjectName('transferTable' if transfer else 'collectionTable')
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemSelectionChanged.connect(self.update_selection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setMouseTracking(True)
        self.table.setItemDelegate(WorkbenchRowDelegate(self))
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.table.setMinimumWidth(0)
        if not transfer:
            self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        headings = (tr('视频名称'), tr('状态'), tr('进度'), tr('速度'), tr('大小'), tr('保存位置')) if transfer else (
            tr('视频标题'), tr('作者'), tr('时长'), tr('任务状态'), tr('操作'))
        self.table.setColumnCount(len(headings))
        self.table.setHorizontalHeaderLabels(headings)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.empty = label(tr('下载队列为空。可以从视频采集页面开始。') if transfer else tr('添加视频链接后，解析结果会显示在这里。'))
        shell.appearance_changed.connect(self.resize_controls)
        workflow.changed.connect(self.refresh)

    def section(self):
        frame, layout = card()
        self._cards.append(layout)
        self.layout_root.addWidget(frame)
        return layout

    def actions_row(self, parent, *widgets):
        row = QHBoxLayout()
        self._spacing.append(row)
        for widget in widgets:
            row.addWidget(widget)
        row.addStretch(1)
        parent.addLayout(row)
        return row

    def resize_controls(self):
        px = self.shell.metrics.px
        for layout in self._spacing:
            layout.setSpacing(px(9))
        for layout in self._cards:
            layout.setSpacing(px(10))
            layout.setContentsMargins(px(16), px(14), px(16), px(14))
        self.table.setIconSize(QSize(px(56), px(32)))
        self.table.horizontalHeader().setMinimumSectionSize(px(40))
        self.table.verticalHeader().setDefaultSectionSize(px(43 if self.transfer else 47))
        header = self.table.horizontalHeader()
        for index, width in enumerate((114, 72, 86, 82, 146) if self.transfer else (73, 49, 105, 42), 1):
            title = self.table.horizontalHeaderItem(index).text()
            self.table.setColumnWidth(index, max(px(width), header.fontMetrics().horizontalAdvance(title) + px(18)))
        self._row_data.clear()
        self.refresh()

    def keys(self):
        return list(dict.fromkeys(self.table.item(index.row(), 0).data(KEY)
                                  for index in sorted(self.table.selectionModel().selectedRows(),
                                                      key=lambda row: row.row())
                                  if self.table.item(index.row(), 0) is not None))

    def select_first(self):
        if self.table.rowCount() and not self.keys():
            self.table.selectRow(0)

    def title_for(self, item):
        return (item.get('preview') or {}).get('title') or item.get('url', tr('未命名视频'))

    @property
    def records(self):
        return self.workflow.items

    def matching_rows(self):
        for key, item in self.records.items():
            if self.transfer:
                if item.get('progress') or item.get('download_result') or item.get('download_queued'):
                    yield key
                continue
            query = self.search.text().strip().casefold()
            info = item.get('preview') or {}
            searchable = (self.title_for(item), item.get('url', ''), info.get('uploader') or '',
                          tr(PLATFORMS.get(info.get('platform'), '')), tr(item.get('status', '')))
            if not query or all(word in ' '.join(searchable).casefold() for word in query.split()):
                yield key

    def verified_sizes(self, key, result):
        """Cache the actual MP4 sizes for this completion, excluding sidecar files."""
        if self._verified_sizes.get(key, (None, None))[0] is not result:
            lengths = {}
            for path in available_files(result):
                try:
                    lengths[path] = path.stat().st_size
                except OSError:
                    continue
            self._verified_sizes[key] = (result, lengths)
        return self._verified_sizes[key][1]

    def display_row(self, row, key, item):
        info = item.get('preview') or {}
        result = item.get('download_result') or {}
        progress = item.get('progress') or {}
        state = item.get('status') or tr('等待解析')
        if item.get('state') in RUNNING_STATES:
            result = {}
        error = str(result.get('error') or item.get('error') or '')
        hint = str(result.get('hint') or '')
        if self.transfer:
            current_stage = progress.get('stage')
            if item.get('state') == 'download_active':
                state = STAGES.get(current_stage, state)
            progress_percent = fraction(progress.get('downloaded'), progress.get('total'))
            completed = result.get('status') == 'downloaded'
            percent = '100%' if completed else f'{progress_percent}%' if progress_percent is not None else '—'
            speed = size(progress['speed']) + '/s' if progress.get('speed') is not None and current_stage == 'downloading' and item.get('state') == 'download_active' else '—'
            total = progress.get('total') or item.get('transfer_total')
            if completed:
                total = sum(self.verified_sizes(key, result).values()) or None
            total = size(total)
            directory = result.get('directory') or ''
            if not directory and item.get('state') in RUNNING_STATES and item.get('target_root'):
                directory = tr('目标根目录 ') + item['target_root']
            values = (self.title_for(item), tr(state), percent, speed, total, str(directory) or '—')
            cover = None
        else:
            values = (self.title_for(item), info.get('uploader') or '—',
                      duration(info.get('duration')), tr(state), '⋯')
            cover = item.get('cover')
        data = values, error, hint, id(cover)
        if self._row_data.get(key) == data:
            return
        self._row_data[key] = data
        for index, value in enumerate(values):
            cell = self.table.item(row, index)
            if cell is None:
                cell = QTableWidgetItem()
                self.table.setItem(row, index, cell)
            cell.setData(KEY, key)
            cell.setText(str(value))
            if not self.transfer and index in (2, 4):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if index == (1 if self.transfer else 3):
                cell.setData(KEY + 1, status_tone(state))
                cell.setData(Qt.ItemDataRole.AccessibleTextRole, tr(state))
            elif not self.transfer and index == 1:
                cell.setForeground(QColor(self.shell.metrics.colors.muted))
            details = (value, error, hint)
            if not self.transfer and index == 0:
                details += (tr(PLATFORMS.get(info.get('platform'), '')),)
            cell.setToolTip(tr('任务操作') if not self.transfer and index == 4 else
                            '\n'.join(dict.fromkeys(part for part in details if part)))
            if not self.transfer and index == 4:
                cell.setData(Qt.ItemDataRole.AccessibleTextRole, tr('任务操作'))
            if index == 0:
                if cover:
                    current = self._icons.get(key)
                    if current is None or current[0] is not cover:
                        pixmap = QPixmap()
                        pixmap.loadFromData(cover)
                        self._icons[key] = (cover, QIcon(pixmap))
                    cell.setIcon(self._icons[key][1])
                else:
                    cell.setIcon(QIcon())

    def refresh(self):
        rows = tuple(self.matching_rows())
        selected = self.keys()
        with QSignalBlocker(self.table):
            if rows != self._rows:
                self._rows = rows
                self._row_data.clear()
                self._icons = {key: value for key, value in self._icons.items() if key in self.records}
                self._verified_sizes = {key: value for key, value in self._verified_sizes.items()
                                        if key in self.records}
                self.table.clearContents()
                self.table.setRowCount(len(rows))
                for row, key in enumerate(rows):
                    self.display_row(row, key, self.records[key])
                selection = self.table.selectionModel()
                flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                for key in selected:
                    if key in rows:
                        selection.select(self.table.model().index(rows.index(key), 0), flags)
                self.select_first()
            else:
                for row, key in enumerate(rows):
                    self.display_row(row, key, self.records[key])
        self.table.setVisible(bool(rows) or not self.transfer)
        if rows and self.transfer:
            px = self.shell.metrics.px
            self.table.setFixedHeight(self.table.horizontalHeader().sizeHint().height()
                                      + self.table.verticalHeader().defaultSectionSize() * min(6, len(rows)) + px(8))
        self.empty.setVisible(not rows)
        self.update_selection()

    def removable(self, keys):
        return self.workflow.remove_disabled_reason(keys)

    @staticmethod
    def enable(widget, reason='', hint=''):
        widget.setEnabled(not reason)
        widget.setToolTip(reason or hint)

    def context_menu(self, pos):
        ix = self.table.indexAt(pos)
        if not ix.isValid():
            return
        self.show_row_menu(ix.row(), pos)

    def show_row_menu(self, row, pos):
        if not self.table.selectionModel().isRowSelected(row):
            self.table.selectRow(row)
        if previous := getattr(self, '_task_menu', None):
            previous.hide()
        menu = GlassMenu(self.shell, self)
        for title, invoke, reason in self.menu_commands():
            action = menu.addAction(title, invoke)
            action.setEnabled(not reason)
            if reason:
                action.setToolTip(reason)
        menu.setToolTipsVisible(True)
        self._task_menu = menu

        def release_menu():
            if self._task_menu is menu:
                self._task_menu = None
            menu.deleteLater()

        menu.aboutToHide.connect(release_menu)
        menu.popup_at(self.table.viewport().mapToGlobal(pos))


class ActionRows(QWidget):
    """Keep related buttons sized to their labels as the pane narrows."""

    def __init__(self, widgets):
        super().__init__()
        self.buttons = widgets
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.rows = []
        for _ in widgets:
            row = QHBoxLayout()
            row.setAlignment(Qt.AlignmentFlag.AlignLeft)
            root.addLayout(row)
            self.rows.append(row)
        for widget in widgets:
            self.rows[0].addWidget(widget)
        self._arrangement = None

    def set_spacing(self, gap):
        self.layout().setSpacing(gap)
        for row in self.rows:
            row.setSpacing(gap)
        self.arrange()

    def arrange(self):
        gap = self.layout().spacing()
        width = self.width()
        groups = [[]]
        used = 0
        for widget in self.buttons:
            required = min(widget.maximumWidth(), widget.sizeHint().width())
            if used and used + gap + required > width:
                groups.append([])
                used = 0
            groups[-1].append(widget)
            used += (gap if used else 0) + required
        arrangement = [len(group) for group in groups]
        if arrangement == self._arrangement:
            return
        self._arrangement = arrangement
        for row in self.rows:
            while row.count():
                row.takeAt(0)
        for row, group in zip(self.rows, groups):
            for widget in group:
                row.addWidget(widget)
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()


class PreviewCover(QLabel):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.render()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self.render()
        return result

    def set_source(self, data, placeholder):
        if data is not getattr(self, '_data', None):
            self._data = data
            self._source = QPixmap()
            if data:
                self._source.loadFromData(data)
            self._rendered = None
        self._placeholder = placeholder
        self.render()

    def render(self):
        image = getattr(self, '_source', None)
        if image is None or image.isNull():
            placeholder = getattr(self, '_placeholder', tr('暂无封面'))
            if self.text() != placeholder:
                self.setText(placeholder)
        else:
            ratio = self.devicePixelRatioF()
            inset = self.contentsMargins()
            width = max(1, self.width() - inset.left() - inset.right())
            height = max(1, self.height() - inset.top() - inset.bottom())
            geometry = (width, height, ratio)
            if geometry == self._rendered:
                return
            self._rendered = geometry
            result = image.scaled(round(width * ratio), round(height * ratio), Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            result.setDevicePixelRatio(ratio)
            self.setPixmap(result)


class CollectionPage(TasksPage):
    def __init__(self, shell, workflow, show_download_settings, *, progress_strip=None):
        super().__init__(shell, workflow, transfer=False)
        self.setObjectName('collectionPage')
        self.progress_strip = progress_strip
        self._action_rows = []
        self.show_download_settings = show_download_settings
        self._playing_result = None
        self._playing_files = []
        self._quality_choices = None
        self._restore_timer = QTimer(self, interval=0, singleShot=True)
        self._restore_timer.timeout.connect(self.restore_layout)
        self._layout_save_timer = QTimer(self, interval=220, singleShot=True)
        self._layout_save_timer.timeout.connect(shell.save_preferences)

        self.columns = self._split(Qt.Orientation.Horizontal, 'collectionColumns')
        self.columns.addWidget(self._build_inputs())
        self.columns.addWidget(self._build_preview())
        self.columns.setStretchFactor(0, 1)
        self.columns.setStretchFactor(1, 1)
        self.columns.splitterMoved.connect(self._column_moved)
        self.vertical_split = self._split(Qt.Orientation.Vertical, 'collectionProgressSplit')
        self.vertical_split.addWidget(self.columns)
        self.vertical_split.setStretchFactor(0, 1)
        if progress_strip is not None:
            self.vertical_split.addWidget(progress_strip)
            self.vertical_split.setStretchFactor(1, 0)
            self.vertical_split.splitterMoved.connect(self._progress_moved)
            progress_strip.collapsed_changed.connect(self._progress_toggled)
        self.layout_root.addWidget(self.vertical_split)
        self.layout_root.setSpacing(0)
        if hasattr(shell, 'layout_reset'):
            shell.layout_reset.connect(self.reset_layout)
        self.workflow.directory_changed.connect(self.refresh_output)
        self.refresh_output()
        self.resize_controls()

    @staticmethod
    def _split(orientation, name):
        split = QSplitter(orientation)
        split.setObjectName(name)
        split.setChildrenCollapsible(False)
        return split

    @staticmethod
    def _scroll(widget, name):
        scroll = QScrollArea()
        scroll.setObjectName(name)
        scroll.setProperty('role', 'pageScroll')
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(widget)
        scroll.setWidget(content)
        return scroll

    def _actions(self, layout, *widgets):
        controls = ActionRows(widgets)
        self._action_rows.append(controls)
        layout.addWidget(controls)
        return controls

    @staticmethod
    def workspace_panel():
        frame, layout = card()
        frame.setProperty('role', 'workspaceSection')
        return frame, layout

    def _build_inputs(self):
        body, root = QWidget(), QVBoxLayout()
        body.setLayout(root)
        root.setContentsMargins(0, 0, 0, 0)
        self._spacing.append(root)

        input_frame, input_box = self.workspace_panel()
        self._cards.append(input_box)
        root.addWidget(input_frame)
        heading = QHBoxLayout()
        heading.addWidget(label(tr('添加视频链接'), 'section'), 1)
        self.tools_button = button(tr('视频工具'), lambda: self.open_tools(), 'subtle')
        self.tools_button.setToolTip(tr('片段下载、仅下载封面、本地转码和下载方案'))
        heading.addWidget(self.tools_button)
        self.clear_button = button(tr('清空'), self.clear_links, 'subtle')
        heading.addWidget(self.clear_button)
        input_box.addLayout(heading)
        self.links = QPlainTextEdit()
        self.links.setObjectName('videoLinks')
        self.links.setPlaceholderText(tr('粘贴视频链接或分享文本，每行可添加一个视频'))
        self.links.setTabChangesFocus(True)
        self.timer = QTimer(self, interval=650, singleShot=True)
        self.timer.timeout.connect(self.auto_parse)
        self.seen = set()
        self.links.textChanged.connect(self.timer.start)
        self.workflow.changed.connect(self.retry_pending)
        self.workflow.preview_added.connect(self.select_added)
        self.pending = False
        input_box.addWidget(self.links, 1)
        self.parse = button(tr('添加并解析'), self.parse_links, 'primary')
        self.import_text = button(tr('导入 TXT'), self.import_links)
        self._actions(input_box, self.parse, self.import_text, button(tr('粘贴'), self.paste, 'subtle'))
        self.parse_status = label(tr('等待添加链接'))
        self.parse_status.setWordWrap(False)
        input_box.addWidget(self.parse_status)

        listing_frame, listing = self.workspace_panel()
        self._cards.append(listing)
        root.addWidget(listing_frame, 1)
        table_heading = QHBoxLayout()
        table_title = label(tr('视频列表'), 'section')
        table_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        table_heading.addWidget(table_title)
        self.queue_count = label(tr('0 项'))
        table_heading.addWidget(self.queue_count, 1)
        self.select_button = button(tr('全选'), self.table.selectAll, 'subtle')
        self.remove_button = button(tr('移除'), lambda: self.workflow.remove(self.keys()), 'subtle')
        table_heading.addWidget(self.select_button)
        table_heading.addWidget(self.remove_button)
        listing.addLayout(table_heading)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('筛选标题、作者、来源或状态'))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        listing.addWidget(self.search)
        table_container = QWidget()
        stack = QStackedLayout(table_container)
        stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        stack.addWidget(self.table)
        stack.addWidget(self.empty)
        stack.setCurrentWidget(self.empty)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setContentsMargins(12, 36, 12, 12)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        listing.addWidget(table_container, 1)
        self.table.cellClicked.connect(self._operation_clicked)
        self.dedupe_button = button(tr('移除重复项'), self.deduplicate, 'subtle')
        self.dedupe_button.setToolTip(tr('移除筛选结果中的重复视频'))
        listing.addWidget(self.dedupe_button, 0, Qt.AlignmentFlag.AlignLeft)
        return self._scroll(body, 'collectionLeftPane')

    def _build_preview(self):
        self.preview_split = self._split(Qt.Orientation.Vertical, 'collectionPreviewSplit')
        self.preview_split.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        preview, preview_body = self.workspace_panel()
        self._cards.append(preview_body)
        heading = QHBoxLayout()
        preview_title = label(tr('视频预览'), 'section')
        preview_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        heading.addWidget(preview_title)
        heading.addStretch(1)
        self.preview_state = label('', 'badge')
        self.preview_state.setWordWrap(False)
        self.preview_state.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.preview_state.hide()
        heading.addWidget(self.preview_state)
        preview_body.addLayout(heading)
        self.cover = PreviewCover(tr('暂无封面'))
        self.cover.setObjectName('videoCover')
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover.setAccessibleName(tr('视频封面'))
        self.cover.setWordWrap(True)
        self.cover.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        preview_body.addWidget(self.cover, 1)
        self.open_source = button(tr('打开原视频'), self.open_original, 'subtle')
        self.play_file = button(tr('播放已下载文件'), self.open_selected_file, 'subtle')
        self._actions(preview_body, self.open_source, self.play_file)

        details, body = self.workspace_panel()
        self._cards.append(body)
        self.title = label('', 'section')
        self.metadata = label()
        self.detail_state = label()
        self.available_quality = label()
        self.filename_preview = label()
        self.filename_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.description = label()
        for widget in (self.title, self.metadata, self.filename_preview, self.detail_state,
                       self.available_quality, self.description):
            body.addWidget(widget)
        body.addStretch(1)
        self.preview_view = self._scroll(preview, 'collectionPreviewPane')
        self.detail_view = self._scroll(details, 'collectionDetailsPane')
        self.preview_split.addWidget(self.preview_view)
        self.preview_split.addWidget(self.detail_view)
        self.preview_split.setStretchFactor(0, 0)
        self.preview_split.setStretchFactor(1, 1)
        self.preview_split.splitterMoved.connect(self._preview_moved)
        self.right_pane = QWidget()
        self.right_pane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.right_pane.installEventFilter(self)
        right_layout = QVBoxLayout(self.right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self._spacing.append(right_layout)
        self.compact_tabs = QTabBar()
        self.compact_tabs.setAccessibleName(tr('小窗口下载面板'))
        for text in (tr('下载'), tr('预览'), tr('详情')):
            self.compact_tabs.addTab(text)
        self.compact_tabs.currentChanged.connect(lambda: self._restore_timer.start())
        self.compact_tabs.hide()
        right_layout.addWidget(self.compact_tabs)
        right_layout.addWidget(self.preview_split, 1)
        self._build_download_settings(right_layout)
        return self.right_pane

    def _build_download_settings(self, right_layout):
        settings, body = self.workspace_panel()
        self._cards.append(body)
        download_heading = self.download_heading = QHBoxLayout()
        self.settings_heading = label(tr('下载设置'), 'section')
        self.settings_heading.setWordWrap(False)
        download_heading.addWidget(self.settings_heading, 1)
        download_heading.addWidget(button(tr('命名与画质'), lambda: self.shell.show_settings_category('plan'), 'subtle'))
        download_heading.addWidget(button(tr('更多设置'), self.show_download_settings, 'subtle'))
        body.addLayout(download_heading)
        self.settings_grid = QGridLayout()
        self.settings_grid.setColumnStretch(1, 1)
        body.addLayout(self.settings_grid)

        self.quality = QComboBox()
        self.quality.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.quality.currentIndexChanged.connect(self.set_quality)
        self.mode = QComboBox()
        self.mode.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.mode.addItem(tr('视频 + 信息'), True)
        self.mode.addItem(tr('仅保存信息'), False)
        self.mode.currentIndexChanged.connect(self.set_mode)
        self.output = QLineEdit()
        self.output.setObjectName('collectionOutput')
        self.output.setPlaceholderText(tr('选择下载保存位置'))
        self.output.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.output.editingFinished.connect(self.remember_output)
        for row, (text, widget) in enumerate(((tr('下载画质'), self.quality), (tr('下载模式'), self.mode))):
            prompt = QLabel(text)
            prompt.setBuddy(widget)
            self.settings_grid.addWidget(prompt, row, 0)
            self.settings_grid.addWidget(widget, row, 1, 1, 2)
        path_label = QLabel(tr('保存位置'))
        path_label.setBuddy(self.output)
        self.settings_grid.addWidget(path_label, 2, 0)
        self.browse_output = button(tr('浏览…'), self.choose_output)
        self.settings_grid.addWidget(self.output, 2, 1)
        self.settings_grid.addWidget(self.browse_output, 2, 2)
        self.download = button(tr('下载所选'), self.start_selected, 'primary')
        self.all_button = button(tr('下载全部'), self.start_all)
        self.check_button = button(tr('下载前检查'), self.preflight)
        self.open_output_button = button(tr('打开目录'), self.open_output, 'subtle')
        self.open_output_button.setAccessibleName(tr('打开目录'))
        self.open_output_button.setToolTip(tr('打开目录'))
        self.settings_view = self._scroll(settings, 'collectionDownloadSettings')
        right_layout.addWidget(self.settings_view)
        footer, actions = self.workspace_panel()
        self.footer = footer
        self._cards.append(actions)
        self.plan_summary = StatusLabel(footer)
        self.plan_summary.setProperty('role', 'muted')
        self.plan_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.plan_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        actions.addWidget(self.plan_summary)
        self.footer_controls = self._actions(actions, self.download, self.all_button, self.check_button, self.open_output_button)
        right_layout.addWidget(footer)

    def _operation_clicked(self, row, column):
        if column == self.table.columnCount() - 1:
            item = self.table.item(row, column)
            if item is not None:
                self.show_row_menu(row, self.table.visualItemRect(item).bottomLeft())

    def resize_controls(self):
        super().resize_controls()
        if not hasattr(self, 'vertical_split'):
            return
        px = self.shell.metrics.px
        for layout in self._cards:
            layout.setContentsMargins(px(12), px(10), px(12), px(10))
            layout.setSpacing(px(6))
        for row in self._action_rows:
            row.set_spacing(px(5))
        self.links.setFixedHeight(px(95))
        self.table.setMinimumHeight(px(112))
        self.cover.setMinimumHeight(px(44))
        self.preview_view.setMinimumHeight(px(76))
        colors = self.shell.metrics.colors
        self.cover.setContentsMargins(px(6), px(6), px(6), px(6))
        self.cover.setStyleSheet(f'background: {colors.preview}; color: {colors.muted}; '
                                 f'border: 1px solid {colors.separator}; border-radius: {px(11)}px;')
        self._update_media_icons()
        self.settings_grid.setHorizontalSpacing(px(9))
        self.settings_grid.setVerticalSpacing(px(6))
        self.columns.setMinimumHeight(px(155))
        self._restore_timer.start()

    def _update_media_icons(self):
        px = self.shell.metrics.px
        for widget, name in ((self.open_source, 'external'), (self.play_file, 'play'),
                             (self.open_output_button, 'folder')):
            widget.setIcon(self.shell.themed_icon(name, size=15))
            widget.setIconSize(QSize(px(15), px(15)))

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, 'open_output_button'):
            self._update_media_icons()
        return result

    def eventFilter(self, watched, event):
        if watched is self.right_pane and event.type() == QEvent.Type.Resize:
            self._restore_timer.start()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_restore_timer'):
            self._restore_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._restore_timer.start()

    @property
    def layout_preferences(self):
        return self.shell.config.setdefault('layout', DEFAULT_LAYOUT.copy())

    @staticmethod
    def _set_split(split, first, second):
        with QSignalBlocker(split):
            split.setSizes([max(1, first), max(1, second)])

    def restore_layout(self):
        layout = self.layout_preferences
        px = self.shell.metrics.px
        if self.progress_strip is not None:
            collapsed = layout.get('progress_collapsed', False)
            with QSignalBlocker(self.progress_strip):
                self.progress_strip.set_collapsed(collapsed)
            collapsed_height = self.progress_strip.collapsed_height()
            self.progress_strip.setMinimumHeight(collapsed_height if collapsed else max(collapsed_height, px(82)))
            self.progress_strip.setMaximumHeight(collapsed_height if collapsed else 16777215)
            available = max(1, self.vertical_split.height() - self.vertical_split.handleWidth())
            height = collapsed_height if collapsed else min(px(layout['progress_height']),
                                                             available - self.columns.minimumHeight())
            self._set_split(self.vertical_split, available - height, height)
        available = max(1, self.columns.width() - self.columns.handleWidth())
        columns_min = min(px(235), available // 3)
        for index in (0, 1):
            self.columns.widget(index).setMinimumWidth(columns_min)
        left = round(available * layout['workspace_left_percent'] / 100)
        self._set_split(self.columns, left, available - left)
        narrow = self.right_pane.width() < px(315)
        short = self.right_pane.height() < px(360)
        required = sum(self.download_heading.itemAt(i).widget().sizeHint().width() for i in range(3))
        self.settings_heading.setVisible(not narrow and not short and self.right_pane.width() >= required + px(44))
        folder_text = '' if narrow else tr('打开目录')
        self.open_output_button.setMaximumWidth(px(32) if narrow else 16777215)
        if folder_text != self.open_output_button.text():
            self.open_output_button.setText(folder_text)
            self.open_output_button.setStyleSheet('padding: 0px;' if narrow else '')
            self.footer_controls.arrange()
        # At large text scales a short window cannot show three stacked
        # scroll areas usefully. Keep the primary actions in view on every tab.
        section = self.compact_tabs.currentIndex()
        self.compact_tabs.setVisible(short)
        self.settings_view.setVisible(not short or section == 0)
        self.preview_view.setMinimumHeight(0 if short else px(76))
        self.detail_view.setMinimumHeight(0 if short else px(70))
        self.preview_view.setVisible(not short or section == 1)
        self.detail_view.setVisible(not short or section == 2)
        self.preview_split.setVisible(not short or section != 0)
        if short:
            self.settings_view.setMinimumHeight(0)
            self.settings_view.setMaximumHeight(16777215)
            self.right_pane.layout().activate()
            return
        desired = self.settings_view.widget().layout().sizeHint().height()
        available = (self.right_pane.height() - self.footer.sizeHint().height()
                     - 2 * self.right_pane.layout().spacing() - self.preview_split.handleWidth())
        budget = max(px(68), min(round(self.right_pane.height() * .55), available - px(155)))
        self.settings_view.setFixedHeight(min(desired, budget))
        self.right_pane.layout().activate()
        available = max(1, self.preview_split.height() - self.preview_split.handleWidth())
        details_minimum = min(px(94), available // 2)
        self.detail_view.setMinimumHeight(details_minimum)
        top = min(px(layout['preview_height']), available - details_minimum)
        self._set_split(self.preview_split, top, available - top)

    def _base_height(self, height):
        return self.shell.metrics.unscaled_px(height)

    def _column_moved(self, _position, _handle):
        left, right = self.columns.sizes()
        if left + right > 0:
            self._set_preference('workspace_left_percent', max(25, min(75, round(100 * left / (left + right)))))

    def _preview_moved(self, _position, _handle):
        self._set_preference('preview_height', max(80, min(1000, self._base_height(self.preview_split.sizes()[0]))))

    def _progress_moved(self, _position, _handle):
        if not self.layout_preferences.get('progress_collapsed'):
            self._set_preference('progress_height', max(75, min(500, self._base_height(self.vertical_split.sizes()[1]))))

    def _progress_toggled(self, collapsed):
        self._set_preference('progress_collapsed', collapsed)
        self.restore_layout()

    def _set_preference(self, key, value):
        preferences = self.layout_preferences
        measured = layout_preferences({**preferences, key: value})
        if preferences.get(key) != measured[key]:
            preferences[key] = measured[key]
            self._layout_save_timer.start()

    def reset_layout(self):
        self._layout_save_timer.stop()
        self._restore_timer.start()

    def persist_layout(self):
        if self._layout_save_timer.isActive():
            self._layout_save_timer.stop()
            self.shell.save_preferences()

    def set_mode(self):
        self.workflow.download_mode = self.mode.currentData()
        self.update_selection()
        if reason := self.workflow.metadata_disabled_reason():
            self.shell.set_status(reason)

    def set_quality(self):
        if quality := self.quality.currentData():
            self.workflow.set_quality(self.keys(), quality)

    def parse_links(self):
        self.timer.stop()
        text = self.links.toPlainText()
        urls, _ = parse_inputs(text)
        if not self.workflow.can_preview:
            self.pending = True
            return
        self.seen.update(urls)
        self.workflow.start_preview(text)

    def auto_parse(self):
        urls, _ = parse_inputs(self.links.toPlainText())
        self.seen.intersection_update(urls)
        fresh = [url for url in urls if url not in self.seen]
        self.pending = False
        if not fresh:
            return
        if not self.workflow.can_preview:
            self.pending = True
            return
        self.pending = False
        self.seen.update(fresh)
        self.workflow.start_preview('\n'.join(fresh), automatic=True)

    def retry_pending(self):
        if self.pending and self.workflow.can_preview:
            self.timer.start()

    def select_added(self, keys):
        selected = set(keys)
        rows = [i for i, key in enumerate(self._rows) if key in selected]
        if not rows:
            return
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            for row in rows:
                self.table.selectionModel().select(self.table.model().index(row, 0), flags)
            self.table.scrollToItem(self.table.item(rows[0], 0))
        self.update_selection()

    def import_links(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('导入链接'), '', tr('文本文件 (*.txt);;所有文件 (*)'))
        if path:
            try:
                self.links.setPlainText(Path(path).read_text(encoding='utf-8-sig'))
            except UnicodeDecodeError:
                try:
                    self.links.setPlainText(Path(path).read_text(encoding='gb18030'))
                except (OSError, UnicodeError) as exc:
                    self.shell.set_status(tr('读取失败。') + str(exc))
                    return
            except OSError as exc:
                self.shell.set_status(tr('读取失败。') + str(exc))
                return
            self.parse_links()

    def paste(self):
        self.links.paste()
        self.links.setFocus()

    def deduplicate(self):
        self.workflow.remove([key for key in self._rows if self.workflow.items[key].get('duplicate_of')])

    def clear_links(self):
        self.timer.stop()
        self.pending = False
        self.seen.clear()
        with QSignalBlocker(self.links):
            self.links.clear()

    def refresh_output(self):
        paths = getattr(self.shell, 'paths', None)
        if not self.output.isModified():
            displayed = str(paths.storage_parent or '') if paths else str(self.workflow.output)
            self.output.setText(displayed)
            self.output.setPlaceholderText(tr('沿用旧版保存位置') if paths and not displayed else tr('选择下载保存位置'))
            self.output.setCursorPosition(0)
        hint = tr('视频：{0}\n程序数据：{1}').format(paths.video_dir, paths.data_dir) if paths else str(self.workflow.output)
        self.output.setToolTip(hint)
        self.enable(self.open_output_button, '' if self.workflow.output else tr('请先选择保存目录。'),
                    str(self.workflow.output))

    def remember_output(self):
        if not self.output.isModified():
            return True
        proposed = directory_preference(self.output.text())
        if not proposed:
            self.shell.set_status(tr('请输入有效的保存位置。'))
            return False
        try:
            path = Path(proposed).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            self.shell.set_status(tr('无法识别保存位置。请重新选择目录。'))
            return False
        if getattr(self.shell, 'paths', None) is not None:
            if not self.shell.change_output(path):
                return False
            self.output.setModified(False)
            self.refresh_output()
            return True
        self.workflow.output = path
        self.output.setModified(False)
        self.workflow.remember_directory(path, select=True)
        self.refresh_output()
        return True

    def choose_output(self):
        paths = getattr(self.shell, 'paths', None)
        current = (paths.storage_parent or paths.video_dir) if paths else self.workflow.output
        selected = QFileDialog.getExistingDirectory(self, tr('选择保存位置'), str(current))
        if not selected:
            return
        if paths is not None:
            self.shell.change_output(Path(selected))
            return
        self.output.setText(selected)
        self.output.setModified(True)
        self.remember_output()

    def open_output(self):
        if not self.remember_output():
            return
        try:
            path = Path(self.workflow.output)
            path.mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError):
            self.shell.set_status(tr('无法打开保存位置。请检查目录及写入权限。'))
            return
        open_path(self.shell, path)

    def selected_item(self):
        selected = self.keys()
        return self.workflow.items.get(selected[0], {}) if selected else {}

    def open_original(self):
        info = self.selected_item().get('preview') or {}
        url = QUrl(info.get('url', ''))
        if url.isValid() and url.host() and url.scheme() in ('http', 'https'):
            if not QDesktopServices.openUrl(url):
                self.shell.set_status(tr('无法打开原视频。请检查默认浏览器设置。'))

    def open_selected_file(self):
        item = self.selected_item()
        keys = self.keys()
        record = self.workflow.downloads.get(keys[0], item) if keys else item
        files, _ = location(record)
        if files:
            open_path(self.shell, files[0])
        else:
            self.shell.set_status(tr('原位置没有可播放的已下载视频。'))

    def open_tools(self, mode=None):
        from qt_media_tools import open_tools
        if mode != 'presets' and not self.remember_output():
            return
        items = [dict(self.workflow.items[key]) for key in self.keys()
                 if self.workflow.items[key].get('preview') and not self.workflow.items[key].get('duplicate_of')]
        if not mode:
            mode = 'clip' if len(items) == 1 else 'covers' if items else 'local'
        return open_tools(self.shell, mode, items)

    def preflight(self):
        from qt_preflight import show_check
        if self.remember_output():
            return show_check(self.shell)

    def start_selected(self):
        if self.remember_output():
            self.workflow.start_download(self.keys())

    def start_all(self):
        if self.remember_output():
            self.workflow.start_download(self.workflow.bulk_candidates())

    def _show_preview(self, item):
        cover_state = str(item.get('cover_state') or tr('暂无封面'))
        message = ('正在解析视频' if item.get('info_pending') else
                   '正在加载封面' if item.get('cover_pending') else
                   '封面获取失败' if item.get('cover_error') else
                   '解析失败' if item.get('error') else '')
        self.cover.set_source(item.get('cover'), tr(message or cover_state))
        self.cover.setToolTip(str(item.get('cover_error') or item.get('error') or tr(cover_state)))
        self.preview_state.setText(tr(message))
        self.preview_state.setVisible(bool(message))
        tone = status_tone(message)
        if self.preview_state.property('tone') != tone:
            self.preview_state.setProperty('tone', tone)
            self.preview_state.style().polish(self.preview_state)

    @staticmethod
    def _quality_name(entry):
        return f"{entry['height']}p" if entry['label'].startswith('?') else entry['label']

    def _show_quality_choices(self, info, quality):
        choices = [(self._quality_name(entry), str(entry['height'])) for entry in info.get('qualities', [])]
        signature = (bool(info), tuple(choices))
        with QSignalBlocker(self.quality):
            if signature != self._quality_choices:
                self._quality_choices = signature
                self.quality.clear()
                if info:
                    self.quality.addItem(tr('最高可用画质'), 'best')
                    for text, height in choices:
                        self.quality.addItem(text, height)
                else:
                    self.quality.addItem(tr('解析后选择画质'))
            current = max(0, self.quality.findData(quality))
            if self.quality.currentIndex() != current:
                self.quality.setCurrentIndex(current)

    def update_plan(self):
        if not hasattr(self, 'plan_summary'):
            return
        workflow, config = self.workflow, self.workflow.config
        item = self.selected_item()
        info = item.get('preview')
        self.filename_preview.setVisible(bool(info and workflow.download_mode))
        if info and workflow.download_mode:
            result = item.get('download_result') or {}
            if result.get('confirmed_files') and result.get('status') in ('downloaded', 'skipped_archive'):
                self.filename_preview.setText(tr('已保存  ') + Path(result['confirmed_files'][0]).name)
            else:
                fmt = estimate(info, item.get('quality', 'best'), config.get('output_profile', 'editing'))
                name = render_name(config.get('filename_template', '{title}'), info, info.get('platform'),
                                   local_download_date(), fmt)
                self.filename_preview.setText(tr('预计文件名  {0}.mp4').format(name))
        if not (workflow.download_mode or workflow.queue_open) or not workflow.can_submit:
            if not self.plan_summary.isHidden():
                self.plan_summary.hide()
                self.plan_summary.set_message('')
                self._restore_timer.start()
            return
        free = self.shell.disk_space.available(workflow.output)

        def describe(scope, values):
            if not values['count']:
                return ''
            parts = [format_count('{0} {1} 项', scope, values['count'])]
            if values['size']:
                parts.append(tr('约 ') + size(values['size']))
            if values['unknown']:
                parts.append(tr('{0} 项大小未知').format(values['unknown']))
            if values['held']:
                action = tr('待确认') if config.get('quality_policy') == 'ask' else tr('将跳过')
                parts.append(tr('{0} 项{1}').format(values['held'], action))
            if values['count'] > values['held'] and config.get('output_profile') != 'original':
                if values['convert'] or not values['uncertain']:
                    parts.append(tr('预计转码 {0} 项').format(values['convert']))
                if values['uncertain']:
                    parts.append(tr('{0} 项转码待定').format(values['uncertain']))
            if free is not None and values['size'] > free:
                parts.insert(0, tr('空间可能不足'))
            return ' · '.join(parts)

        ready = {key: item for key, item in workflow.items.items() if workflow._downloadable(key)}
        chosen = totals((ready[key] for key in self.keys() if key in ready), config)
        all_items = totals((ready[key] for key in workflow.bulk_candidates() if key in ready), config)
        selected = describe(tr('所选'), chosen)
        full = describe(tr('全部'), all_items)
        note = (tr('\n视频目录可用 ') + size(free) if free is not None else '') + (
            tr('\n按当前解析结果预估传输量，未计入已完成、未知大小、待确认或跳过项。\n合并和转码需要额外空间，成品大小以实际文件为准。'))
        for control, summary in ((self.download, selected), (self.all_button, full)):
            if control.isEnabled() and summary:
                control.setToolTip(summary + note)
        if self.plan_summary.isHidden() == bool(full):
            self.plan_summary.setVisible(bool(full))
            if not full:
                self.plan_summary.set_message('')
            self._restore_timer.start()
        if full:
            current = chosen if selected else all_items
            summary = selected or full
            self.plan_summary.set_message(summary)
            self.plan_summary.setToolTip((selected + '\n' if selected and chosen != all_items else '') + full + note)
            low = free is not None and current['size'] > free
            self.plan_summary.setStyleSheet(f'color: {self.shell.metrics.colors.warning};' if low else '')

    def update_selection(self):
        if not hasattr(self, 'quality'):
            return
        selected = self.keys()
        item = self.workflow.items.get(selected[0], {}) if selected else {}
        info = item.get('preview') or {}
        idle = self.workflow.can_preview
        appending = self.workflow.queue_open
        self.title.setText(str(info.get('title') or (tr('解析失败') if item.get('error') else tr('选择视频以查看详情'))))
        self.title.setToolTip(self.title.text())
        self.metadata.setText(' · '.join((tr(PLATFORMS.get(info.get('platform'), '—')),
                                         str(info.get('uploader') or '—'), duration(info.get('duration')))))
        state = item.get('parse_state') or item.get('status') or ''
        self.detail_state.setText(tr(state))
        self.detail_state.setVisible(bool(state))
        qualities = ' / '.join(self._quality_name(entry) for entry in info.get('qualities', []))
        self.available_quality.setText(tr('可用画质 ') + qualities)
        self.available_quality.setVisible(bool(qualities))
        detail = str(item.get('error') or info.get('description') or '')
        self.description.setText(detail if len(detail) <= 180 else detail[:179] + '…')
        self.description.setToolTip(detail)
        self.description.setVisible(bool(detail))
        self._show_preview(item)
        self.enable(self.open_source, '' if info.get('url') else tr('解析成功后可在浏览器打开原视频。'))
        projected = self.workflow.downloads.get(selected[0], item) if selected else item
        result = projected.get('download_result')
        if self._playing_result is not result:
            self._playing_result = result
            self._playing_files = available_files(result) if result else []
        self.enable(self.play_file, '' if self._playing_files else tr('下载完成后可用系统播放器播放。'))
        self.queue_count.setText(format_count('{0} 项', len(self._rows)))
        pending = sum(bool(row.get('info_pending')) for row in self.workflow.items.values())
        active_covers = sum(bool(row.get('cover_pending')) for row in self.workflow.items.values())
        failures = sum(row.get('parse_state') == '解析失败' for row in self.workflow.items.values())
        counts = ' · '.join(format_count('{0} {1} 项', title, count) for title, count in (
            (tr('解析中'), pending), (tr('加载封面'), active_covers), (tr('解析失败'), failures)) if count)
        ready = sum(self.workflow._downloadable(key) for key in self.workflow.items) if appending else 0
        status = counts or (tr('{0} 项可追加到下载队列').format(ready) if ready else
                            tr('可继续粘贴链接或导入 TXT') if appending else
                            tr('视频信息已更新') if self.workflow.items else tr('等待添加链接'))
        self.parse_status.setText(status)
        self.parse_status.setToolTip(status)
        self.enable(self.select_button, '' if self._rows else tr('视频列表为空。'))
        self._show_quality_choices(info, item.get('quality', 'best'))
        editable = info and idle and (not appending or any(self.workflow._downloadable(k) for k in selected))
        self.enable(self.quality, '' if editable else tr('已入队任务保留提交时的画质。请选择新解析的视频。'))
        self.mode.setEnabled(not appending)
        self.output.setReadOnly(appending)
        self.browse_output.setEnabled(not appending)
        prefs = download_file_preferences(self.workflow.config)
        if prefs['save_cover']:
            video_label = tr('视频 + 信息 + 封面') if prefs['save_metadata'] else tr('视频 + 封面')
        else:
            video_label = tr('视频 + 信息') if prefs['save_metadata'] else tr('仅视频')
        if self.mode.itemText(0) != video_label:
            self.mode.setItemText(0, video_label)
        self.mode.setToolTip(tr('当前仅可追加视频下载。') if appending else self.workflow.metadata_disabled_reason())
        selected_label = tr('下载所选') if self.workflow.download_mode else tr('保存所选')
        all_label = tr('下载全部') if self.workflow.download_mode else tr('保存全部')
        self.download.setText(tr('加入队列') if appending else selected_label)
        self.all_button.setText(tr('全部追加') if appending else all_label)
        self.enable(self.download, self.workflow.download_disabled_reason(selected, selection=True))
        self.check_button.setVisible(self.workflow.download_mode)
        self.check_button.setEnabled(bool(self.workflow.items) and self.workflow.can_submit)
        candidates = self.workflow.bulk_candidates()
        self.enable(self.all_button, tr('所有视频均已加入过队列，可在下载队列中重试。')
                    if not candidates and self.workflow.downloads else self.workflow.download_disabled_reason(candidates))
        self.update_plan()
        self.enable(self.parse, '' if idle else tr('请先完成或取消当前任务。'))
        self.enable(self.import_text, self.parse.toolTip())
        self.enable(self.remove_button, self.removable(selected))
        self.enable(self.dedupe_button, '' if idle and any(self.workflow.items[key].get('duplicate_of') for key in self._rows)
                    else tr('当前筛选结果没有可移除的重复项。'))

    def menu_commands(self):
        keys = self.keys()
        records = [self.workflow.items[key] for key in keys]
        info_reason = '' if self.workflow.can_retry_preview(keys, refresh=True) else tr('请选择已解析项目，或等待当前任务结束。')
        retry_reason = '' if self.workflow.can_retry_preview(keys) else tr('请选择解析失败或未完成的项目。')
        cover_reason = '' if self.workflow.can_retry_cover(keys) else tr('请选择可重新获取封面的项目。')
        pending = '' if any(row.get('info_pending') or row.get('cover_pending') for row in records) else tr('没有正在解析的项目。')
        return [
            (self.download.text(), self.start_selected, self.workflow.download_disabled_reason(keys, selection=True)),
            (tr('片段下载'), lambda: self.open_tools('clip'),
             '' if len(records) == 1 and records[0].get('preview') else tr('请在采集列表中选中一个已解析的视频。')),
            (tr('仅下载封面'), lambda: self.open_tools('covers'),
             '' if any(r.get('preview') for r in records) else tr('请先在采集列表选中已解析的视频。')),
            (tr('重试解析'), lambda: self.workflow.retry_preview(keys), retry_reason),
            (tr('刷新视频信息'), lambda: self.workflow.refresh_preview(keys), info_reason),
            (tr('重试封面'), lambda: self.workflow.retry_cover(keys), cover_reason),
            (tr('取消解析'), lambda: self.workflow.cancel_preview(keys), pending),
            (tr('移除所选'), lambda: self.workflow.remove(keys), self.removable(keys)),
        ]

