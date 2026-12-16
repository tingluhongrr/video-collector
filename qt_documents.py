"""Offline policy and user documentation from the installed or source tree."""
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)

from localization import LANGUAGES, language, tr

PROJECT_URL = 'https://github.com/tingluhongrr/video-collector'
DOCUMENTS = {
    'license': '许可协议', 'notice': '免责声明', 'privacy': '隐私说明',
    'guide': '使用指南', 'third-party': '第三方许可',
}
_ORIGINALS = {
    'license': 'LICENSE', 'notice': 'installer/免责声明.txt',
    'privacy': 'installer/隐私说明.txt', 'guide': 'installer/使用说明.txt',
}


def read_document(root, key, locale):
    """Never mix a different language into a missing document."""
    if key not in DOCUMENTS or locale not in LANGUAGES:
        raise ValueError('Unknown document or language')
    root = Path(root)
    path = root / 'documents' / locale / (key + '.txt')
    if not (root / 'documents').exists() and (root / 'installer').is_dir():
        if key == 'third-party':
            return '\n\n'.join((root / 'licenses' / name).read_text(encoding='utf-8-sig')
                              for name in ('Qt-NOTICE.txt', 'PROJECT-LEGACY-MIT.txt'))
        path = root / _ORIGINALS[key] if locale == 'zh-CN' else root / 'installer' / locale / (key + '.txt')
    return path.read_text(encoding='utf-8-sig')


def open_project(shell, *, releases=False):
    url = PROJECT_URL + ('/releases/latest' if releases else '')
    if not QDesktopServices.openUrl(QUrl(url)):
        shell.set_status(tr('无法打开浏览器。') + ' ' + url)


class DocumentDialog(QDialog):
    def __init__(self, parent, root):
        super().__init__(parent)
        self.root = root
        self.setWindowTitle(tr('文档与许可'))
        self.resize(parent.metrics.px(690), parent.metrics.px(510))
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.kind = QComboBox()
        for key, title in DOCUMENTS.items():
            self.kind.addItem(tr(title), key)
        row.addWidget(self.kind)
        self.locale = QComboBox()
        for key, title in LANGUAGES.items():
            self.locale.addItem(title, key)
        row.addWidget(self.locale)
        row.addStretch()
        self.original = QPushButton(tr('查看简体中文原文'))
        self.original.clicked.connect(lambda: self.locale.setCurrentIndex(self.locale.findData('zh-CN')))
        row.addWidget(self.original)
        layout.addLayout(row)
        self.content = QPlainTextEdit()
        self.content.setReadOnly(True)
        layout.addWidget(self.content, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.kind.currentIndexChanged.connect(self.load)
        self.locale.currentIndexChanged.connect(self.load)

    def display(self, key):
        self.kind.setCurrentIndex(self.kind.findData(key))
        self.locale.setCurrentIndex(self.locale.findData(language()))
        self.load()
        self.show()
        self.raise_()
        self.activateWindow()

    def load(self):
        locale = self.locale.currentData()
        self.original.setEnabled(locale != 'zh-CN')
        try:
            text = read_document(self.root, self.kind.currentData(), locale)
        except (OSError, UnicodeError):
            text = tr('未找到可读的文档。请完整解压便携包或重新安装。')
        self.content.setPlainText(text)
