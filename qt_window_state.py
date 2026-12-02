"""Persist Qt logical window coordinates and recover them against monitor work areas."""

import sys

from PySide6.QtCore import QEvent, QMargins, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication

from site_config import DEFAULT_WINDOW


DEFAULT_WINDOW_SIZE = (DEFAULT_WINDOW['width'], DEFAULT_WINDOW['height'])
MINIMUM_WINDOW_SIZE = (960, 640)
WINDOW_PRESETS = {
    'small': MINIMUM_WINDOW_SIZE,
    'standard': DEFAULT_WINDOW_SIZE,
    'large': (1440, 900),
    'extra_large': (1600, 1000),
    'fit': None,
    'custom': None,
}


def _rectangle(value):
    width, height = DEFAULT_WINDOW_SIZE
    if isinstance(value, dict):
        width = value.get('width')
        height = value.get('height')
    width = width if type(width) is int and width > 0 else DEFAULT_WINDOW_SIZE[0]
    height = height if type(height) is int and height > 0 else DEFAULT_WINDOW_SIZE[1]
    return QSize(min(width, 65535), min(height, 65535))


def _position(value):
    if isinstance(value, dict):
        x, y = value.get('x'), value.get('y')
        if all(type(item) is int and abs(item) <= 1000000 for item in (x, y)):
            return QPoint(x, y)
    return None


def _area(rect):
    return rect.width() * rect.height() if not rect.isEmpty() else 0


