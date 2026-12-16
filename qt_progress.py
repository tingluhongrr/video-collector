"""The compact transfer panel that stays in the collection workspace."""
from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, Signal, QSignalBlocker, QVariantAnimation
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QProgressBar, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from qt_collection import STAGES, button, duration, fraction, label, size
from qt_shell import StatusLabel
from qt_monitor import SpeedChart
from localization import tr


class TransferMeter(QProgressBar):
    """Animate the fill while exposing the measured value to Qt accessibility."""

    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self._drawn, self._target = 0.0, 0
        self._tone = ''
        self.setRange(0, 100)
        self.setValue(0)
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(180)
        self._motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self._draw_fill)
        self.shell.appearance_changed.connect(self.update_appearance)

    def update_appearance(self):
        if not self.shell.metrics.animations_enabled:
            self._settle()
        self.updateGeometry()
        self.update()

    def _draw_fill(self, value):
        self._drawn = float(value)
        self.update()

    def _settle(self):
        self._motion.stop()
        self._draw_fill(self._target)

    def set_progress(self, value, *, busy=False, tone=''):
        if tone != self._tone:
            self._tone = tone
            self.update()
        if busy:
            if self.maximum() != 0:
                self._target = 0
                self._settle()
                self.setRange(0, 0)
            return
        if self.maximum() == 0:
            self.setRange(0, 100)
        value = max(0, min(100, value or 0))
        if self.value() != value:
            self.setValue(value)
        if self._target == value:
            return
        previous = self._target
        self._target = value
        if value < previous or not self.shell.metrics.animations_enabled or not self.isVisible():
            self._settle()
            return
        self._motion.stop()
        self._motion.setStartValue(self._drawn)
        self._motion.setEndValue(float(value))
        self._motion.start()

    def hideEvent(self, event):
        self._settle()
        super().hideEvent(event)

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(hint.width(), max(self.fontMetrics().height() + 4, self.shell.metrics.px(16)))

    def paintEvent(self, event):
        m = self.shell.metrics
        c, px = m.colors, m.px
        known = self.maximum() != 0
        text = self.text() if self.isTextVisible() and known else ''
        reserve = self.fontMetrics().horizontalAdvance('100%') + px(10) if text else 0
        width = self.width() - reserve - 2
        height = min(self.height(), px(8))
        if width < 1 or height < 1:
            return
        track = QRectF(1, (self.height() - height) / 2, width, height)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(c.border) if m.high_contrast else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(c.progress_track))
        painter.drawRoundedRect(track, height / 2, height / 2)
        fill = width * self._drawn / 100
        if not known:
            fill = width * .22
        if fill > 0:
            progress = QRectF(track.x(), track.y(), fill, track.height())
            color = (getattr(c, self._tone) if self._tone in ('success', 'warning', 'error')
                     else c.accent_button if known else c.accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(progress, height / 2, height / 2)
        if text:
            painter.setPen(QColor(c.muted))
            painter.drawText(QRectF(track.right() + 2, 0, reserve - 2, self.height()),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)


class TaskIndicator(QWidget):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.tone = ''
        self._color = self.task_color()
        self._transition = QVariantAnimation(self)
        self._transition.setDuration(130)
        self._transition.valueChanged.connect(self._set_color)
        self.shell.appearance_changed.connect(self.update_appearance)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        size = self.shell.metrics.px(9)
        return QSize(size, size)

    def task_color(self):
        colors = self.shell.metrics.colors
        return QColor(getattr(colors, self.tone) if self.tone else colors.border)

    def _set_color(self, color):
        self._color = QColor(color)
        self.update()

    def set_tone(self, tone):
        if tone == self.tone:
            return
        self.tone = tone
        self._transition.stop()
        goal = self.task_color()
        if self.isVisible() and self.shell.metrics.animations_enabled:
            self._transition.setStartValue(self._color)
            self._transition.setEndValue(goal)
            self._transition.start()
        else:
            self._set_color(goal)

    def update_appearance(self):
        self._transition.stop()
        self._set_color(self.task_color())
        self.updateGeometry()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))


