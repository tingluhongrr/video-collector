"""Measured transfer rates and free space on the actual video volume."""
import math
from pathlib import Path
import queue
import shutil
import threading
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from qt_collection import size
from localization import tr


class SpeedChart(QWidget):
    def __init__(self, shell, *, compact=False):
        super().__init__()
        self.shell = shell
        self.compact = compact
        self.samples = ()
        self.setSizePolicy(QSizePolicy.Policy.Fixed if compact else QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr('下载速度曲线'))
        self.hide()
        shell.appearance_changed.connect(self.rescale)

    def rescale(self):
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        px = self.shell.metrics.px
        return QSize(px(98), px(22)) if self.compact else QSize(0, px(86))

    def refresh(self, samples, active):
        points = tuple(samples)
        visible = bool(points) and (active or not self.compact)
        self.setVisible(visible)
        if not visible:
            self.samples = ()
            return
        self.samples = points
        span = math.ceil(points[-1][0] - points[0][0])
        caption = tr('下载速度') if active else tr('上次下载速度')
        period = tr('  ·  近 {0} 秒').format(span) if span else ''
        self.caption = f'{caption}{period}'
        self.peak = max(rate for _, rate in points)
        self.peak_label = tr('峰值 {0}/s').format(size(self.peak))
        self.setToolTip(self.caption + '  ·  ' + self.peak_label)
        self.setAccessibleDescription(self.toolTip())
        self.update()

    def paintEvent(self, event):
        if not self.samples:
            return
        px, colors = self.shell.metrics.px, self.shell.metrics.colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(px(3), px(3), -px(3), -px(3))
        if not self.compact:
            painter.setPen(QColor(colors.muted))
            heading = QRectF(rect.left(), 0, rect.width(), painter.fontMetrics().height())
            align = Qt.AlignmentFlag
            painter.drawText(heading, align.AlignLeft | align.AlignVCenter, self.caption)
            painter.drawText(heading, align.AlignRight | align.AlignVCenter, self.peak_label)
            rect.setTop(heading.bottom() + px(7))
            painter.setPen(QPen(QColor(colors.separator), 1))
            for step in range(3):
                y = rect.bottom() - step * rect.height() / 2
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        if rect.isEmpty():
            return
        end = self.samples[-1][0]
        seconds = max(3, end - self.samples[0][0])
        ink = QColor(colors.accent_button)
        fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
        top, bottom = QColor(ink), QColor(ink)
        top.setAlpha(78)
        bottom.setAlpha(6)
        fill.setColorAt(0, top)
        fill.setColorAt(1, bottom)
        pen = QPen(ink, px(2), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

        def draw_segment(segment):
            path = QPainterPath(segment[0])
            for point in segment[1:]:
                path.lineTo(point)
            area = QPainterPath(path)
            area.lineTo(segment[-1].x(), rect.bottom())
            area.lineTo(segment[0].x(), rect.bottom())
            area.closeSubpath()
            painter.fillPath(area, fill)
            painter.setPen(pen)
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            painter.drawEllipse(segment[-1], px(2.5), px(2.5))

        points = []
        previous = None
        for when, rate in self.samples:
            if previous is not None and when - previous > 3:
                draw_segment(points)
                points = []
            x = rect.right() - rect.width() * (end - when) / seconds
            y = rect.bottom() - rect.height() * rate / max(1, self.peak)
            points.append(QPointF(x, y))
            previous = when
        draw_segment(points)


def free_bytes(directory):
    path = Path(directory)
    for candidate in (path, *path.parents):
        try:
            return shutil.disk_usage(candidate).free
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
    return None


class DiskSpace(QLabel):
    """Probe volumes off the UI thread. Ignore old results after a path change."""
    changed = Signal()

    def available(self, directory):
        return self.free if str(directory) == self._path else None

    def __init__(self, shell, workflow):
        super().__init__(shell.status_bar)
        self.shell, self.workflow = shell, workflow
        self._answers = queue.SimpleQueue()
        self._pending = False
        self._path = None
        self._next = 0
        self.free = None
        self.setProperty('role', 'muted')
        self.setTextFormat(Qt.TextFormat.PlainText)
        shell.status_layout.addWidget(self)
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        shell.appearance_changed.connect(self.render_space)
        workflow.batch_finished.connect(self.invalidate)
        self.poll()

    def invalidate(self, *_):
        self._next = 0
        self.poll()

    def poll(self):
        row = self.workflow.current_download or {}
        directory = str(row.get('target_root') or self.workflow.output)
        if directory != self._path:
            self._path, self._next, self.free = directory, 0, None
            self.setText(tr('正在查询磁盘空间…'))
            self.setStyleSheet('')
            self.setToolTip(directory)
            self.changed.emit()
        if self._pending and not self._answers.empty():
            previous, value = self._answers.get()
            self._pending = False
            if previous == directory:
                self.free = value
                self.render_space()
                self.changed.emit()
        now = time.monotonic()
        if self._pending or now < self._next:
            return
        self._next = now + (5 if row else 20)
        self._pending = True
        answers = self._answers

        def query():
            answers.put((directory, free_bytes(directory)))

        threading.Thread(target=query, name='video-space', daemon=True).start()

    def render_space(self):
        low = self.free is not None and self.free < 1024 ** 3
        drive = Path(self._path).drive
        prefix = drive if len(drive) == 2 else tr('视频目录')
        suffix = tr('  ·  空间偏低') if low else ''
        self.setText(tr('{0} 可用 {1}{2}').format(prefix, size(self.free), suffix))
        self.setStyleSheet(f'color: {self.shell.metrics.colors.warning};' if low else '')
        self.setToolTip(tr('视频保存位置  {0}\n').format(self._path) +
                        (tr('无法读取此位置的剩余空间。') if self.free is None else
                         tr('可用空间不足 1 GB，建议检查保存位置。') if low else tr('显示该位置所在磁盘的可用空间。')))
