"""On-demand tools for the current selection, plus local exports and reusable settings."""
from html import escape
from pathlib import Path
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QStackedWidget, QTabBar, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from localization import tr
from media_tools import (ExportCancelled, LOCAL_EXTENSIONS, convert_video, download_clip, interval,
                         save_artwork, timestamp)
from qt_collection import button, fraction, label, open_path
from qt_presets import PresetsPage
from qt_progress import TransferMeter
from security_logging import redact_sensitive


class MediaTools(QDialog):
    update_ready = Signal(int, str, object)
    batch_done = Signal(int, int, bool)

    def __init__(self, shell, items, mode, local_files=()):
        super().__init__(shell)
        self.shell, self.flow = shell, shell.workflow
        self.items = items
        self.sources = list(dict.fromkeys(map(Path, local_files)))
        self.busy = False
        self.stop = threading.Event()
        self.update_ready.connect(self.update_row)
        self.batch_done.connect(self.finish)
        self.setAcceptDrops(True)
        self.setWindowTitle(tr('视频工具'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        px = shell.metrics.px
        screen = shell.screen().availableGeometry()
        self.resize(min(px(700), screen.width() - 48), min(px(535), screen.height() - 80))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*([px(16)] * 4))
        layout.setSpacing(px(10))
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        for key, title in (('clip', tr('片段下载')), ('covers', tr('仅下载封面')),
                           ('local', tr('本地转码')), ('presets', tr('下载方案'))):
            self.tabs.setTabData(self.tabs.addTab(title), key)
        layout.addWidget(self.tabs)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.export = QWidget()
        body = QVBoxLayout(self.export)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(px(10))
        self.hint = label()
        body.addWidget(self.hint)
        self.range_box = QWidget()
        row = QHBoxLayout(self.range_box)
        row.setContentsMargins(0, 0, 0, 0)
        self.start_time = QLineEdit('00:00:00')
        self.end_time = QLineEdit()
        length = items[0]['preview'].get('duration') if len(items) == 1 else None
        if isinstance(length, (int, float)) and 1 <= length < 10**8:
            self.end_time.setText(timestamp(min(30, int(length))).replace('-', ':'))
        for text, widget in ((tr('开始时间'), self.start_time), (tr('结束时间'), self.end_time)):
            title = QLabel(text)
            title.setBuddy(widget)
            row.addWidget(title)
            widget.setPlaceholderText('00:00:00')
            widget.setMaxLength(15)
            row.addWidget(widget, 1)
        body.addWidget(self.range_box)
        self.local_box = QWidget()
        local = QHBoxLayout(self.local_box)
        local.setContentsMargins(0, 0, 0, 0)
        local.addWidget(button(tr('添加本地视频'), self.choose_files))
        local.addWidget(button(tr('清空列表'), self.clear_files, 'subtle'))
        local.addStretch()
        body.addWidget(self.local_box)
        self.table = QTableWidget(0, 2)
        self.table.setAccessibleName(tr('导出列表'))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(px(33))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setHorizontalHeaderLabels([tr('视频名称'), tr('结果')])
        self.table.setMinimumHeight(px(90))
        body.addWidget(self.table, 1)
        self.folder_box = QWidget()
        target = QHBoxLayout(self.folder_box)
        target.setContentsMargins(0, 0, 0, 0)
        target.addWidget(QLabel(tr('保存位置')))
        self.folder = QLineEdit(str(self.flow.output))
        self.folder.setReadOnly(True)
        self.folder.setAccessibleName(tr('保存位置'))
        target.addWidget(self.folder, 1)
        target.addWidget(button(tr('浏览…'), self.choose_folder))
        body.addWidget(self.folder_box)
        self.meter = TransferMeter(shell)
        self.meter.hide()
        body.addWidget(self.meter)
        self.note = label()
        body.addWidget(self.note)
        self.actions = QHBoxLayout()
        self.open_button = button(tr('打开目录'), self.open_folder)
        self.run_button = button('', self.run, 'primary')
        self.cancel = button(tr('停止'), self.stop_work)
        self.cancel.hide()
        self.actions.addWidget(self.open_button)
        self.actions.addStretch(1)
        self.actions.addWidget(self.cancel)
        self.actions.addWidget(self.run_button)
        body.addLayout(self.actions)
        self.presets = PresetsPage(shell)
        for widget in (self.export, self.presets):
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(widget)
            self.stack.addWidget(scroll)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)
        self.tabs.setCurrentIndex(next(i for i in range(self.tabs.count()) if self.tabs.tabData(i) == mode))
        self.tabs.currentChanged.connect(self.sync)
        self.sync()

    @property
    def mode(self):
        return self.tabs.tabData(self.tabs.currentIndex())

    def sync(self, *_):
        if self.busy:
            return
        mode = self.mode
        self.stack.setCurrentIndex(int(mode == 'presets'))
        if mode == 'presets':
            return
        self.range_box.setVisible(mode == 'clip')
        self.local_box.setVisible(mode == 'local')
        titles = [source.name for source in self.sources] if mode == 'local' else [
            item['preview'].get('title') or item['url'] for item in self.items]
        self.table.setRowCount(len(titles))
        for index, title in enumerate(titles):
            self.cell(index, 0, title)
            self.cell(index, 1, tr('等待'))
        if mode == 'clip':
            hint = tr('选中一个视频，按秒或时分秒指定区间。直接请求片段并转为兼容 MP4，部分站点可能不支持。')
            if len(self.items) == 1:
                seconds = self.items[0]['preview'].get('duration')
                if isinstance(seconds, (int, float)) and 0 < seconds < 10**8:
                    hint += '  ' + tr('时长') + ' ' + timestamp(int(seconds)).replace('-', ':')
            self.run_button.setText(tr('下载片段'))
        elif mode == 'covers':
            hint = tr('只保存选中视频的原尺寸 JPG 封面。优先使用缓存，重名时自动编号。')
            self.run_button.setText(tr('保存封面'))
        else:
            hint = tr('拖入或添加本地视频，批量生成 H.264 / AAC 剪辑副本。兼容的轨道直接保留，完成校验后另存 MP4，原视频不变。')
            self.run_button.setText(tr('开始转码'))
        self.hint.setText(hint)
        reason = ''
        if not titles or (mode == 'clip' and len(titles) != 1):
            reason = (tr('请先添加本地视频。') if mode == 'local' else
                      tr('请在采集列表中选中一个已解析的视频。') if mode == 'clip' else tr('请先在采集列表选中已解析的视频。'))
        self.run_button.setEnabled(not reason)
        self.note.setText(reason or tr('共 {0} 项').format(len(titles)))
        self.folder.setToolTip(self.folder.text())

    def cell(self, index, col, text):
        item = QTableWidgetItem(str(text))
        item.setToolTip('<span>' + escape(str(text)) + '</span>')
        self.table.setItem(index, col, item)

    def dropped_files(self, event):
        if self.busy or self.mode != 'local' or not event.mimeData().hasUrls():
            return []
        files = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        return [path for path in files if path.suffix.lower() in LOCAL_EXTENSIONS]

    def dragEnterEvent(self, event):
        if self.dropped_files(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event):
        files = self.dropped_files(event)
        if files:
            self.sources = list(dict.fromkeys([*self.sources, *files]))
            self.sync()
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def choose_files(self):
        formats = ' '.join('*' + suffix for suffix in LOCAL_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(self, tr('添加本地视频'), '', f'Video ({formats})')
        if files:
            self.sources = list(dict.fromkeys([*self.sources, *map(Path, files)]))
            self.sync()

    def clear_files(self):
        self.sources.clear()
        self.sync()

    def choose_folder(self):
        selected = QFileDialog.getExistingDirectory(self, tr('保存位置'), self.folder.text())
        if selected:
            self.folder.setText(selected)
            self.folder.setToolTip(selected)

    def open_folder(self):
        path = Path(self.folder.text())
        if path.is_dir():
            open_path(self.shell, path)
        else:
            self.note.setText(tr('无法打开该目录。'))

    def run(self):
        if self.busy or not self.run_button.isEnabled():
            return
        if self.flow.running or self.flow.directory_busy() or self.flow._closing:
            self.note.setText(tr('请等待当前任务结束。'))
            return
        mode = self.mode
        folder = Path(self.folder.text())
        try:
            settings = self.flow.settings()
            bounds = interval(self.start_time.text(), self.end_time.text(),
                              self.items[0]['preview'].get('duration')) if mode == 'clip' else None
        except ValueError as exc:
            self.note.setText(tr(str(exc)))
            return
        jobs = list(self.sources if mode == 'local' else self.items)
        self.stop.clear()
        self.busy = True
        for control in (self.tabs, self.range_box, self.local_box, self.folder_box, self.run_button):
            control.setEnabled(False)
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.meter.set_progress(None, busy=True)
        self.meter.show()
        self.note.setText(tr('正在处理…'))
        for index in range(len(jobs)):
            self.cell(index, 1, tr('等待'))

        def work():
            passed = failed = 0
            for index, job in enumerate(jobs):
                if self.stop.is_set():
                    break

                def progress(event):
                    stage = event.get('stage')
                    text = {'downloading': tr('下载中'), 'verifying': tr('校验中'),
                            'extracting': tr('正在解析')}.get(stage, tr('正在处理…'))
                    value = fraction(event.get('downloaded'), event.get('total')) if stage == 'downloading' else None
                    self.update_ready.emit(index, text, value)

                try:
                    progress({})
                    if mode == 'covers':
                        output = save_artwork(job, settings, folder, self.stop)
                    elif mode == 'local':
                        output = convert_video(job, settings, folder, self.stop, progress)
                    else:
                        output = download_clip(job, settings, folder, bounds, self.stop, progress)
                    passed += 1
                    self.update_ready.emit(index, output.name, 100)
                except ExportCancelled:
                    self.update_ready.emit(index, tr('已取消'), None)
                    break
                except Exception as exc:
                    failed += 1
                    self.update_ready.emit(index, tr('失败') + ' · ' + redact_sensitive(tr(str(exc)))[:600], None)
            self.batch_done.emit(passed, failed, self.stop.is_set())

        self.flow._launch_worker(work)

    def update_row(self, index, message, percent):
        self.cell(index, 1, message)
        self.table.scrollToItem(self.table.item(index, 1))
        self.note.setText(f'{index + 1} / {self.table.rowCount()}  ·  {message[:100]}')
        self.meter.set_progress(percent, busy=percent is None)

    def finish(self, passed, failed, cancelled):
        self.busy = False
        self.cancel.hide()
        self.meter.hide()
        for control in (self.tabs, self.range_box, self.local_box, self.folder_box, self.run_button):
            control.setEnabled(True)
        if cancelled:
            for index in range(passed + failed, self.table.rowCount()):
                self.cell(index, 1, tr('已取消'))
        summary = tr('已保存 {0} 项，失败 {1} 项。').format(passed, failed)
        self.note.setText((tr('已停止。') if cancelled else '') + summary)
        self.shell.set_status(self.note.text())
        if self.shell._is_closing:
            self.reject()

    def stop_work(self):
        self.stop.set()
        self.cancel.setEnabled(False)
        self.note.setText(tr('正在停止…'))

    def reject(self):
        if self.busy:
            self.stop_work()
            return
        super().reject()


def open_tools(shell, mode, items=(), local_files=()):
    dialog = MediaTools(shell, items, mode, local_files)
    shell.media_dialog = dialog

    def release(_):
        if shell.media_dialog is dialog:
            shell.media_dialog = None
        dialog.deleteLater()

    dialog.finished.connect(release)
    dialog.open()
    return dialog
