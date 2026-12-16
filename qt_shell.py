"""Main-window navigation and shared presentation for the Qt workbench."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QAction, QActionGroup, QColor, QIcon, QImage, QKeySequence, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLayout, QMainWindow, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from app_version import APP_VERSION
from qt_appearance import Appearance, THEME_MODES, apply_application_appearance
from qt_window_state import WindowState
from site_config import default_config, layout_preferences
from ui_icons import navigation_icon
from localization import tr


NAVIGATION = (
    ('collect', '视频采集', 'collect'),
    ('queue', '下载队列', 'downloads'),
    ('history', '下载历史', 'history'),
    ('logs', '运行日志', 'logs'),
    ('data', '数据管理', 'data'),
    ('theme', '主题切换', 'theme'),
    ('settings', '设置', 'settings'),
    ('about', '关于', 'about'),
)
NAVIGATION_ACTIONS = frozenset(('logs', 'theme'))
TOOLBAR_ACTIONS = {
    'collect': ('queue', 'logs'),
    'queue': ('collect', 'logs'),
    'history': ('collect', 'queue'),
    'data': ('history', 'logs'),
    'settings': ('collect', 'logs'),
    'about': ('collect', 'history'),
}
RESOURCE_ROOT = Path(__file__).resolve().parent


def _tint(hex_color, alpha):
    color = QColor(hex_color)
    color.setAlpha(alpha)
    return color


class WorkbenchBackground(QWidget):
    """The main work area stays opaque at every appearance setting."""

    def __init__(self, shell):
        super().__init__(shell)
        self.shell = shell
        self.setObjectName('workbenchBackground')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor(self.shell.metrics.colors.workspace))


class GlassSurface(QWidget):
    """Paint a small stack of tints and highlights inside the app surface."""

    def __init__(self, shell, surface):
        super().__init__(shell)
        self.shell = shell
        self.surface = surface

    def paintEvent(self, event):
        m = self.shell.metrics
        c = m.colors
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        if rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        radius = m.px(15 if self.surface == 'sidebar' else 14)
        path.addRoundedRect(rect, radius, radius)
        if m.glass_enabled:
            backdrop = QRadialGradient(rect.left(), rect.top(), max(1, rect.width() * 1.05))
            backdrop.setColorAt(0, QColor(c.glow))
            backdrop.setColorAt(1, _tint(c.glow, 0))
            painter.fillPath(path, backdrop)
            wash = QLinearGradient(rect.topLeft(), rect.bottomRight())
            wash.setColorAt(0, _tint(c.glass, 228 if m.dark else 221))
            wash.setColorAt(1, _tint(c.glass, 201 if m.dark else 182))
            painter.fillPath(path, wash)
            light = QRadialGradient(rect.left() + rect.width() * .36, rect.top() - 1,
                                    max(1, rect.width() * .72))
            light.setColorAt(0, _tint(c.glass_shine, 51 if m.dark else 132))
            light.setColorAt(1, _tint(c.glass_shine, 0))
            painter.fillPath(path, light)
            stroke = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            stroke.setColorAt(0, QColor(c.glass_shine))
            stroke.setColorAt(.44, QColor(c.glass_edge))
            stroke.setColorAt(1, QColor(c.glass_edge))
            painter.setPen(QPen(stroke, 1))
            painter.drawPath(path)
        else:
            color = c.sidebar if self.surface == 'sidebar' else c.toolbar
            painter.fillPath(path, QColor(color))
            painter.setPen(QPen(QColor(c.separator), 1))
            painter.drawPath(path)


class GlassMenu(QMenu):
    """A native Qt menu with a bounded, app-local backdrop snapshot."""

    def __init__(self, shell, parent=None):
        super().__init__(parent if parent is not None else shell)
        self.shell = shell
        self._backdrop = None
        self._backdrop_area = None
        self.setProperty('glassPopup', True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        self.aboutToHide.connect(self._clear_backdrop)

    def _clear_backdrop(self):
        self._backdrop = None
        self._backdrop_area = None

    def _prepare_position(self, requested):
        self._clear_backdrop()
        self.ensurePolished()
        menu_size = self.sizeHint()
        screen = QApplication.screenAt(requested) or self.shell.screen()
        if screen is None:
            return requested
        available = screen.availableGeometry()
        position = QPoint(
            max(available.left(), min(requested.x(), available.right() + 1 - menu_size.width())),
            max(available.top(), min(requested.y(), available.bottom() + 1 - menu_size.height())),
        )
        m = self.shell.metrics
        # Never capture the desktop. The small blur is built once for each menu opening.
        if not m.glass_enabled or menu_size.width() > m.px(380) or menu_size.height() > m.px(400):
            return position
        request = QRect(self.shell.mapFromGlobal(position), menu_size)
        sample = request.intersected(self.shell.rect())
        if sample.isEmpty():
            return position
        raw = self.shell.grab(sample).toImage()
        small = QSize(max(1, sample.width() // 6), max(1, sample.height() // 6))
        self._backdrop = raw.scaled(small, Qt.AspectRatioMode.IgnoreAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        self._backdrop.setDevicePixelRatio(1)
        self._backdrop_area = QRectF(sample.translated(-request.topLeft()))
        return position

    def popup_at(self, position):
        super().popup(self._prepare_position(position))

    def paintEvent(self, event):
        m = self.shell.metrics
        c = m.colors
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(event.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if m.glass_enabled:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            inset = max(3, m.px(5))
            rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
            radius = m.px(9)
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            painter.setPen(Qt.PenStyle.NoPen)
            for spread, alpha in ((inset - 1, 7), (inset / 2, 12), (1.0, 18)):
                painter.setBrush(_tint('#000000', alpha))
                shadow = rect.adjusted(-spread, -spread, spread, spread).translated(0, 1)
                painter.drawRoundedRect(shadow, radius + spread, radius + spread)
            painter.fillPath(path, QColor(c.popup))
            if self._backdrop is not None and not self._backdrop.isNull():
                painter.save()
                painter.setClipPath(path)
                painter.drawImage(self._backdrop_area, self._backdrop, QRectF(self._backdrop.rect()))
                painter.restore()
            wash = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            wash.setColorAt(0, _tint(c.popup, 231 if m.dark else 226))
            wash.setColorAt(1, _tint(c.popup, 214 if m.dark else 203))
            painter.fillPath(path, wash)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(c.glass_edge), 1))
            painter.drawPath(path)
        else:
            painter.fillRect(self.rect(), QColor(c.popup))
            painter.setPen(QPen(QColor(c.separator), 1))
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()
        super().paintEvent(event)


class _SidebarHover(QObject):
    """A single easing value, painted only into the affected row."""

    def __init__(self, shell):
        super().__init__(shell)
        self.shell = shell
        self.target = None
        self.value = 0.0
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(125)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._set_value)

    def set_hovered(self, button, hovered):
        if not hovered and self.target is not button:
            return
        self.animation.stop()
        if self.target is not button:
            old = self.target
            self.target = button
            self.value = 0.0
            if old is not None:
                old.update()
        goal = 1.0 if hovered and button.isEnabled() else 0.0
        if not self.shell.metrics.animations_enabled:
            self._set_value(goal)
            return
        self.animation.setStartValue(self.value)
        self.animation.setEndValue(goal)
        self.animation.start()

    def _set_value(self, value):
        self.value = value
        if self.target is not None:
            self.target.update()


class _SidebarButton(QPushButton):
    def __init__(self, shell, text, parent):
        super().__init__(text, parent)
        self.shell = shell
        self.setProperty('animatedSidebar', True)

    def enterEvent(self, event):
        self.shell._sidebar_hover.set_hovered(self, True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.shell._sidebar_hover.set_hovered(self, False)
        super().leaveEvent(event)

    def paintEvent(self, event):
        m = self.shell.metrics
        c = m.colors
        hover = self.shell._sidebar_hover
        ratio = hover.value if hover.target is self and self.isEnabled() else 0.0
        checked = self.isChecked()
        if checked or self.isDown() or ratio:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            radius = m.px(8)
            if checked:
                painter.setBrush(QColor(c.selection))
                painter.drawRoundedRect(rect, radius, radius)
            if self.isDown() or ratio:
                color = c.pressed if self.isDown() else c.active_hover if checked else c.hover
                if not self.isDown():
                    color = _tint(color, round(ratio * 255))
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(rect, radius, radius)
            if checked and m.glass_enabled:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(_tint(c.glass_shine, 92 if m.dark else 152), 1))
                painter.drawRoundedRect(rect, radius, radius)
            painter.end()
        super().paintEvent(event)


class _PageFade(QWidget):
    """Cover the incoming page with one fading tint while it remains interactive."""

    def __init__(self, shell):
        super().__init__(shell.stack)
        self.shell = shell
        self.strength = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), _tint(self.shell.metrics.colors.workspace, round(self.strength * 255)))


class StatusLabel(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self._message = ''

    def set_message(self, message):
        self._message = message
        self.setToolTip(message)
        self.setAccessibleName(message)
        self.elide()

    def elide(self):
        oneline = ' '.join(self._message.splitlines())
        self.setText(self.fontMetrics().elidedText(oneline, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.elide()


class WorkbenchShell(QMainWindow):
    page_changed = Signal(str)
    appearance_changed = Signal()
    layout_reset = Signal()

    def __init__(self, config, save_preferences):
        super().__init__()
        self.config = config
        self.save_preferences = save_preferences
        self.config['layout'] = layout_preferences(self.config.get('layout'))
        self.metrics = Appearance.from_config(config)
        self.active_page = 'collect'
        self._pages = {}
        self._navigation_actions = {'theme': self._show_theme_menu}
        self._compact_nav = None
        self._last_device_ratio = None
        self._sidebar_hover = _SidebarHover(self)
        self._sidebar_animation = QVariantAnimation(self)
        self._sidebar_animation.setDuration(185)
        self._sidebar_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sidebar_animation.valueChanged.connect(self._animate_sidebar_size)
        self._sidebar_animation.finished.connect(self._finish_sidebar_transition)
        self._layout_save_timer = QTimer(self, interval=350, singleShot=True)
        self._layout_save_timer.timeout.connect(self.save_preferences)
        self.setObjectName('workbench')
        self.setWindowTitle(f'VideoCollector v{APP_VERSION}')
        logo_path = RESOURCE_ROOT / 'assets' / 'video-collector-window.png'
        self._logo = QPixmap(str(logo_path))
        self.setWindowIcon(QIcon(str(logo_path)))
        root = WorkbenchBackground(self)
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.shell_splitter = QSplitter(Qt.Orientation.Horizontal, root)
        self.shell_splitter.setObjectName('shellSplit')
        self.shell_splitter.setChildrenCollapsible(False)
        layout.addWidget(self.shell_splitter)
        self._build_sidebar_actions()
        self._build_sidebar(self.shell_splitter)
        self._build_workspace(self.shell_splitter)
        self.shell_splitter.setStretchFactor(0, 0)
        self.shell_splitter.setStretchFactor(1, 1)
        self.shell_splitter.splitterMoved.connect(self._sidebar_moved)
        self.window_state = WindowState(self, config, save_preferences)
        self.apply_appearance()
        self.window_state.restore()
        app = QApplication.instance()
        app.styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        app.applicationStateChanged.connect(self._system_accessibility_changed)

    def _build_sidebar_actions(self):
        self.sidebar_action = QAction(self)
        self.sidebar_action.setShortcut(QKeySequence('Ctrl+Shift+S'))
        self.sidebar_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.sidebar_action.triggered.connect(self.toggle_sidebar)
        self.addAction(self.sidebar_action)
        self.theme_menu = GlassMenu(self)
        self.theme_menu.setObjectName('themePopover')
        self._popover_animation = QVariantAnimation(self)
        self._popover_animation.setDuration(110)
        self._popover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._popover_animation.valueChanged.connect(self.theme_menu.setWindowOpacity)
        self.theme_menu.aboutToHide.connect(self._reset_theme_popup)
        group = QActionGroup(self.theme_menu)
        group.setExclusive(True)
        self.theme_actions = {}
        for key, text in THEME_MODES.items():
            text = tr(text)
            action = self.theme_menu.addAction(text)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, mode=key: self.set_theme(mode))
            group.addAction(action)
            self.theme_actions[key] = action

    def _build_sidebar(self, layout):
        self.sidebar = GlassSurface(self, 'sidebar')
        self.sidebar.setObjectName('glassNavigation')
        self.sidebar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.sidebar_layout = QVBoxLayout(self.sidebar)
        self.sidebar_layout.setSpacing(0)
        layout.addWidget(self.sidebar)

        self.sidebar_toggle = QToolButton(self.sidebar)
        self.sidebar_toggle.setObjectName('sidebarToggle')
        self.sidebar_toggle.setProperty('role', 'sidebarToggle')
        self.sidebar_toggle.setDefaultAction(self.sidebar_action)
        self.sidebar_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.sidebar_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_layout.addWidget(self.sidebar_toggle, 0, Qt.AlignmentFlag.AlignHCenter)

        header = QWidget(self.sidebar)
        self.brand_header = header
        self.brand_layout = QHBoxLayout(header)
        self.brand_mark = QLabel(header)
        self.brand_mark.setAccessibleName('VideoCollector')
        self.brand_layout.addWidget(self.brand_mark)
        self.brand_text = QWidget(header)
        brand_text_layout = QVBoxLayout(self.brand_text)
        brand_text_layout.setContentsMargins(0, 0, 0, 0)
        brand_text_layout.setSpacing(0)
        self.brand_name = StatusLabel(self.brand_text)
        self.brand_name.setProperty('role', 'brand')
        self.brand_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.brand_name.set_message('VideoCollector')
        self.brand_version = QLabel(f'v{APP_VERSION}', self.brand_text)
        self.brand_version.setProperty('role', 'brandVersion')
        brand_text_layout.addWidget(self.brand_name)
        brand_text_layout.addWidget(self.brand_version)
        self.brand_layout.addWidget(self.brand_text, 1)
        self.sidebar_layout.addWidget(header)

        self.sidebar_scroll = QScrollArea(self.sidebar)
        self.sidebar_scroll.setObjectName('sidebarScroll')
        self.sidebar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sidebar_layout.addWidget(self.sidebar_scroll, 1)
        menu = QWidget()
        menu.setObjectName('sidebarMenu')
        self.sidebar_scroll.setWidget(menu)
        self.nav_layout = QVBoxLayout(menu)
        self.nav_layout.setContentsMargins(0, 0, 0, 0)
        self.nav_buttons = {}
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for key, label, _icon in NAVIGATION:
            label = tr(label)
            if key == 'theme':
                self.nav_layout.addStretch(1)
            button = _SidebarButton(self, label, menu)
            button.setObjectName('nav_' + key)
            if key not in NAVIGATION_ACTIONS:
                button.setCheckable(True)
                button.setChecked(key == self.active_page)
                self.nav_group.addButton(button)
            else:
                button.setEnabled(key in self._navigation_actions)
            button.setProperty('role', 'sidebarButton')
            button.setAccessibleName(label)
            button.setToolTip(label)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, entry=key: self._activate_navigation(entry))
            self.nav_buttons[key] = button
            self.nav_layout.addWidget(button)

    def _build_workspace(self, layout):
        pane = QWidget(self)
        pane.setObjectName('workspacePane')
        pane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.workspace_layout = QVBoxLayout(pane)
        self.workspace_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.toolbar = GlassSurface(self, 'toolbar')
        self.toolbar.setObjectName('workbenchToolbar')
        self.toolbar_layout = QHBoxLayout(self.toolbar)
        headings = QWidget(self.toolbar)
        headings.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.heading_layout = QVBoxLayout(headings)
        self.heading_layout.setContentsMargins(0, 0, 0, 0)
        self.page_heading = QLabel(headings)
        self.page_heading.setObjectName('pageHeading')
        self.page_heading.setProperty('role', 'toolbarTitle')
        self.page_heading.setTextFormat(Qt.TextFormat.PlainText)
        self.page_description = StatusLabel(headings)
        self.page_description.setObjectName('pageDescription')
        self.page_description.setProperty('role', 'toolbarSubtitle')
        self.page_description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.page_description.setTextFormat(Qt.TextFormat.PlainText)
        self.heading_layout.addWidget(self.page_heading)
        self.heading_layout.addWidget(self.page_description)
        self.toolbar_layout.addWidget(headings, 1)
        self.toolbar_buttons = {}
        for key, label, _ in NAVIGATION:
            label = tr(label)
            if key not in ('collect', 'queue', 'history', 'logs'):
                continue
            button = QToolButton(self.toolbar)
            button.setObjectName('toolbar_' + key)
            button.setProperty('role', 'toolbarButton')
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, entry=key: self._activate_navigation(entry))
            button.hide()
            self.toolbar_buttons[key] = button
        self.workspace_layout.addWidget(self.toolbar)
        self.stack = QStackedWidget(pane)
        self.stack.setObjectName('workbenchPages')
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._page_fade = _PageFade(self)
        self._page_animation = QVariantAnimation(self)
        self._page_animation.setStartValue(.19)
        self._page_animation.setEndValue(0.0)
        self._page_animation.setDuration(125)
        self._page_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._page_animation.valueChanged.connect(self._set_page_fade)
        self._page_animation.finished.connect(self._page_fade.hide)
        self.stack.installEventFilter(self)
        self.workspace_layout.addWidget(self.stack, 1)

        self.status_bar = QFrame(pane)
        self.status_bar.setObjectName('workbenchStatus')
        self.status_layout = QHBoxLayout(self.status_bar)
        self.status_label = StatusLabel(self.status_bar)
        self.status_label.setObjectName('applicationStatus')
        self.status_label.setProperty('role', 'muted')
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setMinimumWidth(0)
        self.status_layout.addWidget(self.status_label, 1)
        self.workspace_layout.addWidget(self.status_bar)
        layout.addWidget(pane)

    def set_navigation_action(self, key, callback):
        if key not in NAVIGATION_ACTIONS:
            raise KeyError(key)
        self._navigation_actions[key] = callback
        self.nav_buttons[key].setEnabled(True)
        self._update_toolbar_actions()

    def _activate_navigation(self, key):
        if key in NAVIGATION_ACTIONS:
            if callback := self._navigation_actions.get(key):
                callback()
            return
        self.navigate(key)

    def _show_theme_menu(self):
        button = self.nav_buttons['theme']
        rest_opacity = .98 if self.metrics.glass_enabled else 1.0
        self._popover_animation.stop()
        animate = self.metrics.animations_enabled and self.metrics.glass_enabled
        self.theme_menu.setWindowOpacity(.84 if animate else rest_opacity)
        self.theme_menu.popup_at(button.mapToGlobal(button.rect().topRight()))
        if animate:
            self._popover_animation.setStartValue(.84)
            self._popover_animation.setEndValue(rest_opacity)
            self._popover_animation.start()

    def _reset_theme_popup(self):
        self._popover_animation.stop()
        self.theme_menu.setWindowOpacity(1.0)

    def _update_toolbar_actions(self):
        for button in self.toolbar_buttons.values():
            button.hide()
            self.toolbar_layout.removeWidget(button)
        for key in TOOLBAR_ACTIONS.get(self.active_page, ()):
            button = self.toolbar_buttons[key]
            if key in NAVIGATION_ACTIONS and key not in self._navigation_actions:
                continue
            self.toolbar_layout.addWidget(button)
            button.show()

    def _set_page_fade(self, strength):
        self._page_fade.strength = strength
        self._page_fade.update()

    def _transition_page(self):
        self._page_animation.stop()
        self._page_fade.hide()
        if self.metrics.animations_enabled and self.isVisible():
            self._page_fade.setGeometry(self.stack.rect())
            self._set_page_fade(.19)
            self._page_fade.raise_()
            self._page_fade.show()
            self._page_animation.start()

    def set_theme(self, theme):
        if theme not in THEME_MODES:
            raise ValueError(theme)
        self.config['theme'] = theme
        self.apply_appearance()
        if self.save_preferences():
            self.set_status(tr('主题已切换为{0}。').format(tr(THEME_MODES[theme])))

    def set_page(self, key, title, description, widget):
        if key not in self.nav_buttons or key in NAVIGATION_ACTIONS:
            raise KeyError(key)
        if previous := self._pages.get(key):
            self.stack.removeWidget(previous[2])
            previous[2].deleteLater()
        scroll = QScrollArea(self.stack)
        scroll.setObjectName('pageScroll_' + key)
        scroll.setProperty('role', 'pageScroll')
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setWidget(widget)
        self._pages[key] = (title, description, scroll)
        self.stack.addWidget(scroll)
        if self.active_page == key:
            self.navigate(key)

    def navigate(self, key):
        page = self._pages.get(key)
        if page is None:
            if key not in self.nav_buttons:
                raise KeyError(key)
            return False
        previous = self.stack.currentWidget()
        self.active_page = key
        self.nav_buttons[key].setChecked(True)
        title, description, widget = page
        self.page_heading.setText(title)
        self.page_description.set_message(description)
        self.page_description.setVisible(bool(description))
        self.stack.setCurrentWidget(widget)
        self._update_toolbar_actions()
        self._refresh_nav_icons()
        if previous is not widget:
            self._transition_page()
            self.page_changed.emit(key)
        return True

    def set_status(self, text):
        self.status_label.set_message(tr(str(text or '')))

    def apply_appearance(self):
        self.metrics = Appearance.from_config(self.config)
        self._page_animation.stop()
        self._page_fade.hide()
        self._sidebar_hover.animation.stop()
        current = self._sidebar_hover.target
        self._sidebar_hover._set_value(float(current is not None and current.underMouse()))
        apply_application_appearance(self.metrics)
        m = self.metrics
        self.sidebar_layout.setContentsMargins(m.px(10), m.px(10), m.px(10), m.px(10))
        self.sidebar_layout.setSpacing(m.px(8))
        self.brand_layout.setSpacing(m.px(8))
        self.nav_layout.setSpacing(m.px(3))
        self.workspace_layout.setContentsMargins(m.px(15), m.px(10), m.px(14), m.px(8))
        self.workspace_layout.setSpacing(m.px(9))
        self.toolbar_layout.setContentsMargins(m.px(14), m.px(6), m.px(6), m.px(6))
        self.toolbar_layout.setSpacing(m.px(5))
        self.heading_layout.setSpacing(0)
        for button in self.toolbar_buttons.values():
            button.setFixedSize(m.px(32), m.px(32))
            button.setIconSize(QSize(m.px(17), m.px(17)))
        self.status_layout.setContentsMargins(0, m.px(5), 0, 0)
        self.theme_actions[m.mode].setChecked(True)
        toggle_size = m.px(28)
        self.sidebar_toggle.setFixedSize(toggle_size, toggle_size)
        self._compact_nav = None
        self._update_nav_size()
        self._refresh_nav_icons()
        self.centralWidget().update()
        self.sidebar.update()
        self.toolbar.update()
        self.brand_name.elide()
        self.page_description.elide()
        self.status_label.elide()
        self.appearance_changed.emit()

    def _system_theme_changed(self, _scheme):
        if self.metrics.mode == 'system':
            self.apply_appearance()

    def _system_accessibility_changed(self, state):
        if state == Qt.ApplicationState.ApplicationActive and Appearance.from_config(self.config) != self.metrics:
            self.apply_appearance()

    def toggle_sidebar(self):
        layout = self.config['layout']
        layout['sidebar_collapsed'] = not layout['sidebar_collapsed']
        self._update_nav_size(animate=True)
        self._refresh_sidebar_toggle_icon()
        self._layout_save_timer.stop()
        self.save_preferences()

    def _sidebar_moved(self, _position, _index):
        if (not self.config['layout']['sidebar_collapsed']
                and self._sidebar_animation.state() == QVariantAnimation.State.Stopped):
            width = self.metrics.unscaled_px(self.shell_splitter.sizes()[0])
            self.config['layout']['sidebar_width'] = max(150, min(360, width))
            self._layout_save_timer.start()

    def _update_nav_size(self, *, animate=False):
        self._sidebar_animation.stop()
        m = self.metrics
        prefs = self.config['layout']
        compact = prefs['sidebar_collapsed']
        current = self.sidebar.width()
        self.shell_splitter.setHandleWidth(1 if compact else m.px(7))
        available = max(1, self.width() - self.shell_splitter.handleWidth())
        if compact:
            low = high = target = m.px(64)
        else:
            reserve = min(round(available * .68), m.px(650))
            high = max(1, min(m.px(360), available - reserve))
            low = min(m.px(150), high)
            target = min(high, max(low, m.px(prefs['sidebar_width'])))
        moving = animate and m.animations_enabled and self.isVisible() and abs(current - target) > 1
        handle = self.shell_splitter.handle(1)
        handle.setEnabled(not compact and not moving)
        handle.setToolTip(tr('拖动可调整侧边栏宽度') if handle.isEnabled() else '')
        toggle_text = tr('展开侧边栏') if compact else tr('折叠侧边栏')
        self.sidebar_action.setText(toggle_text)
        self.sidebar_action.setToolTip(f'{toggle_text} (Ctrl+Shift+S)')
        self.sidebar_toggle.setAccessibleName(toggle_text)
        if moving:
            # Keep labels out of the narrow part of an expanding transition.
            self._apply_sidebar_mode(True)
            self._animate_sidebar_size(current)
            self._sidebar_animation.setStartValue(current)
            self._sidebar_animation.setEndValue(target)
            self._sidebar_animation.start()
        else:
            self.sidebar.setMinimumWidth(low)
            self.sidebar.setMaximumWidth(high)
            if abs(self.shell_splitter.sizes()[0] - target) > 1 or compact != self._compact_nav:
                self.shell_splitter.setSizes([target, max(1, available - target)])
            self._apply_sidebar_mode(compact)

    def _apply_sidebar_mode(self, compact):
        if compact == self._compact_nav:
            return
        m = self.metrics
        self._compact_nav = compact
        self.sidebar_layout.setAlignment(
            self.sidebar_toggle, Qt.AlignmentFlag.AlignHCenter if compact else Qt.AlignmentFlag.AlignRight)
        self.brand_text.setVisible(not compact)
        self.brand_layout.setAlignment(self.brand_mark, Qt.AlignmentFlag.AlignHCenter if compact else Qt.AlignmentFlag.AlignLeft)
        self.brand_layout.setContentsMargins(0 if compact else m.px(5), 0, 0, 0)
        for key, label, _ in NAVIGATION:
            label = tr(label)
            button = self.nav_buttons[key]
            button.setText('' if compact else label)
            button.setProperty('compact', compact)
            button.style().unpolish(button)
            button.style().polish(button)

    def _animate_sidebar_size(self, value):
        width = round(value)
        self.sidebar.setFixedWidth(width)
        total = self.width() - self.shell_splitter.handleWidth()
        self.shell_splitter.setSizes([width, max(1, total - width)])

    def _finish_sidebar_transition(self):
        self._update_nav_size()
        self._refresh_sidebar_toggle_icon()

    @staticmethod
    @lru_cache(maxsize=168)
    def _nav_icon(icon, color, size, device_ratio):
        physical = max(8, round(size * device_ratio))
        art = navigation_icon(icon, color, physical)
        image = QImage(art.tobytes(), physical, physical, physical * 4, QImage.Format.Format_RGBA8888)
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(device_ratio)
        return QIcon(pixmap)

    def themed_icon(self, name, *, size=17, color=None):
        """Build a shared DPI-aware line icon at the current interface scale."""
        ink = color if color is not None else self.metrics.colors.muted
        return self._nav_icon(name, ink, self.metrics.px(size), self.devicePixelRatioF())

    def _refresh_sidebar_toggle_icon(self):
        metrics = self.metrics
        icon_size = metrics.px(16)
        icon = 'sidebar_expand' if self.config['layout']['sidebar_collapsed'] else 'sidebar_collapse'
        self.sidebar_action.setIcon(self._nav_icon(icon, metrics.colors.muted, icon_size, self.devicePixelRatioF()))
        self.sidebar_toggle.setIconSize(QSize(icon_size, icon_size))

    def _refresh_nav_icons(self):
        m = self.metrics
        dpr = self.devicePixelRatioF()
        self._last_device_ratio = dpr
        icon_size = m.px(18)
        for key, _label, icon in NAVIGATION:
            color = m.colors.accent if key == self.active_page else m.colors.muted
            button = self.nav_buttons[key]
            button.setIcon(self._nav_icon(icon, color, icon_size, dpr))
            button.setIconSize(QSize(icon_size, icon_size))
            if key in self.toolbar_buttons:
                tool_size = m.px(17)
                self.toolbar_buttons[key].setIcon(self._nav_icon(icon, m.colors.muted, tool_size, dpr))
        self._refresh_sidebar_toggle_icon()
        logo_size = m.px(30)
        physical_logo_size = round(logo_size * dpr)
        logo = self._logo.scaled(physical_logo_size, physical_logo_size,
                                 Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        logo.setDevicePixelRatio(dpr)
        self.brand_mark.setPixmap(logo)
        self.brand_mark.setFixedSize(logo_size, logo_size)

    def apply_window_preset(self, key, width=None, height=None):
        self.window_state.apply_preset(key, width, height)

    def reset_appearance(self):
        defaults = default_config()
        self.config['theme'] = defaults['theme']
        self.config['appearance'] = defaults['appearance']
        self.config['layout'] = defaults['layout']
        self._layout_save_timer.stop()
        self.apply_appearance()
        self.layout_reset.emit()
        self.window_state.apply_preset('standard')

    def persist_window(self):
        self.window_state.persist()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'status_label'):
            self._update_nav_size()

    def eventFilter(self, target, event):
        if target is self.stack and event.type() == QEvent.Type.Resize:
            self._page_fade.setGeometry(self.stack.rect())
        return super().eventFilter(target, event)

    def event(self, event):
        result = super().event(event)
        if (event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, 'nav_buttons')
                and self._last_device_ratio != self.devicePixelRatioF()):
            self._refresh_nav_icons()
        return result

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, 'window_state', None):
            self.window_state.attach()
        self._update_nav_size()
        if self._last_device_ratio != self.devicePixelRatioF():
            self._refresh_nav_icons()

    def closeEvent(self, event):
        if self._layout_save_timer.isActive():
            self._layout_save_timer.stop()
            self.save_preferences()
        self.persist_window()
        super().closeEvent(event)
