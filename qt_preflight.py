"""Confirm a scoped, local history check before handing a batch to the normal queue."""
from collections import Counter
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHeaderView, QHBoxLayout, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from download_checks import check, snapshot
from download_plan import totals
from localization import tr
from qt_collection import ActionRows, button, label, size


STATES = {
    'new': '新增', 'available': '本地已有', 'missing': '原文件缺失', 'queued': '已在队列',
    'duplicate': '重复链接', 'unknown': '无法确认', 'parse_error': '解析失败', 'invalid': '链接无效',
    'pending': '等待解析', 'previous': '已处理',
}


class PreflightDialog(QDialog):
    scanned = Signal(object)

    def __init__(self, shell, history=None):
        super().__init__(shell)
        self.shell = shell
        self.flow = shell.workflow
        self.history = history
        self.result = {}
        self.busy = self.closed = False
        self.scanned.connect(self._show_result)
        self.finished.connect(self._closed)
        self.setWindowTitle(tr('下载前检查') if history is None else tr('批量补下载'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        px = shell.metrics.px
        self.resize(min(px(730), max(px(450), shell.width() - px(60))), min(px(510), shell.height() - px(40)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*([px(18)] * 4))
        layout.setSpacing(px(10))
        header = QHBoxLayout()
        self.summary = label('', 'section')
        self.refresh = button(tr('重新检查'), lambda: self.scan())
        header.addWidget(self.summary, 1)
        header.addWidget(self.refresh)
        layout.addLayout(header)
        self.table = QTableWidget(0, 3, self)
        self.table.setAccessibleName(tr('下载前检查'))
        self.table.setHorizontalHeaderLabels([tr('检查结果'), tr('标题'), tr('链接')])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(px(33))
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for i in (1, 2):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        self.note = label()
        layout.addWidget(self.note)
        self.output = label(tr('保存位置') + '  ' + str(self.flow.output))
        layout.addWidget(self.output)
        self.new = button(tr('仅下载新增'), lambda: self.scan('new'), 'primary')
        self.missing = button(tr('补下缺失项'), lambda: self.scan('missing'), 'primary' if history is not None else '')
        self.retry = button(tr('重试解析'), self.retry_parse)
        self.cancel = button(tr('关闭'), self.reject)
        controls = [self.new, self.missing, self.retry, self.cancel]
        for control in [*controls, self.refresh]:
            control.setAutoDefault(False)
        self.actions = ActionRows(controls)
        self.actions.set_spacing(px(7))
        layout.addWidget(self.actions)
        self.new.setVisible(history is None)
        self.retry.hide()
        self.cancel.setDefault(True)

    def _closed(self, _result):
        self.closed = True
        if not self.busy:
            self.deleteLater()

    def _inputs(self):
        history = self.shell.history
        return (snapshot(self.flow, self.history), tuple(history.roots()),
                tuple(history.data_roots()) if history.data_roots else (), snapshot(self.flow))

    def scan(self, mode=None):
        if self.busy or self.closed:
            return
        self.busy = True
        self.summary.setText(tr('正在核对历史记录和本地文件…'))
        self.note.clear()
        for control in (self.refresh, self.new, self.missing, self.retry):
            control.setEnabled(False)
        previous = self.result
        inputs = self._inputs()

        def work():
            try:
                result = check(*inputs)
            except Exception:
                result = None
            self.scanned.emit((inputs, result, previous, mode))

        self.flow._launch_worker(work)

    def _show_result(self, payload):
        self.busy = False
        if self.closed:
            self.deleteLater()
            return
        if self.shell._is_closing:
            return
        inputs, result, previous, mode = payload
        self.refresh.setEnabled(True)
        if result is None:
            self.summary.setText(tr('无法读取历史记录。请检查下载目录和访问权限后刷新。'))
            self.table.setRowCount(0)
            self.result = {}
            return
        changed = inputs != self._inputs()
        if mode:
            changed |= self.items != inputs[0] or previous != result
        self.items, self.result = inputs[0], result
        counts = Counter(result.values())
        self.summary.setText('  ·  '.join(f'{tr(title)} {counts[key]}' for key, title in STATES.items() if counts[key])
                             or tr('没有符合筛选条件的任务。'))
        self.table.setRowCount(len(self.items))
        colors = self.shell.metrics.colors
        for i, item in enumerate(self.items):
            status = result[item.key]
            for column, value in enumerate((tr(STATES[status]), item.title, item.url)):
                cell = QTableWidgetItem(value)
                cell.setToolTip('<span>' + escape(value or '') + '</span>')
                if column == 0:
                    tone = {'new': colors.accent, 'available': colors.success,
                            'missing': colors.warning, 'parse_error': colors.error}.get(status, colors.muted)
                    cell.setForeground(QColor(tone))
                self.table.setItem(i, column, cell)
        message = tr('仅补下原位置确认缺失的视频。已有文件、仅有归档或目录不可访问的记录会跳过。')
        if self.history is None:
            jobs = [dict(self.flow.items[key], download_result=None) for key, state in result.items()
                    if state in ('new', 'missing') and key in self.flow.items]
            estimate = totals(jobs, self.flow.config)
            if estimate['size']:
                message += '\n' + tr('新增与缺失项预计下载约 {0}').format(size(estimate['size']))
            if estimate['unknown']:
                message += '  ' + tr('{0} 项大小未知').format(estimate['unknown'])
            free = self.shell.disk_space.available(self.flow.output)
            if free is not None and estimate['size'] > free:
                message += '\n' + tr('预计下载量超过磁盘可用空间。')
        if changed:
            message = tr('任务或文件状态已变化，请重新检查后再提交。')
        self.note.setText(message)
        self.retry.setVisible(bool(counts['parse_error']))
        self.retry.setEnabled(not changed and self.flow.can_retry_preview(self.keys('parse_error')))
        for state, control in (('new', self.new), ('missing', self.missing)):
            keys = self.keys(state)
            reason = self.shell.history_busy_reason() if self.history is not None else (
                self.flow.download_disabled_reason(keys, force=state == 'missing') if keys else '')
            control.setText((tr('仅下载新增') if state == 'new' else tr('补下缺失项')) + f' ({len(keys)})')
            control.setEnabled(bool(keys) and not changed and not reason)
            control.setToolTip(reason)
            if mode == state and control.isEnabled():
                if self.history is not None:
                    started = self.flow.redownload_rows([self.history[int(key)] for key in keys])
                else:
                    started = self.flow.start_download(keys, force=state == 'missing')
                if started:
                    self.accept()
                    self.shell.navigate('queue')
                return
        self.actions.arrange()

    def keys(self, state):
        return [key for key, status in self.result.items() if status == state]

    def retry_parse(self):
        self.flow.retry_preview(self.keys('parse_error'))
        self.accept()


def show_check(shell, history=None):
    dialog = PreflightDialog(shell, history)
    dialog.open()
    dialog.scan()
    return dialog
