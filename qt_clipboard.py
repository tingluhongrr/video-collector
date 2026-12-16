"""Offer newly copied video links without storing unrelated clipboard text."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from collector import parse_inputs
from qt_collection import button
from localization import tr


class ClipboardOffer(QWidget):
    def __init__(self, shell, workflow):
        super().__init__(shell.toolbar)
        self.shell, self.workflow = shell, workflow
        self.urls = ()
        self._listening = False
        self._read_timer = QTimer(self, singleShot=True, interval=150)
        self._read_timer.timeout.connect(self._read)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.add = button('', self.accept, 'primary')
        self.dismiss = button('×', self.clear, 'subtle')
        self.dismiss.setToolTip(tr('忽略本次剪贴板链接'))
        self.dismiss.setAccessibleName(self.dismiss.toolTip())
        layout.addWidget(self.add)
        layout.addWidget(self.dismiss)
        shell.toolbar_layout.insertWidget(1, self)
        self.hide()
        workflow.changed.connect(self.refresh)
        self.listen(shell.config.get('clipboard_links', False))

    def listen(self, enabled):
        if self._listening == enabled:
            return
        self._listening = enabled
        clipboard = QApplication.clipboard()
        if enabled:
            clipboard.dataChanged.connect(self._schedule)
        else:
            clipboard.dataChanged.disconnect(self._schedule)
            self.clear()

    def _schedule(self):
        self.clear()
        self._read_timer.start()

    def _read(self):
        if not self._listening:
            return
        data = QApplication.clipboard().mimeData()
        if data is not None and data.hasText():
            self.offer(data.text())

    def offer(self, text):
        self.clear()
        if not self._listening or len(text) > 65536:
            return
        urls, _ = parse_inputs(text)
        self.urls = tuple(urls)
        self.refresh()

    def refresh(self):
        if not self.urls:
            return
        known = {url for item in self.workflow.items.values()
                 for url in (item.get('url'), (item.get('preview') or {}).get('url'))}
        self.urls = tuple(url for url in self.urls if url not in known)
        if not self.urls:
            self.clear()
            return
        self.add.setText(tr('添加剪贴板链接 ({0})').format(len(self.urls)))
        self.add.setEnabled(self.workflow.can_preview)
        self.add.setToolTip(tr('添加到视频采集并解析') if self.add.isEnabled() else tr('当前操作结束后可添加'))
        self.show()

    def accept(self):
        if not self.urls or not self.workflow.can_preview:
            return
        text = '\n'.join(self.urls)
        self.clear()
        self.shell.navigate('collect')
        self.workflow.start_preview(text, automatic=True)

    def clear(self):
        self._read_timer.stop()
        self.urls = ()
        self.hide()
