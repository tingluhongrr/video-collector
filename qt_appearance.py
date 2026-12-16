"""Theme, density and user-scale tokens for the Qt Windows workbench."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
import sys

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QAbstractSpinBox, QComboBox, QProxyStyle, QPushButton, QStyle, QStyleOptionComboBox, QToolButton, QWidget,
)

from site_config import appearance_preferences, default_config


THEME_MODES = {'system': '跟随系统', 'light': '浅色', 'dark': '深色'}
DENSITIES = {'compact': '紧凑', 'standard': '标准', 'spacious': '宽松'}
MOTION_MODES = {'system': '跟随系统', 'full': '启用动画', 'reduced': '减少动画'}
GLASS_MODES = {'auto': '跟随系统', 'solid': '不透明'}
_DENSITY_FACTORS = {'compact': 0.87, 'standard': 1.0, 'spacious': 1.14}
_DEFAULT_THEME = default_config()['theme']


# The control layer uses tinted glass. Content, fields and tables use solid surfaces.
@dataclass(frozen=True)
class Colors:
    background: str
    glow: str
    sidebar: str
    toolbar: str
    workspace: str
    glass: str
    glass_edge: str
    glass_shine: str
    popup: str
    card: str
    field: str
    preview: str
    control: str
    separator: str
    border: str
    ink: str
    muted: str
    disabled: str
    hover: str
    pressed: str
    selection: str
    active_hover: str
    accent: str
    accent_button: str
    accent_hover: str
    accent_pressed: str
    primary: str
    primary_hover: str
    primary_pressed: str
    progress_track: str
    success: str
    warning: str
    error: str
    success_tint: str
    warning_tint: str
    error_tint: str
    info_tint: str


LIGHT = Colors(
    background='#f2f4f7', glow='#dbe7fb', sidebar='#eff1f7', toolbar='#f7f8fb',
    workspace='#ffffff', glass='#edf2fb', glass_edge='#cfd8e8', glass_shine='#ffffff',
    popup='#fdfdff', card='#ffffff', field='#f7f8fb', preview='#edf1f8', control='#fcfcfe',
    separator='#e1e5ec', border='#cfd6e2', ink='#17202c', muted='#4c5970', disabled='#687587',
    hover='#edf1f7', pressed='#e4eaf4', selection='#d9e7fb', active_hover='#cbdff9',
    accent='#175199', accent_button='#3471c4', accent_hover='#2865b9', accent_pressed='#2255a0',
    primary='#e0ebfd', primary_hover='#d4e4fa', primary_pressed='#c7dcf8', progress_track='#e9edf4',
    success='#145c40', warning='#78520c', error='#9b3446',
    success_tint='#e3f3eb', warning_tint='#f9efd9', error_tint='#fae7ec', info_tint='#e6eefb',
)
DARK = Colors(
    background='#191c23', glow='#334064', sidebar='#252a35', toolbar='#222630',
    workspace='#232731', glass='#283245', glass_edge='#465167', glass_shine='#737c90',
    popup='#282d39', card='#272c37', field='#1d212a', preview='#181c24', control='#303642',
    separator='#393f50', border='#4b556a', ink='#f0f3f9', muted='#adb9cd', disabled='#94a0b2',
    hover='#353d4d', pressed='#404b60', selection='#334b6e', active_hover='#3c587e',
    accent='#b9d5ff', accent_button='#79a8ee', accent_hover='#94baf4', accent_pressed='#6c9ce3',
    primary='#2e4567', primary_hover='#375378', primary_pressed='#405e88', progress_track='#353d4e',
    success='#91d9b5', warning='#f6cf8b', error='#ffaaba',
    success_tint='#253e39', warning_tint='#413a2c', error_tint='#482f3b', info_tint='#2d405c',
)


# SystemParametersInfoW values from winuser.h. Read current preferences only.
_SPI_GETHIGHCONTRAST = 0x0042
_SPI_GETDISABLEOVERLAPPEDCONTENT = 0x1040
_SPI_GETCLIENTAREAANIMATION = 0x1042
_HCF_HIGHCONTRASTON = 0x00000001


class _HighContrast(ctypes.Structure):
    _fields_ = (('cbSize', wintypes.UINT), ('dwFlags', wintypes.DWORD),
                ('lpszDefaultScheme', wintypes.LPWSTR))


@dataclass(frozen=True)
class SystemEffects:
    animation: bool = True
    transparency: bool = True
    high_contrast: bool = False


def system_effects():
    if sys.platform != 'win32':
        return SystemEffects()
    try:
        query = ctypes.windll.user32.SystemParametersInfoW
        query.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT)
        query.restype = wintypes.BOOL
    except (AttributeError, OSError):
        return SystemEffects(transparency=False)

    animate = wintypes.BOOL(True)
    overlapped = wintypes.BOOL(False)
    high_contrast = _HighContrast()
    high_contrast.cbSize = ctypes.sizeof(high_contrast)
    query(_SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(animate), 0)
    query(_SPI_GETDISABLEOVERLAPPEDCONTENT, 0, ctypes.byref(overlapped), 0)
    query(_SPI_GETHIGHCONTRAST, high_contrast.cbSize, ctypes.byref(high_contrast), 0)

    # Windows 10/11 personalization can turn off transparency independently of
    # the accessibility switch. A missing setting keeps the OS default.
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            transparency = winreg.QueryValueEx(key, 'EnableTransparency')[0] != 0
    except OSError:
        transparency = True
    return SystemEffects(bool(animate.value), transparency and not overlapped.value,
                         bool(high_contrast.dwFlags & _HCF_HIGHCONTRASTON))


def _contrast_colors(colors, dark):
    background, ink = ('#000000', '#ffffff') if dark else ('#ffffff', '#000000')
    border = '#dce3f1' if dark else '#262d39'
    accent = '#badaff' if dark else '#002f76'
    selection = '#293956' if dark else '#dfeaff'
    return replace(
        colors, background=background, glow=background, sidebar=background, toolbar=background,
        workspace=background, card=background, field=background, preview=background, control=background,
        popup=background, ink=ink, muted=ink, border=border, separator=border, glass_edge=border,
        selection=selection, active_hover=selection, accent=accent,
        hover=selection, pressed=selection, primary=selection, primary_hover=selection, primary_pressed=selection,
        progress_track=selection,
    )


@dataclass(frozen=True)
class Appearance:
    mode: str
    density: str
    scale: int
    dark: bool
    motion: str = 'system'
    material: str = 'auto'
    effects: SystemEffects = SystemEffects()
    desktop_depth: int = 32

    @classmethod
    def from_config(cls, config, *, screen=None):
        mode = config.get('theme')
        if not isinstance(mode, str) or mode not in THEME_MODES:
            mode = _DEFAULT_THEME
        prefs = appearance_preferences(config.get('appearance'))
        app = QApplication.instance()
        system_dark = app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Dark
        if screen is None and app is not None:
            screen = app.primaryScreen()
        return cls(mode, prefs['density'], prefs['scale'], mode == 'dark' or mode == 'system' and system_dark,
                   prefs['motion'], prefs['material'], system_effects(), screen.depth() if screen else 32)

    @property
    def colors(self):
        colors = DARK if self.dark else LIGHT
        return _contrast_colors(colors, self.dark) if self.high_contrast else colors

    @property
    def high_contrast(self):
        return self.effects.high_contrast

    @property
    def animations_enabled(self):
        return not self.high_contrast and self.motion != 'reduced' and (
            self.motion == 'full' or self.effects.animation)

    @property
    def glass_enabled(self):
        return (self.material != 'solid' and self.effects.transparency
                and not self.high_contrast and self.desktop_depth >= 24)

    def px(self, value):
        """Widget geometry in logical pixels, with user scale and density."""
        return round(value * self.scale / 100 * _DENSITY_FACTORS[self.density])

    def unscaled_px(self, value):
        """Store widget measurements at 100% zoom and standard density."""
        return round(value * 100 / self.scale / _DENSITY_FACTORS[self.density])

    def font(self, points):
        """Font size in points. Qt applies the display DPI separately."""
        return round(points * self.scale / 100, 2)

    @property
    def gap(self):
        return self.px(10)

    @property
    def pad(self):
        return self.px(16)


class _WindowThemeFilter(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.dark = False
        self.rules = ''

    def style_root(self, widget):
        if widget.parentWidget() is not None:
            return
        # Owned dialogs and popups inherit the stylesheet from their root.
        previous = getattr(widget, '_video_collector_rules', '')
        current = widget.styleSheet()
        if previous and current.startswith(previous):
            current = current[len(previous):]
        combined = self.rules + current
        if widget.styleSheet() != combined:
            widget._video_collector_rules = self.rules
            widget.setStyleSheet(combined)

    def eventFilter(self, target, event):
        if event.type() == QEvent.Type.Show and isinstance(target, QWidget) and target.isWindow():
            self.style_root(target)
            if target.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip):
                set_window_chrome(target, self.dark)
        return False


class _ButtonSheen(QWidget):
    """A short paint-only hover highlight, with one animation per used control."""

    def __init__(self, button):
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.animation = QVariantAnimation(self)
        self.animation.setStartValue(1.0)
        self.animation.setEndValue(0.0)
        self.animation.setDuration(115)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(self.hide)
        self.hide()

    def show_for(self, metrics):
        self.animation.stop()
        self.metrics = metrics
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
        self.animation.start()

    def cancel(self):
        self.animation.stop()
        self.hide()

    def paintEvent(self, event):
        color = QColor(self.metrics.colors.glass_shine)
        color.setAlphaF(0.13 * float(self.animation.currentValue()))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1),
                                self.metrics.px(7), self.metrics.px(7))


def _draw_chevron(painter, center, direction, metrics, enabled):
    spread = max(2, metrics.px(3))
    rise = max(1, metrics.px(2)) * direction
    color = metrics.colors.muted if enabled else metrics.colors.disabled
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), max(1.0, 1.25 * metrics.px(10) / 10),
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawPolyline(QPolygonF((QPointF(center.x() - spread, center.y() - rise),
                                    QPointF(center.x(), center.y() + rise),
                                    QPointF(center.x() + spread, center.y() - rise))))
    painter.restore()


class _ComboChevron(QWidget):
    """Paint a DPI-aware arrow over the dropdown hit area without consuming clicks."""

    def __init__(self, combo):
        super().__init__(combo)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def refresh(self, metrics):
        self.metrics = metrics
        combo = self.parentWidget()
        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        rect = combo.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                            QStyle.SubControl.SC_ComboBoxArrow, combo)
        self.setGeometry(rect)
        self.raise_()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        _draw_chevron(painter, self.rect().center(), 1, self.metrics, self.isEnabled())


class _ControlVisualFilter(QObject):
    def __init__(self, app, metrics):
        super().__init__(app)
        self.metrics = metrics

    def eventFilter(self, target, event):
        kind = event.type()
        if isinstance(target, QComboBox):
            arrow = getattr(target, '_combo_chevron', None)
            if kind == QEvent.Type.Show or arrow is not None and kind in (
                QEvent.Type.Resize, QEvent.Type.StyleChange, QEvent.Type.EnabledChange,
                QEvent.Type.LayoutDirectionChange,
            ):
                if arrow is None:
                    arrow = target._combo_chevron = _ComboChevron(target)
                arrow.refresh(self.metrics)
                arrow.show()
            return False
        if kind not in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.EnabledChange):
            return False
        if not isinstance(target, (QPushButton, QToolButton)):
            return False
        if target.property('role') in ('sidebarButton', 'sidebarToggle', 'toolbarButton'):
            return False
        sheen = getattr(target, '_hover_sheen', None)
        if kind == QEvent.Type.Enter and target.isEnabled() and self.metrics.animations_enabled:
            if sheen is None:
                sheen = target._hover_sheen = _ButtonSheen(target)
            sheen.show_for(self.metrics)
        elif sheen is not None:
            sheen.cancel()
        return False


class _WorkbenchStyle(QProxyStyle):
    _arrow_directions = {
        QStyle.PrimitiveElement.PE_IndicatorArrowDown: 1,
        QStyle.PrimitiveElement.PE_IndicatorArrowUp: -1,
        QStyle.PrimitiveElement.PE_IndicatorSpinDown: 1,
        QStyle.PrimitiveElement.PE_IndicatorSpinUp: -1,
    }

    def __init__(self, metrics):
        super().__init__('Fusion')
        self.metrics = metrics

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Widget_Animation_Duration and not self.metrics.animations_enabled:
            return 0
        return super().styleHint(hint, option, widget, returnData)

    def drawPrimitive(self, element, option, painter, widget=None):
        direction = self._arrow_directions.get(element)
        if direction is None or not isinstance(widget, (QComboBox, QAbstractSpinBox)):
            return super().drawPrimitive(element, option, painter, widget)
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        _draw_chevron(painter, option.rect.center(), direction, self.metrics, enabled)


def set_window_chrome(widget, dark):
    """Theme Windows-managed captions when the installed DWM supports it."""
    if sys.platform != 'win32':
        return
    try:
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)
        set_attribute.restype = ctypes.c_long
        preference = ctypes.c_int(int(dark))
        handle = int(widget.winId())
        if set_attribute(handle, 20, ctypes.byref(preference), ctypes.sizeof(preference)) != 0:
            set_attribute(handle, 19, ctypes.byref(preference), ctypes.sizeof(preference))
    except (OSError, AttributeError, RuntimeError):
        pass


def apply_application_appearance(metrics):
    app = QApplication.instance()
    if not hasattr(app, '_video_collector_style'):
        app._video_collector_style = _WorkbenchStyle(metrics)
        app.setStyle(app._video_collector_style)
        installed = set(QFontDatabase.families())
        app._video_collector_font_families = list(dict.fromkeys(
            name for name in ('Segoe UI Variable Text', 'Segoe UI', 'Microsoft YaHei UI',
                              'Microsoft YaHei', 'Microsoft JhengHei UI', app.font().family())
            if name in installed
        ))
    app._video_collector_style.metrics = metrics
    if not hasattr(app, '_video_collector_visual_filter'):
        app._video_collector_visual_filter = _ControlVisualFilter(app, metrics)
        app.installEventFilter(app._video_collector_visual_filter)
    app._video_collector_visual_filter.metrics = metrics
    font = QFont(app.font())
    if app._video_collector_font_families:
        font.setFamilies(app._video_collector_font_families)
    font.setPointSizeF(metrics.font(10))
    app.setFont(font)
    app.setPalette(_palette(metrics.colors))
    app.setEffectEnabled(Qt.UIEffect.UI_General, metrics.animations_enabled)
    app.setEffectEnabled(Qt.UIEffect.UI_AnimateMenu, False)
    app.setEffectEnabled(Qt.UIEffect.UI_FadeMenu, False)
    if not hasattr(app, '_video_collector_window_theme'):
        app._video_collector_window_theme = _WindowThemeFilter(app)
        app.installEventFilter(app._video_collector_window_theme)
    window_theme = app._video_collector_window_theme
    window_theme.dark = metrics.dark
    window_theme.rules = _stylesheet(metrics)
    for window in app.topLevelWidgets():
        if window.isVisible() or window.inherits('QMainWindow'):
            window_theme.style_root(window)
        if window.isVisible() and window.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip):
            set_window_chrome(window, metrics.dark)


def _palette(colors):
    roles = QPalette.ColorRole
    data = {
        roles.Window: colors.background, roles.WindowText: colors.ink,
        roles.Base: colors.field, roles.AlternateBase: colors.field,
        roles.Text: colors.ink, roles.Button: colors.control, roles.ButtonText: colors.ink,
        roles.ToolTipBase: colors.popup, roles.ToolTipText: colors.ink,
        roles.Highlight: colors.selection, roles.HighlightedText: colors.ink,
        roles.PlaceholderText: colors.muted, roles.Link: colors.accent, roles.LinkVisited: colors.accent,
        roles.Mid: colors.border, roles.Dark: colors.separator, roles.Light: colors.hover,
    }
    palette = QPalette()
    for role, color in data.items():
        palette.setColor(role, QColor(color))
    for role in (roles.Text, roles.WindowText, roles.ButtonText, roles.PlaceholderText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors.disabled))
    return palette


def _stylesheet(m):
    c, p = m.colors, m.px
    radius = p(9)
    return f'''
QMainWindow, QDialog {{ background: {c.background}; color: {c.ink}; }}
QLabel {{ color: {c.ink}; background: transparent; }}
QWidget[role="card"] {{ background: {c.card}; border: 1px solid {c.separator}; border-radius: {p(12)}px; }}
QWidget[role="card"] QLabel, QWidget[role="card"] QCheckBox, QWidget[role="card"] QRadioButton {{
    background: transparent; border: none;
}}
QLabel[role="muted"], QLabel[role="toolbarSubtitle"] {{ color: {c.muted}; }}
QLabel[role="brand"] {{ font-size: {m.font(12)}pt; font-weight: 650; }}
QLabel[role="brandVersion"], QLabel[role="toolbarSubtitle"] {{ color: {c.muted}; font-size: {m.font(9)}pt; }}
QLabel[role="title"] {{ font-size: {m.font(21)}pt; font-weight: 650; }}
QLabel[role="toolbarTitle"] {{ font-size: {m.font(16)}pt; font-weight: 650; }}
QLabel[role="section"] {{ font-size: {m.font(11.5)}pt; font-weight: 650; }}
QLabel[role="badge"] {{ background: {c.hover}; border-radius: {p(6)}px; padding: {p(2)}px {p(7)}px; }}
QLabel[role="badge"][tone="success"] {{ color: {c.success}; background: {c.success_tint}; }}
QLabel[role="badge"][tone="warning"] {{ color: {c.warning}; background: {c.warning_tint}; }}
QLabel[role="badge"][tone="error"] {{ color: {c.error}; background: {c.error_tint}; }}
QLabel[role="badge"][tone="info"] {{ color: {c.accent}; background: {c.info_tint}; }}
QPushButton, QToolButton {{
    border: 1px solid {c.border}; background: {c.control}; color: {c.ink};
    border-radius: {radius}px; padding: {p(5)}px {p(11)}px; min-height: {p(20)}px;
}}
QPushButton:hover, QToolButton:hover {{ background: {c.hover}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {c.pressed}; }}
QPushButton:focus, QToolButton:focus {{ border-color: {c.accent_button}; }}
QPushButton[role="primary"] {{ background: {c.primary}; border-color: {c.primary}; color: {c.accent}; font-weight: 650; }}
QPushButton[role="primary"]:hover {{ background: {c.primary_hover}; border-color: {c.primary_hover}; }}
QPushButton[role="primary"]:pressed {{ background: {c.primary_pressed}; border-color: {c.primary_pressed}; }}
QPushButton[role="primary"]:focus {{ border-color: {c.accent_button}; }}
QPushButton[role="danger"] {{ color: {c.error}; }}
QPushButton[role="danger"]:hover {{ background: {c.error_tint}; }}
QPushButton[role="danger"]:pressed {{ background: {c.error_tint}; border-color: {c.error}; }}
QPushButton[role="subtle"], QToolButton[role="toolbarButton"], QToolButton[role="sidebarToggle"] {{
    background: transparent; color: {c.muted}; border: 1px solid transparent;
}}
QToolButton[role="toolbarButton"], QToolButton[role="sidebarToggle"], QToolButton[role="icon"] {{ padding: {p(4)}px; }}
QPushButton[role="subtle"]:hover, QToolButton[role="toolbarButton"]:hover, QToolButton[role="sidebarToggle"]:hover {{
    color: {c.ink}; background: {c.hover};
}}
QPushButton[role="subtle"]:pressed, QToolButton[role="toolbarButton"]:pressed, QToolButton[role="sidebarToggle"]:pressed {{
    background: {c.pressed};
}}
QPushButton[role="subtle"]:focus, QToolButton[role="toolbarButton"]:focus, QToolButton[role="sidebarToggle"]:focus {{
    border-color: {c.accent_button};
}}
QPushButton:disabled, QToolButton:disabled, QPushButton[role="primary"]:disabled,
QPushButton[role="danger"]:disabled, QPushButton[role="subtle"]:disabled {{
    color: {c.disabled}; background: {c.field}; border-color: {c.separator};
}}
QPushButton[role="sidebarButton"] {{
    border: 1px solid transparent; border-radius: {p(8)}px; background: transparent; color: {c.muted};
    text-align: left; min-height: {p(23)}px; padding: {p(4)}px {p(9)}px;
}}
QPushButton[role="sidebarButton"][compact="true"] {{ text-align: center; padding-left: 0; padding-right: 0; }}
QPushButton[role="sidebarButton"]:hover {{ background: {c.hover}; color: {c.ink}; }}
QPushButton[role="sidebarButton"]:pressed {{ background: {c.pressed}; }}
QPushButton[role="sidebarButton"]:checked {{ background: {c.selection}; color: {c.accent}; font-weight: 650; }}
QPushButton[role="sidebarButton"]:checked:hover {{ background: {c.active_hover}; }}
QPushButton[role="sidebarButton"][animatedSidebar="true"],
QPushButton[role="sidebarButton"][animatedSidebar="true"]:hover,
QPushButton[role="sidebarButton"][animatedSidebar="true"]:pressed,
QPushButton[role="sidebarButton"][animatedSidebar="true"]:checked,
QPushButton[role="sidebarButton"][animatedSidebar="true"]:checked:hover {{ background: transparent; }}
QPushButton[role="sidebarButton"]:focus {{ border-color: {c.accent_button}; }}
QPushButton[role="sidebarButton"]:disabled {{ color: {c.disabled}; background: transparent; border: none; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background: {c.field}; border: 1px solid {c.border}; border-radius: {radius}px;
    min-height: {p(20)}px; padding: {p(5)}px {p(8)}px; color: {c.ink};
    selection-color: {c.ink}; selection-background-color: {c.selection};
}}
QComboBox {{ padding-right: {p(27)}px; }}
QComboBox::drop-down {{
    subcontrol-origin: border; subcontrol-position: center right; width: {p(24)}px; border: none;
}}
QComboBox::down-arrow {{ width: {p(11)}px; height: {p(11)}px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus, QTextEdit:focus, QAbstractItemView:focus {{ border-color: {c.accent_button}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QPlainTextEdit:disabled, QTextEdit:disabled {{ background: {c.field}; color: {c.disabled}; }}
QComboBox QAbstractItemView {{ background: {c.popup}; padding: {p(4)}px; }}
QCheckBox, QRadioButton {{ spacing: {p(6)}px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: {p(15)}px; height: {p(15)}px; }}
QCheckBox[role="fileSettingSwitch"]::indicator {{
    width: {p(30)}px; height: {p(17)}px; border: none; background: transparent; image: none;
}}
QCheckBox:focus, QRadioButton:focus {{ color: {c.accent}; }}
QAbstractItemView {{
    border: 1px solid {c.separator}; border-radius: {radius}px; background: {c.workspace};
    alternate-background-color: {c.field}; color: {c.ink}; selection-color: {c.ink};
    selection-background-color: {c.selection}; gridline-color: {c.separator};
}}
QAbstractItemView::item {{ padding: {p(4)}px {p(5)}px; }}
QAbstractItemView::item:hover:!selected {{ background: {c.hover}; }}
QHeaderView {{ background: {c.field}; color: {c.muted}; }}
QHeaderView::section {{
    background: {c.field}; color: {c.muted}; padding: {p(6)}px {p(7)}px;
    border: none; border-bottom: 1px solid {c.separator}; font-weight: 600;
}}
QMenu {{ background: {c.popup}; color: {c.ink}; padding: {p(5)}px; border: 1px solid {c.border}; border-radius: {radius}px; }}
QMenu[glassPopup="true"] {{ background: transparent; border: none; padding: {p(9)}px; }}
QMenu::item {{ padding: {p(5)}px {p(23)}px {p(5)}px {p(11)}px; border-radius: {p(6)}px; }}
QMenu::item:selected {{ background: {c.selection}; }}
QMenu::item:disabled {{ color: {c.disabled}; }}
QMenu::separator {{ height: 1px; background: {c.separator}; margin: {p(3)}px {p(5)}px; }}
QToolTip {{ background: {c.popup}; color: {c.ink}; border: 1px solid {c.border}; padding: {p(5)}px; }}
QProgressBar {{
    color: {c.ink}; background: {c.progress_track}; border: 1px solid {c.separator}; border-radius: {p(6)}px;
    text-align: center; min-height: {p(12)}px;
}}
QProgressBar::chunk {{ background: {c.accent_button}; border-radius: {p(5)}px; }}
QTabWidget::pane {{ background: {c.card}; border: 1px solid {c.separator}; border-radius: {radius}px; }}
QTabBar::tab {{
    padding: {p(7)}px {p(11)}px; min-height: {p(16)}px; color: {c.muted}; background: transparent;
    border: none; border-bottom: 2px solid transparent;
}}
QTabBar::tab:hover {{ background: {c.hover}; }}
QTabBar::tab:selected {{ color: {c.accent}; border-bottom: 2px solid {c.accent_button}; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:hover {{ background: {c.hover}; }}
QSplitter::handle:horizontal {{ width: {p(7)}px; }}
QSplitter::handle:vertical {{ height: {p(7)}px; }}
QSplitter#shellSplit::handle:disabled {{ background: transparent; }}
QWidget[role="workspaceSection"] {{ background: {c.workspace}; border-radius: {p(9)}px; }}
QFrame[role="workspaceDivider"] {{ background: {c.separator}; border: none; }}
QScrollBar:vertical {{ background: transparent; width: {p(11)}px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: {p(11)}px; margin: 0; }}
QScrollBar::handle {{ min-height: {p(23)}px; min-width: {p(23)}px; background: {c.border}; border-radius: {p(5)}px; }}
QScrollBar::handle:hover {{ background: {c.disabled}; }}
QScrollBar::sub-line, QScrollBar::add-line {{ border: none; width: 0; height: 0; }}
QScrollBar::sub-page, QScrollBar::add-page {{ background: transparent; }}
QScrollArea[role="pageScroll"], QScrollArea[role="pageScroll"] > QWidget > QWidget,
QScrollArea#sidebarScroll, QScrollArea#sidebarScroll > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollArea#sidebarScroll > QWidget#qt_scrollarea_viewport,
QScrollArea[role="pageScroll"] > QWidget#qt_scrollarea_viewport {{ background: transparent; }}
QFrame#workbenchStatus {{ border-top: 1px solid {c.separator}; }}
'''
