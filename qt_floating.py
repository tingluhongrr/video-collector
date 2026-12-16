"""Opt-in desktop drop target. It only accepts public links supported by the normal parser."""
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from collector import parse_inputs
from localization import tr
from qt_collection import fraction


def drop_links(mime):
    if not mime:
        return []
    if mime.hasUrls():
        text = '\n'.join(url.toString() for url in mime.urls() if url.scheme() in ('http', 'https'))
    else:
        text = mime.text() if mime.hasText() else ''
    if len(text) > 65536:
        return []
    return parse_inputs(text)[0]


class FloatingBall(QWidget):
    def __init__(self, shell):
        # A separate tool window keeps the target visible when the main window is minimized.
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.shell = shell
        self.flow = shell.workflow
        self.setWindowTitle('VideoCollector')
        self.setAccessibleName(tr('桌面悬浮球'))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.anchor = None
        self.dragging = self.hovering = self.placed = False
        self.flash = ''
        self.flash_timer = QTimer(self, interval=1650, singleShot=True)
        self.flash_timer.timeout.connect(self.reset_flash)
        self.flow.changed.connect(self.refresh)
        self.shell.appearance_changed.connect(self.resize_ball)
        self.resize_ball()
        self.set_enabled(shell.config.get('floating_ball', False))

    def resize_ball(self):
        side = self.shell.metrics.px(58)
        self.setFixedSize(side, side)
        if self.placed:
            self.move_inside(self.pos())
        self.update()

    def move_inside(self, point):
        screen = QGuiApplication.screenAt(point + self.rect().center()) or self.screen()
        area = screen.availableGeometry()
        self.move(min(max(area.left(), point.x()), area.right() - self.width() + 1),
                  min(max(area.top(), point.y()), area.bottom() - self.height() + 1))

    def set_enabled(self, enabled):
        if enabled and not self.placed:
            area = self.shell.screen().availableGeometry()
            self.move_inside(QPoint(area.right() - self.width() - 22, area.center().y() - self.height() // 2))
            self.placed = True
        self.setVisible(bool(enabled))
        self.refresh()

    def percent(self):
        row = self.flow.current_download or {}
        progress = row.get('progress') or {}
        if row.get('state') == 'paused' or (row.get('state') == 'download_active'
                                            and progress.get('stage') == 'downloading'):
            return fraction(progress.get('downloaded'), progress.get('total'))
        return None

    def refresh(self):
        if self.isVisible():
            percent = self.percent()
            text = tr('拖入视频链接，单击打开，右键显示菜单')
            if percent is not None:
                text += f' · {percent}%'
            self.setToolTip(text)
            self.update()

    def reset_flash(self):
        self.flash = ''
        self.update()

    def paintEvent(self, event):
        percent = self.percent()
        colors = self.shell.metrics.colors
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(self.width() / 58, self.height() / 58)
            ring = QRectF(4, 4, 50, 50)
            p.setBrush(QColor(colors.selection if self.hovering else colors.card))
            p.setPen(QPen(QColor(colors.border), 3))
            p.drawEllipse(ring)
            ink = QColor(colors.success if self.flash or self.hovering else colors.accent_button)
            if percent is not None or self.hovering or self.flash:
                p.setPen(QPen(ink, 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                value = 100 if self.flash or self.hovering else percent
                p.drawArc(ring, 90 * 16, -round(360 * 16 * value / 100))
            text = self.flash or ('+' if self.hovering else tr('暂停') if self.flow.paused_jobs else
                                  f'{percent}%' if percent is not None else '')
            if text:
                font = p.font()
                font.setPixelSize(13 if len(text) <= 4 else 10)
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor(colors.ink))
                p.drawText(ring, Qt.AlignmentFlag.AlignCenter, text)
            else:
                p.drawPixmap(15, 15, 28, 28, self.shell.windowIcon().pixmap(64, 64))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.anchor = event.globalPosition().toPoint() - self.pos()
            self.dragging = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.anchor is not None:
            point = event.globalPosition().toPoint() - self.anchor
            if self.dragging or (point - self.pos()).manhattanLength() >= QApplication.startDragDistance():
                self.dragging = True
                self.move_inside(point)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.anchor is not None:
            self.anchor = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if not self.dragging:
                self.shell.raise_window()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction(tr('显示主窗口'), self.shell.raise_window)
        if self.flow.can_pause:
            menu.addAction(tr('继续下载') if self.flow.paused_jobs else tr('暂停'), self.flow.request_pause)
        menu.addAction(tr('关闭悬浮球'), lambda: self.shell.settings_page.floating_ball.setChecked(False))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(event.globalPos())

    def can_drop(self):
        return self.flow.can_preview and not QApplication.activeModalWidget() and not self.shell._is_closing

    def dragEnterEvent(self, event):
        if self.can_drop() and drop_links(event.mimeData()):
            self.hovering = True
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.update()

    def dragLeaveEvent(self, event):
        self.hovering = False
        self.update()

    def dropEvent(self, event):
        self.hovering = False
        self.update()
        urls = drop_links(event.mimeData())
        if not urls or not self.can_drop():
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        keys = self.flow.start_preview('\n'.join(urls), automatic=True)
        if keys and not self.flow.queue_open:
            self.shell.collection.select_added(keys)
        self.flash = f'+{len(keys)}'
        self.flash_timer.start()
        self.update()
        self.shell.navigate('collect')
