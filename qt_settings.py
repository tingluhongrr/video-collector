"""Workbench settings for appearance, downloads, station login and updates."""
from __future__ import annotations

import copy
import os
import threading
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSizePolicy, QSpinBox,
    QStyle, QStyleOptionButton, QTabBar, QVBoxLayout, QWidget,
)

from collector import DEFAULT_OUTPUT, local_download_date
from download_plan import (FIELDS, FLOORS, POLICIES, PRESETS, estimate, preferences as plan_preferences,
                           render_name, validate_template)
from cookie_validation import CookieValidationError
from qt_appearance import DENSITIES, GLASS_MODES, MOTION_MODES, THEME_MODES
from qt_window_state import MINIMUM_WINDOW_SIZE, WINDOW_PRESETS
from site_config import (
    BROWSERS, SITES, BrowserCookieError, appearance_preferences, directory_preference,
    download_file_preferences, import_cookies, read_browser_cookies,
)


WINDOW_NAMES = {'small': '小窗口', 'standard': '标准窗口', 'large': '大窗口',
                'extra_large': '超大窗口', 'fit': '当前屏幕适配', 'custom': '自定义'}
OUTPUT_PROFILES = {'editing': '剪辑兼容（H.264 + AAC）', 'original': '保留原编码（无损优先）'}
HARDWARE_ENCODERS = {'auto': '自动使用显卡，失败回退 CPU', 'cpu': '仅使用 CPU'}


class _FileSettingSwitch(QCheckBox):
    """Keep the native checkbox behavior and draw an on/off switch indicator."""

    def __init__(self, text, shell):
        super().__init__(text)
        self.shell = shell
        self.setProperty('role', 'fileSettingSwitch')
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        indicator = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        track = QRectF(indicator).adjusted(.5, .5, -.5, -.5)
        radius = track.height() / 2
        checked = self.isChecked()
        colors = self.shell.metrics.colors

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(colors.accent_button if checked or self.hasFocus() else colors.border))
        painter.setBrush(QColor(colors.accent_button if checked else colors.progress_track))
        painter.drawRoundedRect(track, radius, radius)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#ffffff' if checked else colors.workspace))
        thumb_x = track.right() - radius if checked else track.left() + radius
        thumb_radius = max(1, radius * .71)
        painter.drawEllipse(QPointF(thumb_x, track.center().y()), thumb_radius, thumb_radius)


