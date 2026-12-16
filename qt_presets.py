"""Edit and apply portable download presets without modifying accepted queue items."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
                               QVBoxLayout, QWidget)

from download_presets import BUILTINS, QUALITIES, SWITCHES, custom_presets, valid_name
from localization import tr
from qt_collection import button, label
from qt_settings import OUTPUT_PROFILES, _FileSettingSwitch


class PresetsPage(QWidget):
    def __init__(self, shell):
        super().__init__()
        self.shell, self.config = shell, shell.config
        self.custom = custom_presets(self.config.get('download_presets'))
        layout = QVBoxLayout(self)
        px = shell.metrics.px
        layout.setContentsMargins(0, px(10), 0, 0)
        layout.setSpacing(px(12))
        top = QHBoxLayout()
        self.choice = QComboBox()
        self.choice.setAccessibleName(tr('下载方案'))
        self.choice.currentIndexChanged.connect(self.load)
        self.delete_button = button(tr('删除方案'), self.delete)
        top.addWidget(self.choice, 1)
        top.addWidget(self.delete_button)
        layout.addLayout(top)
        self.quality, self.profile = QComboBox(), QComboBox()
        for key in QUALITIES:
            self.quality.addItem(tr('最高可用画质') if key == 'best' else key + 'p', key)
        for key, title in OUTPUT_PROFILES.items():
            self.profile.addItem(tr(title), key)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.addRow(tr('默认画质'), self.quality)
        form.addRow(tr('输出方式'), self.profile)
        layout.addLayout(form)
        self.switches = {}
        for key, title in zip(SWITCHES, (tr('同时保存视频封面'), tr('保存视频元数据'), tr('每个视频创建独立文件夹'))):
            self.switches[key] = _FileSettingSwitch(title, shell)
            layout.addWidget(self.switches[key])
        line = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText(tr('自定义方案名称'))
        self.name.setMaxLength(40)
        line.addWidget(self.name, 1)
        self.save_button = button(tr('保存方案'), self.save)
        line.addWidget(self.save_button)
        layout.addLayout(line)
        layout.addWidget(label(tr('应用后更新新任务和未手动选画质的待下载视频。已提交的队列任务保留原设置。')))
        self.note = label()
        layout.addWidget(self.note)
        layout.addStretch()
        self.apply_button = button(tr('应用方案'), self.apply, 'primary')
        layout.addWidget(self.apply_button, 0, Qt.AlignmentFlag.AlignRight)
        self.populate()

    def populate(self, select=None):
        with QSignalBlocker(self.choice):
            self.choice.clear()
            self.choice.addItem(tr('当前设置'), '')
            for key in BUILTINS:
                self.choice.addItem(tr(key), key)
            for key in self.custom:
                self.choice.addItem(key, key)
            self.choice.setCurrentIndex(self.choice.findData(select) if select else 0)
        self.load()

    def load(self, *_):
        key = self.choice.currentData()
        values = BUILTINS.get(key) or self.custom.get(key) or self.config
        self.quality.setCurrentIndex(self.quality.findData(values.get('default_quality', '1080')))
        self.profile.setCurrentIndex(self.profile.findData(values.get('output_profile', 'editing')))
        for field, control in self.switches.items():
            control.setChecked(values.get(field, field != 'create_video_folder'))
        self.delete_button.setEnabled(key in self.custom)
        self.name.setText(key if key in self.custom else '')
        self.note.clear()

    def values(self):
        return {'default_quality': self.quality.currentData(), 'output_profile': self.profile.currentData(),
                **{key: widget.isChecked() for key, widget in self.switches.items()}}

    def write(self, updates):
        before = self.config.copy()
        self.config.update(updates)
        if self.shell.save_preferences():
            return True
        self.config.clear()
        self.config.update(before)
        self.note.setText(tr('设置保存失败。请检查配置目录的写入权限。'))
        return False

    def confirm(self, text):
        return QMessageBox.question(self, tr('下载方案'), text, QMessageBox.StandardButton.Yes |
                                    QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def save(self):
        name = self.name.text().strip()
        if not valid_name(name) or name in [tr(k) for k in BUILTINS] + [tr('当前设置')]:
            self.note.setText(tr('请输入与内置方案不同的名称。'))
            return
        if name in self.custom and not self.confirm(tr('要覆盖这个自定义方案吗？')):
            return
        presets = {**self.custom, name: self.values()}
        if self.write({'download_presets': presets}):
            self.custom = presets
            self.populate(name)
            self.note.setText(tr('方案已保存。点击“应用方案”即可使用。'))

    def delete(self):
        key = self.choice.currentData()
        if key not in self.custom or not self.confirm(tr('删除此方案？当前下载设置会保留。')):
            return
        presets = {k: v for k, v in self.custom.items() if k != key}
        if self.write({'download_presets': presets}):
            self.custom = presets
            self.populate()

    def apply(self):
        values = self.values()
        cap = values['default_quality']
        if cap != 'best' and int(cap) < self.config.get('minimum_quality', 0):
            self.note.setText(tr('方案画质低于最低要求，请先调整“命名与画质”。'))
            return
        if not self.write(values):
            return
        page = self.shell.settings_page
        page.output_profile.setCurrentIndex(page.output_profile.findData(values['output_profile']))
        for name in SWITCHES:
            widget = getattr(page, name)
            with QSignalBlocker(widget):
                widget.setChecked(values[name])
        flow = self.shell.workflow
        for key, item in flow.items.items():
            if key not in flow.downloads and item.get('preview') and not item.get('manual_quality'):
                item['quality'] = flow.default_quality(item['preview'])
        flow.changed.emit()
        self.note.setText(tr('已应用下载方案。'))
        self.shell.set_status(self.note.text())