class SegmentTrack(QWidget):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self.parts = ()
        self.setObjectName('downloadSegments')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.hide()

    def sizeHint(self):
        return QSize(0, self.shell.metrics.px(8))

    def show_parts(self, parts):
        values = tuple(fraction(part.get('downloaded'), part.get('total')) for part in parts)
        if self.parts != values:
            self.parts = values
            self.setVisible(bool(values))
            detail = ' · '.join(tr('{0}段 {1}%').format(index + 1, value) if value is not None else tr('{0}段 —').format(index + 1)
                                for index, value in enumerate(values))
            self.setToolTip(detail)
            self.setAccessibleName(detail)
            self.update()

    def paintEvent(self, event):
        if not self.parts:
            return
        m = self.shell.metrics
        gap = m.px(3)
        width = (self.width() - gap * (len(self.parts) - 1)) / len(self.parts)
        if width <= 0:
            return
        height = min(self.height(), m.px(8))
        top = (self.height() - height) / 2
        radius = min(height / 2, width / 2)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for index, value in enumerate(self.parts):
            left = index * (width + gap)
            painter.setBrush(QColor(m.colors.progress_track))
            painter.drawRoundedRect(QRectF(left, top, width, height), radius, radius)
            if value:
                painter.setBrush(QColor(m.colors.accent_button))
                painter.drawRoundedRect(QRectF(left, top, width * value / 100, height), radius, radius)