class WindowState(QObject):
    def __init__(self, window, config, save_preferences):
        super().__init__(window)
        self.window = window
        self.config = config
        self.save_preferences = save_preferences
        self._handle = None
        self._normal_size = QSize(*DEFAULT_WINDOW_SIZE)
        self._normal_pos = None
        self._minimum = QSize(*MINIMUM_WINDOW_SIZE)
        self._adjusting = False
        self._initial_correction = False
        self._screens = set()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.persist)
        self._reconcile_timer = QTimer(self)
        self._reconcile_timer.setSingleShot(True)
        self._reconcile_timer.setInterval(200)
        self._reconcile_timer.timeout.connect(self._reconcile)

    def _frame_margins(self):
        if self._handle is not None:
            margins = self._handle.frameMargins()
            if not margins.isNull():
                return margins
        return QMargins(8, 32, 8, 8) if sys.platform == 'win32' else QMargins(0, 0, 0, 0)

    def _select_screen(self, pos, size):
        app = QApplication.instance()
        screens = app.screens()
        if pos is not None:
            target = QRect(pos, size)
            screen = max(screens, key=lambda item: _area(item.availableGeometry().intersected(target)), default=None)
            if screen is not None and screen.availableGeometry().intersects(target):
                return screen
        return app.primaryScreen()

    def _fit(self, target_area, requested_size, frame_pos):
        margins = self._frame_margins()
        horizontal_frame = margins.left() + margins.right()
        vertical_frame = margins.top() + margins.bottom()
        maximum = QSize(max(1, target_area.width() - horizontal_frame),
                        max(1, target_area.height() - vertical_frame))
        minimum = self._minimum.boundedTo(maximum)
        self.window.setMinimumSize(minimum)
        size = requested_size.expandedTo(minimum).boundedTo(maximum)
        frame_size = QSize(size.width() + horizontal_frame, size.height() + vertical_frame)
        if frame_pos is None:
            frame_pos = QPoint(target_area.x() + (target_area.width() - frame_size.width()) // 2,
                               target_area.y() + (target_area.height() - frame_size.height()) // 2)
        frame_pos = QPoint(
            max(target_area.left(), min(frame_pos.x(), target_area.right() - frame_size.width() + 1)),
            max(target_area.top(), min(frame_pos.y(), target_area.bottom() - frame_size.height() + 1)),
        )
        return size, frame_pos

    def _place(self, screen, requested_size, frame_pos=None):
        self._adjusting = True
        try:
            size, pos = self._fit(screen.availableGeometry(), requested_size, frame_pos)
            self.window.resize(size)
            self.window.move(pos)
            self._normal_size = QSize(size)
            self._normal_pos = QPoint(pos)
        finally:
            self._adjusting = False

    def restore(self):
        saved = self.config.get('window')
        size, pos = _rectangle(saved), _position(saved)
        screen = self._select_screen(pos, size)
        if screen is not None:
            if pos is not None and not screen.availableGeometry().intersects(QRect(pos, size)):
                pos = None
            self._place(screen, size, pos)
        if isinstance(saved, dict) and saved.get('maximized') is True:
            self.window.setWindowState(Qt.WindowState.WindowMaximized)

    def attach(self):
        if self._handle is not None:
            return
        self._handle = self.window.windowHandle()
        if self._handle is None:
            return
        app = QApplication.instance()
        self._handle.screenChanged.connect(self._schedule_reconcile)
        app.screenAdded.connect(self._screen_added)
        app.screenRemoved.connect(self._screen_removed)
        for screen in app.screens():
            self._screen_added(screen)
        self.window.installEventFilter(self)
        self._initial_correction = True
        self._schedule_reconcile()

    def _screen_added(self, screen):
        if screen not in self._screens:
            screen.availableGeometryChanged.connect(self._schedule_reconcile)
            self._screens.add(screen)
        self._schedule_reconcile()

    def _screen_removed(self, screen):
        if screen in self._screens:
            try:
                screen.availableGeometryChanged.disconnect(self._schedule_reconcile)
            except RuntimeError:
                pass
            self._screens.discard(screen)
        self._schedule_reconcile()

    def _schedule_reconcile(self, *_):
        if not self._adjusting:
            self._reconcile_timer.start()

    def _reconcile(self):
        if not self.window.isVisible() or self.window.isMinimized():
            return
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self._schedule_reconcile()
            return
        screen = self._handle.screen() if self._handle is not None else None
        screen = screen or self._select_screen(self._normal_pos, self._normal_size)
        if screen is None:
            return
        if self.window.isMaximized():
            self._initial_correction = False
            return
        size = self.window.size()
        pos = self.window.frameGeometry().topLeft()
        if self._initial_correction:
            self._initial_correction = False
            pos = self._normal_pos
        self._place(screen, size, pos)
        self._save_timer.start()

    def eventFilter(self, target, event):
        if (target is self.window and not self._adjusting and self.window.isVisible()
                and event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.WindowStateChange)):
            normal = not self.window.isMaximized() and not self.window.isMinimized()
            if normal and not self._initial_correction:
                self._capture_normal()
            screen = self.window.screen()
            outside_work_area = normal and screen is not None and not screen.availableGeometry().contains(self.window.frameGeometry())
            if event.type() == QEvent.Type.WindowStateChange or outside_work_area:
                self._schedule_reconcile()
            self._save_timer.start()
        return False

    def _capture_normal(self):
        self._normal_size = self.window.size()
        self._normal_pos = self.window.frameGeometry().topLeft()

    def apply_preset(self, key, width=None, height=None):
        if key not in WINDOW_PRESETS:
            raise KeyError(key)
        screen = self.window.screen() or self._select_screen(self._normal_pos, self._normal_size)
        if screen is None:
            return
        if key == 'fit':
            size = screen.availableGeometry().size()
        elif key == 'custom':
            size = _rectangle({'width': width, 'height': height})
        else:
            size = QSize(*WINDOW_PRESETS[key])
        self._initial_correction = False
        if self.window.isMaximized() or self.window.isMinimized():
            if self.window.isVisible():
                self.window.showNormal()
            else:
                self.window.setWindowState(Qt.WindowState.WindowNoState)
        self._place(screen, size)
        self.persist(force=True)

    def persist(self, force=False):
        self._save_timer.stop()
        maximized = self.window.isMaximized()
        if self.window.isVisible() and not maximized and not self.window.isMinimized() and not self._initial_correction:
            self._capture_normal()
        saved = self.config.get('window')
        if self.window.isMinimized() and isinstance(saved, dict):
            maximized |= saved.get('maximized') is True
        pos = self._normal_pos
        window_config = {
            'x': pos.x() if pos is not None else None,
            'y': pos.y() if pos is not None else None,
            'width': self._normal_size.width(),
            'height': self._normal_size.height(),
            'maximized': maximized,
        }
        if force or window_config != saved:
            self.config['window'] = window_config
            self.save_preferences()
