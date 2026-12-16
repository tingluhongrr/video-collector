"""Exercise the real Qt tools, isolated from saved preferences and public sites."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest

from cover_cache import CoverCache
from download_presets import BUILTINS, custom_presets
from media_tools import ExportCancelled
from qt_app import VideoWorkbench, create_application
from qt_media_tools import open_tools
from site_config import default_config, load_config
from test_live_queue import URLS, entry


def drop(widget, urls):
    mime = QMimeData()
    mime.setUrls(urls)
    args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter = QDragEnterEvent(QPoint(10, 10), *args)
    widget.dragEnterEvent(enter)
    if not enter.isAccepted():
        return False
    event = QDropEvent(QPointF(10, 10), *args)
    widget.dropEvent(event)
    return event.isAccepted()


class MediaUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        config = dict(default_config(), ui_language='zh-CN')
        self.w = VideoWorkbench(root_dir=self.root, config=config, startup=True,
                                cover_cache=CoverCache(self.root / '.cache' / 'covers'))
        self.flow = self.w.workflow
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.close)

    def wait(self, ready):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.app.processEvents()
            if ready():
                return
            QTest.qWait(10)
        self.fail('Worker did not finish')

    def close(self):
        if self.w.media_dialog:
            self.w.media_dialog.reject()
        self.w.history.cancel_refresh()
        self.flow.close()
        self.wait(self.w.workers_done)
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()

    def populate(self, count):
        for i in range(count):
            item = entry(i)
            item.pop('cover')
            item['preview']['qualities'].append({'height': 1080, 'width': 1920, 'label': '1080p'})
            item['quality'] = '1080'
            self.flow.items[str(i)] = item
        self.flow.changed.emit()
        self.app.processEvents()
        self.w.collection.table.selectAll()

    def test_floating_links_only_no_auto_download_and_real_percentage(self):
        ball = self.w.floating_ball
        self.assertFalse(ball.isVisible())
        self.w.settings_page.floating_ball.setChecked(True)
        self.assertTrue(ball.isVisible())
        self.assertTrue(load_config(self.w.config_path)['floating_ball'])
        self.assertIsNone(ball.percent())
        self.assertFalse(drop(ball, [QUrl.fromLocalFile(str(self.root / '1.mp4')), QUrl('https://example.test')]))
        with patch.object(self.flow, 'start_preview', return_value=['x']) as add:
            self.assertTrue(drop(ball, [QUrl(URLS[0]), QUrl(URLS[0]), QUrl('https://example.test')]))
            add.assert_called_once_with(URLS[0], automatic=True)
        self.assertFalse(self.flow.downloads)
        self.flow.downloads['0'] = dict(state='download_active', progress=dict(stage='downloading', downloaded=2, total=5))
        self.assertEqual(ball.percent(), 40)
        self.flow.downloads['0']['progress']['total'] = None
        self.assertIsNone(ball.percent())
        self.flow.downloads.clear()
        self.w.settings_page.floating_ball.setChecked(False)
        self.assertFalse(ball.isVisible())

    def test_preset_keeps_manual_quality_and_submitted_jobs(self):
        self.populate(3)
        self.flow.items['1']['manual_quality'] = True
        self.flow.downloads['2'] = dict(self.flow.items['2'], state='download_waiting', status='等待下载')
        self.w.settings_page.presets_button.click()
        panel = self.w.media_dialog.presets
        panel.choice.setCurrentIndex(panel.choice.findData('节省空间'))
        self.flow.config['minimum_quality'] = 1080
        panel.apply_button.click()
        self.assertIn('低于', panel.note.text())
        self.flow.config['minimum_quality'] = 0
        with patch.object(self.w, 'save_preferences', return_value=False):
            panel.apply_button.click()
            self.assertEqual(self.flow.config['default_quality'], '1080')
        panel.apply_button.click()
        self.assertEqual([item['quality'] for item in self.flow.items.values()], ['720', '1080', '1080'])
        self.assertEqual(self.flow.downloads['2']['quality'], '1080')
        self.assertFalse(self.w.settings_page.save_cover.isChecked())
        saved = load_config(self.w.config_path)
        self.assertEqual((saved['default_quality'], saved['output_profile'], saved['save_cover']), ('720', 'original', False))

    def test_custom_save_load_delete_and_discard_unknown_fields(self):
        panel = self.w.collection.open_tools('presets').presets
        panel.choice.setCurrentIndex(panel.choice.findData('剪辑素材'))
        panel.name.setText('我的素材')
        panel.save_button.click()
        profiles = load_config(self.w.config_path)['download_presets']
        self.assertEqual(profiles, {'我的素材': BUILTINS['剪辑素材']})
        self.assertEqual(custom_presets({'我的素材': dict(profiles['我的素材'], token='do-not-save'),
                                         'bad': {'default_quality': []}}), profiles)
        with patch.object(panel, 'confirm', return_value=False):
            panel.delete_button.click()
            self.assertEqual(panel.custom, profiles)
        with patch.object(panel, 'confirm', return_value=True):
            panel.delete_button.click()
            self.assertEqual(load_config(self.w.config_path)['download_presets'], {})

    def test_clip_validation_and_worker(self):
        self.populate(1)
        self.w.collection.tools_button.click()
        d = self.w.media_dialog
        self.assertEqual(d.mode, 'clip')
        d.start_time.setText('0:08')
        d.end_time.setText('31')
        with patch('qt_media_tools.download_clip', return_value=self.root / 'result.mp4') as export:
            d.run_button.click()
            self.assertFalse(d.busy)
            export.assert_not_called()
            d.end_time.setText('00:00:15')
            d.run_button.click()
            self.wait(lambda: not d.busy)
            self.assertEqual(export.call_args.args[3], (8, 15))
            self.assertEqual(d.table.item(0, 1).text(), 'result.mp4')
        self.assertFalse(self.flow.downloads)

    def test_batch_covers_continue_after_failure(self):
        self.populate(2)
        d = self.w.collection.open_tools()
        self.assertEqual(d.mode, 'covers')
        d.tabs.setCurrentIndex(0)
        self.assertFalse(d.run_button.isEnabled())
        d.tabs.setCurrentIndex(1)
        with patch('qt_media_tools.save_artwork', side_effect=[ValueError('bad'), self.root / 'ok.jpg']):
            d.run_button.click()
            self.wait(lambda: not d.busy)
        self.assertIn('失败', d.table.item(0, 1).text())
        self.assertEqual(d.table.item(1, 1).text(), 'ok.jpg')
        self.assertIn('已保存 1 项，失败 1 项', d.note.text())
        self.assertFalse(self.flow.downloads)

    def test_drop_local_files_cancel_and_close(self):
        d = open_tools(self.w, 'local')
        self.assertFalse(d.run_button.isEnabled())
        source = self.root / 'input.mkv'
        self.assertTrue(drop(d, [QUrl.fromLocalFile(str(p)) for p in [source, source, self.root / 'other.txt']]))
        self.assertEqual(d.sources, [source])

        def convert(path, settings, folder, stop, progress):
            stop.wait(4)
            raise ExportCancelled()

        with patch('qt_media_tools.convert_video', side_effect=convert):
            d.run_button.click()
            self.assertTrue(d.busy)
            self.assertFalse(drop(d, [QUrl.fromLocalFile(str(source))]))
            d.reject()
            self.wait(lambda: not d.busy)
        self.assertTrue(d.stop.is_set())
        self.assertIn('已停止', d.note.text())
        d.reject()
        self.assertIsNone(self.w.media_dialog)