class QtSettings(QWidget):
    _cookie_result = Signal(str, object, str)
    _migration_result = Signal(object, str)
    file_preferences_changed = Signal()
    plan_changed = Signal()
    general_changed = Signal(str, bool)
    migration_busy_changed = Signal()

    def __init__(self, shell, *, root_dir, output_changed, check_updates, update_reason=lambda: '',
                 path_manager=None, change_paths=None, migrate_paths=None, migration_finished=None):
        super().__init__()
        self.shell = shell
        self.root_dir = Path(root_dir)
        self.output_changed = output_changed
        self.check_updates = check_updates
        self.update_reason = update_reason
        self.path_manager = path_manager
        self.change_paths = change_paths
        self.migrate_paths = migrate_paths
        self.migration_finished = migration_finished
        self._cookie_busy = False
        self._migration_busy = False
        self._layout_metrics = []
        self._worker = None
        self._migration_worker = None
        self._cookie_buttons = []
        self._directory_mutations = []
        self._sites = {}
        self._site_sections = []
        self._pages = {}
        self._cookie_result.connect(self._finish_cookie)
        self._migration_result.connect(self._finish_migration)

        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self._layout_metrics.append((self.outer, 10, 0))
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setAccessibleName('设置分类')
        self.outer.addWidget(self.tabs)
        for key, title, build in (
            ('general', '常规', self._build_general), ('download', '下载', self._build_download),
            ('plan', '命名与画质', self._build_plan),
            ('appearance', '外观', self._build_appearance), ('window', '窗口', self._build_window),
            ('sites', '站点', self._build_sites), ('updates', '组件更新', self._build_updates),
        ):
            index = self.tabs.addTab(title)
            self.tabs.setTabData(index, key)
            panel = QWidget()
            layout = self._column(panel, spacing=10)
            build(layout)
            self._pages[key] = panel
            self.outer.addWidget(panel)
            panel.hide()
        self.save_button = self._button('保存设置', self.save, 'primary')
        self.cookie_note = self._label('')
        self.cookie_note.hide()
        self.outer.addWidget(self.cookie_note)
        self.outer.addWidget(self.save_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.outer.addStretch(1)
        self.tabs.currentChanged.connect(self._select_tab)
        self._select_tab(0)
        self.shell.appearance_changed.connect(self.update_appearance)
        self.update_appearance()
        self.update_actions()

    def select_category(self, key):
        for index in range(self.tabs.count()):
            if self.tabs.tabData(index) == key:
                self.tabs.setCurrentIndex(index)
                return True
        return False

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_directories()
        if self.tabs.tabData(self.tabs.currentIndex()) == 'plan':
            self._preview_name()

    def _select_tab(self, index):
        category = self.tabs.tabData(index)
        for key, panel in self._pages.items():
            panel.setVisible(key == category)
        self.save_button.setVisible(category not in ('general', 'appearance', 'window'))
        self.cookie_note.setVisible(category == 'sites' and bool(self.cookie_note.text()))
        if category == 'download':
            if self.path_manager is not None:
                self.refresh_directories()
            elif not self.output.isModified():
                selected = self.shell.config.get('output_directory', '')
                if self.output.text() != selected:
                    self.output.setText(selected)
        if category == 'general':
            self._sync_notifications()
        if category == 'plan':
            self._preview_name()

    def _column(self, widget, *, spacing=8, margin=0):
        layout = QVBoxLayout(widget)
        self._layout_metrics.append((layout, spacing, margin))
        return layout

    def _card(self, parent, title, description=''):
        card = QFrame()
        card.setProperty('role', 'card')
        layout = self._column(card, spacing=9, margin=16)
        layout.addWidget(self._label(title, 'section'))
        if description:
            layout.addWidget(self._label(description))
        parent.addWidget(card)
        return layout

    def _form(self, parent):
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._layout_metrics.append((form, 8, 0))
        parent.addLayout(form)
        return form

    @staticmethod
    def _label(text, role='muted'):
        label = QLabel(text)
        label.setProperty('role', role)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _combo(options):
        combo = QComboBox()
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(5)
        for key, title in options.items():
            combo.addItem(title, key)
        combo.setToolTip(combo.currentText())
        combo.currentTextChanged.connect(combo.setToolTip)
        return combo

    @staticmethod
    def _button(text, callback, role=''):
        button = QPushButton(text)
        if role:
            button.setProperty('role', role)
        button.clicked.connect(callback)
        button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        return button

    @staticmethod
    def _set_choice(combo, key):
        pos = combo.findData(key)
        if pos >= 0:
            combo.setCurrentIndex(pos)

    @staticmethod
    def _spin(minimum, maximum, value, *, step=1, suffix=''):
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSingleStep(step)
        spin.setValue(value)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        return spin

    def _build_appearance(self, panel):
        theme = self._form(self._card(panel, '主题'))
        self.theme = self._combo(THEME_MODES)
        theme.addRow('主题模式', self.theme)
        display = self._card(panel, '界面显示', '密度调整控件间距。界面缩放可调整文字及控件大小。')
        form = self._form(display)
        self.density = self._combo(DENSITIES)
        self.scale = self._spin(80, 150, 100, step=5, suffix='%')
        form.addRow('界面密度', self.density)
        form.addRow('界面缩放', self.scale)
        effects = self._form(self._card(panel, '视觉效果'))
        self.material = self._combo(GLASS_MODES)
        self.material.setObjectName('materialPreference')
        effects.addRow('半透明材质', self.material)
        self.motion = self._combo(MOTION_MODES)
        self.motion.setObjectName('motionPreference')
        effects.addRow('界面动画', self.motion)
        panel.addWidget(self._button('恢复默认外观', self.reset_appearance), 0, Qt.AlignmentFlag.AlignLeft)
        for combo in (self.theme, self.density, self.material, self.motion):
            combo.currentIndexChanged.connect(self._appearance_selected)
        self.scale.valueChanged.connect(self._appearance_selected)

    def _build_window(self, panel):
        card = self._card(panel, '窗口尺寸', '首次启动使用 1200 × 800。以后恢复上次的尺寸、位置和最大化状态。')
        form = self._form(card)
        options = {key: f'{WINDOW_NAMES[key]} · {size[0]} × {size[1]}' if size else WINDOW_NAMES[key]
                   for key, size in WINDOW_PRESETS.items()}
        self.window_preset = self._combo(options)
        self._set_choice(self.window_preset, 'standard')
        form.addRow('快捷尺寸', self.window_preset)
        window = self.shell.config['window']
        minimum_width, minimum_height = MINIMUM_WINDOW_SIZE
        self.window_width = self._spin(minimum_width, 65535, window['width'])
        self.window_height = self._spin(minimum_height, 65535, window['height'])
        form.addRow('自定义宽度', self.window_width)
        form.addRow('自定义高度', self.window_height)
        card.addWidget(self._button('应用窗口尺寸', self._apply_window, 'primary'), 0, Qt.AlignmentFlag.AlignLeft)
        self.window_preset.currentIndexChanged.connect(self._sync_window_fields)
        self._sync_window_fields()

    def _build_download(self, panel):
        config = self.shell.config
        if self.path_manager is not None:
            self._build_directories(panel)
        else:
            self._build_legacy_directory(panel)

        card = self._card(panel, '下载文件管理', '更改会立即保存，并应用到新任务。')
        preferences = download_file_preferences(config)
        self.create_video_folder = _FileSettingSwitch('每个视频创建独立文件夹', self.shell)
        self.save_metadata = _FileSettingSwitch('保存视频元数据', self.shell)
        metadata_help = ('保存标题、作者等可用信息，统一放入数据目录的 metadata 文件夹。'
                         if self.path_manager is not None else
                         '保存标题、作者等可用信息。视频直接保存时，元数据集中放在 metadata 文件夹。')
        for key, control, help_text in (
            ('create_video_folder', self.create_video_folder,
             '开启后按日期和视频建文件夹。关闭后，视频直接保存到下载目录。'),
            ('save_metadata', self.save_metadata, metadata_help),
        ):
            control.setObjectName(key)
            control.setChecked(preferences[key])
            control.setToolTip(help_text)
            control.toggled.connect(
                lambda checked, key=key, control=control: self._save_file_preference(key, control, checked))
            card.addWidget(control)
            card.addWidget(self._label(help_text))

        card = self._card(panel, '下载方式', '多个视频依次下载。支持的 HTTP 文件可分段并发，设为 1 时使用普通下载。')
        form = self._form(card)
        self.segments = self._spin(1, 16, config['segment_workers'])
        form.addRow('并发分段数', self.segments)

        card = self._card(panel, '输出编码', '剪辑兼容模式优先使用 H.264 + AAC。处理 HDR 时可选择保留原编码。')
        form = self._form(card)
        self.output_profile = self._combo(OUTPUT_PROFILES)
        self._set_choice(self.output_profile, config['output_profile'])
        self.hardware = self._combo(HARDWARE_ENCODERS)
        self._set_choice(self.hardware, config['hardware_encoding'])
        form.addRow('输出方式', self.output_profile)
        form.addRow('转换加速', self.hardware)
        self.output_profile.currentIndexChanged.connect(self._sync_hardware)
        self._sync_hardware()

    def _build_plan(self, panel):
        values = plan_preferences(self.shell.config)
        card = self._card(panel, '文件命名', '保存设置后用于新任务。已有文件和续传任务保留原名。')
        form = self._form(card)
        self.name_preset = self._combo({**PRESETS, '': '自定义'})
        self.name_preset.setMinimumContentsLength(13)
        template = values['filename_template']
        self._set_choice(self.name_preset, template if template in PRESETS else '')
        form.addRow('命名方式', self.name_preset)
        self.name_template = QLineEdit(template)
        self.name_template.setAccessibleName('自定义文件名模板')
        self.name_template.setMaxLength(160)
        self.name_template.setPlaceholderText('例如 {author} - {title} [{quality}]')
        card.addWidget(self.name_template)
        self.field_hint = self._label('   '.join('{' + field + '} ' + title for field, title in FIELDS.items()))
        card.addWidget(self.field_hint)
        self.name_preview = self._label('')
        self.name_preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.name_preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card.addWidget(self.name_preview)
        self.name_preset.currentIndexChanged.connect(self._preview_name)
        self.name_template.textChanged.connect(self._preview_name)
        self.output_profile.currentIndexChanged.connect(self._preview_name)
        self._preview_name()
        card = self._card(panel, '最低画质', '横竖屏都按短边判断。手动设置的下载画质仍为上限。')
        form = self._form(card)
        self.minimum_quality = self._combo(FLOORS)
        self.quality_policy = self._combo(POLICIES)
        self.quality_policy.setMinimumContentsLength(20)
        self._set_choice(self.minimum_quality, values['minimum_quality'])
        self._set_choice(self.quality_policy, values['quality_policy'])
        form.addRow('最低要求', self.minimum_quality)
        form.addRow('画质不足或未知时', self.quality_policy)
        self.quality_policy.setEnabled(bool(self.minimum_quality.currentData()))
        self.minimum_quality.currentIndexChanged.connect(
            lambda: self.quality_policy.setEnabled(bool(self.minimum_quality.currentData())))
        card.addWidget(self._label('选择等待确认时，其余任务会继续下载。本批结束后，可在下载队列处理待确认的视频。'))

    def _template(self):
        return validate_template(self.name_preset.currentData() or self.name_template.text())

    def _preview_name(self, *_):
        custom = not self.name_preset.currentData()
        self.name_template.setVisible(custom)
        self.field_hint.setVisible(custom)
        collection = getattr(self.shell, 'collection', None)
        item = collection.selected_item() if collection else {}
        info = item.get('preview')
        if info:
            prefix = '所选预览'
            fmt = estimate(info, item.get('quality', 'best'), self.output_profile.currentData())
        else:
            prefix = '示例预览'
            info = {'title': '山城夜景', 'uploader': '光影手记', 'platform': 'bilibili', 'id': 'BV123'}
            fmt = {'width': 3840, 'height': 2160, 'fps': 60}
        try:
            name = render_name(self._template(), info, info.get('platform'), local_download_date(), fmt)
            self.name_preview.setText(f'{prefix}    {name}.mp4')
        except ValueError as exc:
            self.name_preview.setText(str(exc))

    def _build_legacy_directory(self, panel):
        card = self._card(panel, '保存位置', '留空使用系统视频文件夹下的 VideoCollector 目录。')
        row = QHBoxLayout()
        self._layout_metrics.append((row, 8, 0))
        self.output = QLineEdit(self.shell.config.get('output_directory', ''))
        self.output.setPlaceholderText(str(DEFAULT_OUTPUT))
        self.output.setAccessibleName('默认下载目录')
        row.addWidget(self.output, 1)
        row.addWidget(self._button('选择目录', self._browse_output))
        card.addLayout(row)

    def _build_directories(self, panel):
        card = self._card(panel, '保存位置', '在所选文件夹下，视频存入 Videos，程序数据存入同级的 VideoCollector_Data。')
        self.output = QLineEdit()
        self.output.setObjectName('storageParent')
        self.output.setReadOnly(True)
        self.output.setAccessibleName('保存位置')
        self.output.setPlaceholderText('沿用旧版保存位置')
        change = self._button('更改目录', self._choose_directory)
        row = QHBoxLayout()
        self._layout_metrics.append((row, 8, 0))
        row.addWidget(self.output, 1)
        row.addWidget(change)
        card.addLayout(row)

        self.legacy_directory_note = self._label('选择一个文件夹后，新任务会使用统一的保存位置。')
        card.addWidget(self.legacy_directory_note)
        self._directory_open_buttons = {
            'video_dir': self._button('打开视频目录', lambda: self._open_directory('video_dir')),
            'data_dir': self._button('打开数据目录', lambda: self._open_directory('data_dir')),
        }
        restore = self._button('恢复默认路径', lambda: self._apply_directory_changes(reset=True))
        migrate = self._button('导入旧目录管理数据', self._choose_legacy_directory)
        self._directory_mutations.extend((
            (change, self.change_paths, '选择一个文件夹，应用于新任务。'),
            (restore, self.change_paths, '使用系统下载文件夹。'),
            (migrate, self.migrate_paths, '将选定旧目录中的管理数据复制到当前数据目录。'),
        ))
        for buttons in (self._directory_open_buttons.values(), (restore, migrate)):
            actions = QHBoxLayout()
            self._layout_metrics.append((actions, 8, 0))
            for action in buttons:
                actions.addWidget(action)
            actions.addStretch(1)
            card.addLayout(actions)
        self.migration_note = self._label('')
        self.migration_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.migration_note.hide()
        card.addWidget(self.migration_note)
        self.refresh_directories()

    def refresh_directories(self):
        if self.path_manager is None:
            return
        paths = self.path_manager()
        parent = paths.storage_parent
        displayed = str(parent) if parent is not None else ''
        if self.output.text() != displayed:
            self.output.setText(displayed)
            self.output.setCursorPosition(0)
        self.output.setToolTip(f'视频：{paths.video_dir}\n程序数据：{paths.data_dir}')
        self.legacy_directory_note.setVisible(parent is None)
        for key, action in self._directory_open_buttons.items():
            action.setToolTip(str(getattr(paths, key)))

    def _build_general(self, panel):
        def switch(card, key, title, description):
            control = _FileSettingSwitch(title, self.shell)
            control.setObjectName(key)
            control.setChecked(self.shell.config.get(key, False))
            control.setAccessibleDescription(description)
            control.toggled.connect(lambda enabled: self._save_general(key, control, enabled))
            card.addWidget(control)
            card.addWidget(self._label(description))
            return control

        links = self._card(panel, '链接识别')
        self.clipboard_links = switch(links, 'clipboard_links', '识别剪贴板中的视频链接',
            '复制新链接后，工具栏会提示添加。点击后才联网解析，不会自动下载。')
        completion = self._card(panel, '下载完成后')
        self.notifications = switch(completion, 'completion_notifications', '显示完成提醒',
            '在 Windows 通知中显示本批次的处理结果。')
        self.tray_after_download = switch(completion, 'tray_after_download', '成功下载后最小化到系统托盘',
            '有失败任务时保留窗口。点击托盘图标可恢复窗口，右键可退出。')
        panel.addWidget(self._label('此页的更改会自动保存。'))

    def _save_general(self, key, control, enabled):
        config = self.shell.config
        previous = config.get(key, False)
        config[key] = enabled
        if not self.shell.save_preferences():
            config[key] = previous
            with QSignalBlocker(control):
                control.setChecked(previous)
            return
        self.general_changed.emit(key, enabled)
        self.shell.set_status('常规设置已保存。')

    def _build_sites(self, panel):
        picker = self._form(panel)
        self.site_picker = self._combo(SITES)
        picker.addRow('视频站点', self.site_picker)
        for site, title in SITES.items():
            section = QWidget()
            layout = self._column(section, spacing=10)
            self._build_site(layout, site, title)
            self._site_sections.append(section)
            panel.addWidget(section)
        self.site_picker.currentIndexChanged.connect(self._select_site)
        self._select_site(0)

    def _build_site(self, panel, site, title):
        profile = self.shell.config['sites'][site]
        values = {'cookies': QLineEdit(profile['cookies']), 'proxy': QLineEdit(profile['proxy']),
                  'browser_profile': QLineEdit(profile.get('browser_profile', ''))}
        self._sites[site] = values
        card = self._card(panel, 'Cookie 登录', f'Cookie 只用于访问 {title}。')
        self._form(card).addRow('Cookie 文件路径', values['cookies'])
        row = QHBoxLayout()
        self._layout_metrics.append((row, 8, 0))
        for text, action in (
            ('导入 cookies.txt', lambda: self._import_cookie(site)),
            ('停用 Cookie', lambda: self._disable_cookie(site)),
        ):
            row.addWidget(self._cookie_button(text, action))
        row.addStretch(1)
        card.addLayout(row)

        card = self._card(panel, '从浏览器读取', f'先在浏览器登录 {title}。建议读取前完全退出浏览器。')
        form = self._form(card)
        values['browser_profile'].setPlaceholderText('留空自动定位')
        form.addRow('浏览器配置目录', values['browser_profile'])
        row = QGridLayout()
        self._layout_metrics.append((row, 8, 0))
        for index, browser in enumerate(BROWSERS):
            row.addWidget(self._cookie_button(browser.title(), lambda b=browser: self._read_browser(site, b)), 0, index)
        card.addLayout(row)
        if site == 'youtube':
            values['cookie_auto_refresh'] = QCheckBox('登录失效时自动从浏览器刷新一次')
            values['cookie_auto_refresh'].setChecked(profile['cookie_auto_refresh'])
            values['cookie_browser'] = self._combo({browser: browser.title() for browser in BROWSERS})
            self._set_choice(values['cookie_browser'], profile['cookie_browser'])
            card.addWidget(values['cookie_auto_refresh'])
            form = self._form(card)
            form.addRow('自动刷新来源', values['cookie_browser'])
            card.addWidget(self._label('平台要求登录或验证时才会刷新。读取失败会保留已有 Cookie 文件。'))

        card = self._card(panel, '站点代理', '应用于该站点的视频与封面请求。留空使用系统网络设置。')
        values['proxy'].setPlaceholderText('http://127.0.0.1:7890')
        self._form(card).addRow('代理地址', values['proxy'])

    def _build_updates(self, panel):
        card = self._card(panel, 'yt-dlp 更新', '可手动检查组件更新，更新后重启应用。')
        self.update_proxy = QLineEdit(self.shell.config['update_proxy'])
        self.update_proxy.setPlaceholderText('留空使用系统网络设置')
        self._form(card).addRow('更新代理', self.update_proxy)
        self.update_button = self._button('检查并更新', self._check_for_updates)
        card.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignLeft)

    def update_appearance(self):
        metrics = self.shell.metrics
        for layout, spacing, margin in self._layout_metrics:
            gap, inset = metrics.px(spacing), metrics.px(margin) if margin else 0
            if isinstance(layout, QFormLayout):
                layout.setHorizontalSpacing(gap)
                layout.setVerticalSpacing(gap)
            else:
                layout.setSpacing(gap)
            layout.setContentsMargins(inset, inset, inset, inset)
        config = self.shell.config
        preferences = appearance_preferences(config.get('appearance'))
        for widget, value in ((self.theme, config['theme']), (self.density, preferences['density']),
                              (self.material, preferences['material']), (self.motion, preferences['motion'])):
            with QSignalBlocker(widget):
                self._set_choice(widget, value)
        with QSignalBlocker(self.scale):
            self.scale.setValue(preferences['scale'])

    def _appearance_selected(self, _=None):
        config = self.shell.config
        scale = 5 * ((self.scale.value() + 2) // 5)
        config['theme'] = self.theme.currentData()
        config['appearance'] = {
            'density': self.density.currentData(), 'scale': scale,
            'material': self.material.currentData(), 'motion': self.motion.currentData(),
        }
        self.shell.apply_appearance()
        if self.shell.save_preferences():
            self.shell.set_status('外观设置已保存。')

    def reset_appearance(self):
        self.shell.reset_appearance()
        self._set_choice(self.window_preset, 'standard')
        self.window_width.setValue(self.shell.config['window']['width'])
        self.window_height.setValue(self.shell.config['window']['height'])

    def _sync_window_fields(self, _=None):
        enabled = self.window_preset.currentData() == 'custom'
        for field in (self.window_width, self.window_height):
            field.setEnabled(enabled)
            field.setToolTip('输入窗口尺寸，应用时会根据屏幕可用区域调整。' if enabled else '选择自定义后可输入尺寸。')

    def _apply_window(self):
        key = self.window_preset.currentData()
        if key == 'custom':
            self.shell.apply_window_preset(key, self.window_width.value(), self.window_height.value())
        else:
            self.shell.apply_window_preset(key)

    def _sync_hardware(self, _=None):
        enabled = self.output_profile.currentData() == 'editing'
        self.hardware.setEnabled(enabled)
        self.hardware.setToolTip('剪辑兼容模式下可选择转换方式。' if not enabled else '显卡不可用时自动回退到 CPU。')

    def _sync_notifications(self):
        with QSignalBlocker(self.notifications):
            self.notifications.setChecked(self.shell.config['completion_notifications'])

    def _browse_output(self):
        selected = QFileDialog.getExistingDirectory(
            self, '选择默认下载目录', self.output.text() or str(DEFAULT_OUTPUT),
            options=QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog,
        )
        if selected:
            self.output.setText(str(Path(selected)))
            self.output.setModified(True)

    @property
    def migration_busy(self):
        return self._migration_busy

    def directory_busy_reason(self):
        if self._migration_busy:
            return '正在导入旧目录的管理数据。'
        if self._cookie_busy:
            return 'Cookie 读取结束后可用。'
        return self.update_reason()

    def _choose_directory(self):
        if self.directory_busy_reason() or self.change_paths is None:
            return
        paths = self.path_manager()
        selected = QFileDialog.getExistingDirectory(
            self, '选择保存位置', str(paths.storage_parent or paths.video_dir),
            options=QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog,
        )
        if selected:
            self._apply_directory_changes(parent=Path(selected))

    def _apply_directory_changes(self, **changes):
        if self.directory_busy_reason() or self.change_paths is None:
            return
        try:
            changed = self.change_paths(**changes)
        except (OSError, ValueError, RuntimeError) as exc:
            self.shell.set_status(f'无法应用目录设置。{exc}')
            return
        if changed:
            self.refresh_directories()

    def _open_directory(self, key):
        paths = self.path_manager()
        directory = getattr(paths, key)
        try:
            if not directory.is_dir():
                paths.ensure(install_dir=self.root_dir)
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                return
        except (OSError, ValueError) as exc:
            self.shell.set_status(f'无法打开文件夹。{exc}')
            return
        self.shell.set_status(f'无法打开文件夹 {directory}。请检查目录是否存在以及访问权限。')

    def _choose_legacy_directory(self):
        if self.directory_busy_reason() or self.migrate_paths is None:
            return
        paths = self.path_manager()
        selected = QFileDialog.getExistingDirectory(
            self, '选择旧版下载目录或程序目录', str(paths.video_dir.parent),
            options=QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog,
        )
        if not selected or self.directory_busy_reason():
            return
        source = Path(selected)
        answer = QMessageBox.question(
            self, '导入旧目录管理数据',
            f'来源\n{source}\n\n目标\n{paths.data_dir}\n\n'
            '复制旧版管理数据，保留原目录和已有视频。遇到冲突时保留目标文件并报告结果。继续导入？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or self.directory_busy_reason():
            return
        self._migration_busy = True
        self.migration_busy_changed.emit()
        self.update_actions()
        self._set_migration_note('正在导入旧目录的管理数据…')
        migrate = self.migrate_paths

        def worker():
            try:
                result = migrate(source)
            except Exception as exc:  # Deliver failures from the worker to the Qt thread.
                self._migration_result.emit(None, str(exc) or type(exc).__name__)
            else:
                self._migration_result.emit(result, '')

        self._migration_worker = threading.Thread(target=worker, name='directory-migration', daemon=True)
        self._migration_worker.start()

    def _set_migration_note(self, summary, details=()):
        self.migration_note.setText('\n'.join((summary, *details)))
        self.migration_note.show()
        self.shell.set_status(summary)

    def _finish_migration(self, result, error):
        self._migration_busy = False
        self.migration_busy_changed.emit()
        self.update_actions()
        if error:
            self._set_migration_note(f'导入未完成，旧目录文件已保留。{error}')
            return
        errors = list(result.errors)
        if self.migration_finished is not None:
            try:
                self.migration_finished(result)
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append(f'已复制的管理文件仍可使用，无法保存历史来源。{exc}')
        summary = (f'已复制 {result.copied} 项，已有相同内容 {result.unchanged} 项，'
                   f'新增归档记录 {result.archive_entries_added} 条。')
        details = errors[:3]
        if errors:
            summary += f'处理失败 {len(errors)} 项。'
        if result.conflicts:
            summary += f'同名冲突 {len(result.conflicts)} 项。'
            details.extend(result.conflicts[:3])
        self._set_migration_note(summary, details)

    def _save_file_preference(self, key, control, checked):
        config = self.shell.config
        previous = download_file_preferences(config)[key]
        config[key] = checked
        if not self.shell.save_preferences():
            config[key] = previous
            with QSignalBlocker(control):
                control.setChecked(previous)
            return
        self.file_preferences_changed.emit()
        self.shell.set_status('下载文件管理设置已保存。')

    def _select_site(self, selected):
        for index, section in enumerate(self._site_sections):
            section.setVisible(index == selected)

    def _cookie_button(self, text, callback):
        button = self._button(text, callback)
        self._cookie_buttons.append(button)
        return button

    def _cookie_directory(self):
        if self.path_manager is not None:
            return self.path_manager().cookies
        return self.root_dir / 'cookies'

    def _import_cookie(self, site):
        filename, _ = QFileDialog.getOpenFileName(
            self, '导入 Cookie 文件', '', 'Cookie 文本 (*.txt);;全部文件 (*)',
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if filename:
            directory = self._cookie_directory()
            self._start_cookie(site, lambda: import_cookies(filename, directory, site))

    def _disable_cookie(self, site):
        self._sites[site]['cookies'].clear()
        if site == 'youtube':
            self._sites[site]['cookie_auto_refresh'].setChecked(False)
        self._set_cookie_note(f'{SITES[site]} Cookie 已停用，保存设置后生效。')

    def _read_browser(self, site, browser):
        profile = self._sites[site]['browser_profile'].text().strip()
        directory = self._cookie_directory()

        def read():
            result = read_browser_cookies(browser, directory, site, profile or None)
            return {**result, 'browser': browser, 'browser_profile': profile}

        self._start_cookie(site, read)

    def _set_cookie_busy(self, busy):
        self._cookie_busy = busy
        self.update_actions()

    def update_actions(self):
        busy = ('正在导入旧目录的管理数据。' if self._migration_busy else
                'Cookie 读取结束后可用。' if self._cookie_busy else '')
        for button in (*self._cookie_buttons, self.save_button):
            button.setEnabled(not busy)
            button.setToolTip(busy or ('保存下载、站点和组件更新设置。' if button is self.save_button else ''))
        reason = busy or self.update_reason()
        self.update_button.setEnabled(not reason)
        self.update_button.setToolTip(reason or '检查 yt-dlp 组件的正式版本。')
        for button, handler, title in self._directory_mutations:
            unavailable = reason or ('' if handler is not None else '当前无法更改目录。')
            button.setEnabled(not unavailable)
            button.setToolTip(unavailable or title)

    def _set_cookie_note(self, message):
        self.cookie_note.setText(message)
        self.cookie_note.setVisible(self.tabs.tabData(self.tabs.currentIndex()) == 'sites')
        self.shell.set_status(message)

    def _start_cookie(self, site, operation):
        if self._migration_busy or self.workers_alive():
            return
        self._set_cookie_busy(True)
        self._set_cookie_note(f'正在读取 {SITES[site]} Cookie…')

        def worker():
            try:
                result, error = operation(), ''
            except (CookieValidationError, BrowserCookieError) as exc:
                result, error = None, str(exc)
            except PermissionError:
                result, error = None, '无法读取或保存 Cookie。请检查文件和保存目录的权限。'
            except Exception:
                result, error = None, 'Cookie 读取失败。请确认登录有效，或重新导出 Netscape 格式的 cookies.txt。'
            self._cookie_result.emit(site, result, error)

        self._worker = threading.Thread(target=worker, name='site-cookie', daemon=True)
        self._worker.start()

    def _finish_cookie(self, site, result, error):
        self._set_cookie_busy(False)
        if error:
            self._set_cookie_note(error)
            return
        values = self._sites[site]
        values['cookies'].setText(result['path'])
        if site == 'youtube' and result.get('browser'):
            self._set_choice(values['cookie_browser'], result['browser'])
            values['browser_profile'].setText(result['browser_profile'])
        self._set_cookie_note(f'{SITES[site]} 已读取 {result["count"]} 条有效 Cookie，保存设置后生效。')

    def workers_alive(self):
        return any(worker is not None and worker.is_alive() for worker in (self._worker, self._migration_worker))

    def _check_for_updates(self):
        if not self.update_reason() and self.save():
            self.check_updates()

    def save(self):
        if self._migration_busy or self.workers_alive():
            return False
        config = self.shell.config
        legacy = self.path_manager is None
        output = config.get('output_directory', '')
        if legacy and self.output.isModified():
            text = self.output.text().strip()
            output = directory_preference(text)
            if text and not output:
                self.select_category('download')
                self.output.setFocus()
                self.shell.set_status('目录格式无效。请检查路径，或通过“选择目录”指定。')
                return False
            try:
                output = str(Path(output).expanduser().resolve()) if output else ''
            except (OSError, RuntimeError, ValueError):
                self.shell.set_status('无法读取该目录路径，请选择有效的默认下载目录。')
                return False
        draft = copy.deepcopy(config)
        try:
            template = self._template()
        except ValueError as exc:
            self.select_category('plan')
            self.name_template.setFocus()
            self.shell.set_status(str(exc))
            return False
        draft.update(filename_template=template, minimum_quality=self.minimum_quality.currentData(),
                     quality_policy=self.quality_policy.currentData())
        for site, values in self._sites.items():
            draft['sites'][site].update({key: values[key].text().strip() for key in ('cookies', 'proxy')})
        youtube = self._sites['youtube']
        profile = draft['sites']['youtube']
        profile.update(cookie_auto_refresh=youtube['cookie_auto_refresh'].isChecked(),
                       cookie_browser=youtube['cookie_browser'].currentData(),
                       browser_profile=youtube['browser_profile'].text().strip())
        if profile['cookie_auto_refresh'] and not profile['cookies']:
            profile['cookies'] = str((self._cookie_directory() / 'youtube.cookies.txt').resolve())
        draft.update(update_proxy=self.update_proxy.text().strip(),
                     segment_workers=self.segments.value(), output_profile=self.output_profile.currentData(),
                     hardware_encoding=self.hardware.currentData())
        if legacy:
            draft['output_directory'] = output
            roots = draft['history_directories']
            known_roots = {os.path.normcase(root) for root in roots}
            for path in (config.get('output_directory', ''), output):
                if path and os.path.normcase(path) not in known_roots:
                    roots.append(path)
                    known_roots.add(os.path.normcase(path))
        previous = config.copy()
        config.update(draft)
        if not self.shell.save_preferences():
            config.update(previous)
            return False
        if legacy:
            if output != previous.get('output_directory'):
                self.output_changed(Path(output) if output else DEFAULT_OUTPUT)
            self.output.setText(output)
            self.output.setModified(False)
        self._sites['youtube']['cookies'].setText(profile['cookies'])
        self.cookie_note.hide()
        self.cookie_note.clear()
        self.plan_changed.emit()
        self.shell.set_status('设置已保存。')
        return True