class ProgressStrip(QFrame):
    collapsed_changed = Signal(bool)
    notifications_changed = Signal(bool)

    def __init__(self, shell, workflow, show_queue):
        super().__init__()
        self.shell, self.workflow = shell, workflow
        self._collapsed = False
        self._batch_succeeded = False
        self._summary = ''
        self._paused_summary = False
        self._outcome = ''
        self.setObjectName('downloadProgressStrip')
        self.setProperty('role', 'workspaceSection')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.outer = QVBoxLayout(self)
        self.header = QHBoxLayout()
        title = label(tr('下载进度'), 'section')
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.heading = StatusLabel(self)
        self.heading.setProperty('role', 'muted')
        self.heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.indicator = TaskIndicator(shell)
        self.speed_chart = SpeedChart(shell, compact=True)
        self.queue = button(tr('下载队列'), show_queue, 'subtle')
        self.toggle = button(tr('收起'), self._toggle, 'subtle')
        self.toggle.setObjectName('collapseDownloadProgress')
        for widget in (title, self.indicator, self.heading, self.speed_chart, self.queue, self.toggle):
            self.header.addWidget(widget, 1 if widget is self.heading else 0)
        self.outer.addLayout(self.header)

        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setProperty('role', 'pageScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumHeight(0)
        self.scroll.setMinimumWidth(0)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.outer.addWidget(self.scroll, 1)
        pane = QWidget()
        self.scroll.setWidget(pane)
        self.body = QVBoxLayout(pane)

        self.progress = TransferMeter(shell)
        self.progress.setObjectName('workbenchDownloadProgress')
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName(tr('当前下载进度'))
        self.body.addWidget(self.progress)
        self.segments = SegmentTrack(shell)
        self.body.addWidget(self.segments)
        self.actions = QHBoxLayout()
        self.detail = StatusLabel(pane)
        self.detail.setProperty('role', 'muted')
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.actions.addWidget(self.detail, 1)
        self.pause = button(tr('暂停'), workflow.request_pause)
        self.stop = button(tr('停止任务'), workflow.request_stop, 'danger')
        self.notifications = QCheckBox(tr('完成提醒'))
        self.notifications.setToolTip(tr('显示下载批次完成提醒'))
        self.notifications.toggled.connect(self.notifications_changed)
        for widget in (self.pause, self.stop, self.notifications):
            self.actions.addWidget(widget)
        self.body.addLayout(self.actions)
        self.body.addStretch(1)

        workflow.changed.connect(self.refresh)
        workflow.status_changed.connect(self.refresh)
        workflow.batch_finished.connect(self._finish_batch)
        shell.appearance_changed.connect(self.update_appearance)
        self.update_appearance()
        self.refresh()

    def update_appearance(self):
        px = self.shell.metrics.px
        self.outer.setContentsMargins(px(11), px(4), px(11), px(1))
        self.outer.setSpacing(px(3))
        self.header.setSpacing(px(7))
        self.body.setContentsMargins(0, 0, px(1), 0)
        self.body.setSpacing(px(3))
        self.actions.setSpacing(px(7))
        self.progress.setFixedHeight(px(14))
        self.segments.setFixedHeight(px(14))
        self.segments.updateGeometry()
        self.segments.update()
        self.updateGeometry()

    def collapsed_height(self):
        return self.header.sizeHint().height() + self.outer.contentsMargins().top() + self.outer.contentsMargins().bottom()

    def set_collapsed(self, collapsed):
        self._collapsed = collapsed
        self.scroll.setVisible(not collapsed)
        self.toggle.setText(tr('展开') if collapsed else tr('收起'))
        self.toggle.setToolTip(tr('展开下载进度区') if collapsed else tr('收起下载进度区'))
        self.updateGeometry()

    def _toggle(self):
        self.set_collapsed(not self._collapsed)
        self.collapsed_changed.emit(self._collapsed)

    def sync_notifications(self):
        with QSignalBlocker(self.notifications):
            self.notifications.setChecked(self.shell.config.get('completion_notifications', True))

    def _finish_batch(self, batch):
        results = batch['counts']
        self._summary = self.workflow.batch_summary(results)
        self._last_counts = dict(results)
        self._paused_summary = bool(batch.get('paused'))
        self._outcome = ('error' if results.get('failed') or results.get('missing_file') else
                         'warning' if batch.get('stopped') or results.get('cancelled')
                         or results.get('quality_pending') or results.get('quality_skipped') else 'success')
        finished = sum(results.get(status, 0) for status in ('downloaded', 'skipped_archive', 'duplicate'))
        self._batch_succeeded = (batch.get('mode') == 'video' and not batch.get('stopped')
                                 and finished > 0 and finished == batch.get('total'))
        self.refresh()

    @staticmethod
    def _state_enabled(widget, enabled, reason):
        widget.setEnabled(enabled)
        widget.setToolTip('' if enabled else reason)

    def refresh(self, *_):
        current = self.workflow.current_download or {}
        transfer = current.get('progress') or {}
        state = tr(current.get('status'))
        working = self.workflow.running and self.workflow.task_kind == 'download'
        if working and self.workflow.stop.is_set():
            state = tr('正在暂停') if self.workflow.pause.is_set() else tr('正在停止')
        metadata = self.workflow.running and self.workflow.task_kind == 'metadata'
        parsing = self.workflow.preview_busy
        title = (current.get('preview') or {}).get('title') or ''
        stage = transfer.get('stage')
        percent = fraction(transfer.get('downloaded'), transfer.get('total'))
        downloading = stage == 'downloading' and working and not self.workflow.stop.is_set()
        self.speed_chart.refresh(self.workflow.speed_samples, downloading)
        counts = self.workflow.download_counts()
        if working or metadata:
            self._batch_succeeded = False
            self._summary = ''
            self._paused_summary = False
        elif self._paused_summary and self.workflow.progress.get('stage') == 'cancelled':
            self._summary = tr('已取消剩余任务')
            self._paused_summary = False
        elif self._summary and getattr(self, '_last_counts', {}).get('quality_pending'):
            settled = self._last_counts['quality_pending'] - counts['quality_pending']
            if settled > 0:
                self._last_counts['quality_pending'] -= settled
                self._last_counts['quality_skipped'] = self._last_counts.get('quality_skipped', 0) + settled
                self._summary = self.workflow.batch_summary(self._last_counts)

        if downloading and percent is not None:
            self.progress.set_progress(percent)
        elif working or metadata:
            self.progress.set_progress(None, busy=True)
        elif self.workflow.paused_jobs:
            self.progress.set_progress(percent, tone='warning')
        elif self._batch_succeeded and counts['completed']:
            self.progress.set_progress(100, tone='success')
        else:
            self.progress.set_progress(0)

        tone = ('warning' if self.workflow.paused_jobs or working and self.workflow.stop.is_set() else
                'accent' if working or metadata or parsing else
                self._outcome if self._summary else '')
        self.indicator.set_tone(tone)
        if title:
            heading = ' · '.join(value for value in (state, title) if value)
        elif metadata:
            heading = tr('正在保存视频信息')
        elif working or counts['waiting']:
            heading = tr('等待下载')
        elif parsing:
            heading = tr('正在解析视频')
        elif self._summary:
            heading = self._summary
        else:
            heading = tr('暂无下载任务')
        self.heading.set_message(heading)

        details = []
        if downloading:
            details.append(f'{percent}%' if percent is not None else size(transfer.get('downloaded')))
            if transfer.get('speed') is not None:
                details.append(size(transfer['speed']) + '/s')
            if transfer.get('eta') is not None:
                details.append(tr('剩余 ') + duration(transfer['eta']))
        elif working and stage in STAGES:
            details.append(tr(STAGES[stage]))
        if working and counts['waiting']:
            details.append(tr('等待 {0} 项').format(counts['waiting']))
        elif self.workflow.paused_jobs:
            details.append(tr('继续下载时将使用原来的画质和保存位置。'))
        message = ' · '.join(details)
        self.detail.set_message(message)
        self.segments.show_parts((transfer.get('collector_segments') or ()) if downloading else ())
        self.progress.setVisible(not self.segments.parts)
        self.pause.setText(tr('继续下载') if self.workflow.paused_jobs and not self.workflow.running else tr('暂停'))
        self.stop.setText(tr('取消解析') if parsing and not working and not metadata and not self.workflow.paused_jobs else tr('停止任务'))
        self._state_enabled(self.pause, self.workflow.can_pause, tr('当前没有可暂停或继续的下载。'))
        self._state_enabled(self.stop, self.workflow.can_stop, tr('当前没有可停止的任务。'))
        self.sync_notifications()

