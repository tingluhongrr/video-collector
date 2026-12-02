"""Exercise the actual Qt workbench entry, adaptive layouts and media flow."""
import copy
import ctypes
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenuBar
from yt_dlp import YoutubeDL

import collector
from cover_cache import CoverCache
from qt_app import VideoWorkbench, create_application
from site_config import DEFAULT_LAYOUT, default_config, load_config
from test_segmented_integration import TestServer

URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='video-workbench-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = default_config()
        self.config['appearance']['motion'] = 'reduced'
        self.config['completion_notifications'] = False
        self.config['output_directory'] = str(self.directory / 'downloads')
        self.window = VideoWorkbench(root_dir=self.directory, config=self.config,
                                     cover_cache=CoverCache(self.directory / 'covers'))
        self.addCleanup(self.close_workbench)
        self.window.show()
        self.application.processEvents()

    def close_workbench(self):
        self.window.history.cancel_refresh()
        self.window.workflow.close()
        self.until(self.window.workers_done)
        self.window.close()
        self.window.deleteLater()
        self.application.processEvents()

    def until(self, condition, seconds=18):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.application.processEvents()
            if condition():
                return
            QTest.qWait(15)
        self.fail('workbench condition timed out')

    def test_pages_appearance_geometry_and_preferences(self):
        original = self.window.size()
        for theme, density, scale in [('dark', 'spacious', 150), ('light', 'compact', 80),
                                      ('system', 'standard', 115)]:
            self.config['theme'] = theme
            self.config['appearance'].update(density=density, scale=scale)
            self.window.apply_appearance()
            self.assertEqual(self.window.size(), original)
            self.assertEqual(self.window.metrics.scale, scale)
            self.assertEqual(self.window.metrics.density, density)
            if theme == 'system':
                self.assertEqual(self.window.metrics.dark, self.application.styleHints().colorScheme() == Qt.ColorScheme.Dark)
            else:
                self.assertEqual(self.window.metrics.dark, theme == 'dark')
            for key in ('collect', 'queue', 'history', 'settings', 'about'):
                self.window.nav_buttons[key].click()
                self.application.processEvents()
                self.assertEqual(self.window.active_page, key)
                self.assertGreater(self.window.stack.currentWidget().viewport().height(), 100)
        for key in ('small', 'large', 'extra_large', 'fit', 'standard'):
            self.window.apply_window_preset(key)
            self.application.processEvents()
            self.assertTrue(self.window.screen().availableGeometry().contains(self.window.frameGeometry()))
        self.window.apply_window_preset('custom', 1000, 660)
        self.window.persist_window()
        saved = load_config(self.directory / 'settings.json')
        self.assertEqual(saved['theme'], 'system')
        self.assertEqual(saved['appearance']['scale'], 115)
        self.assertEqual(saved['window']['width'], self.window.width())
        self.window.showMaximized()
        self.application.processEvents()
        self.window.persist_window()
        self.assertTrue(load_config(self.directory / 'settings.json')['window']['maximized'])
        self.window.reset_appearance()
        self.application.processEvents()
        self.assertFalse(self.window.isMaximized())
        self.assertEqual(self.window.metrics.scale, 100)
        self.assertEqual(self.window.metrics.density, 'standard')
        self.assertEqual(load_config(self.directory / 'settings.json')['output_directory'], self.config['output_directory'])

    def test_file_management_applies_immediately_and_blocks_metadata_only_when_disabled(self):
        window = self.window
        settings = window.settings_page
        collection = window.collection
        workflow = window.workflow
        window.show_settings_category('download')
        self.assertTrue(settings.create_video_folder.isVisible())
        self.assertTrue(settings.save_metadata.isVisible())
        self.assertFalse(settings.create_video_folder.isChecked())
        self.assertTrue(settings.save_metadata.isChecked())

        settings.output.setText(str(self.directory / '待保存目录'))
        settings.output.setModified(True)
        folder = settings.create_video_folder
        QTest.mouseClick(folder, Qt.MouseButton.LeftButton, pos=QPoint(10, folder.height() // 2))
        settings.save_metadata.setFocus()
        QTest.keyClick(settings.save_metadata, Qt.Key.Key_Space)
        saved = load_config(self.directory / 'settings.json')
        self.assertTrue(saved['create_video_folder'])
        self.assertFalse(saved['save_metadata'])
        self.assertEqual(saved['output_directory'], str(self.directory / 'downloads'))
        request = workflow.settings()
        self.assertTrue(request.create_video_folder)
        self.assertFalse(request.save_metadata)
        self.assertEqual(collection.mode.itemText(0), '仅视频')

        window.navigate('collect')
        workflow.items['file-test'] = {'url': URL, 'preview': {'url': URL, 'title': '测试视频'}}
        workflow.changed.emit()
        collection.table.selectRow(0)
        self.assertTrue(collection.download.isEnabled())
        collection.mode.setCurrentIndex(1)
        self.assertFalse(collection.download.isEnabled())
        self.assertIn('保存视频元数据', collection.download.toolTip())
        self.assertFalse(workflow.start_download(['file-test']))
        self.assertFalse(workflow.running)

        with patch.object(window, 'save_preferences', return_value=False):
            settings.save_metadata.click()
        self.assertFalse(settings.save_metadata.isChecked())
        self.assertFalse(workflow.settings().save_metadata)
        settings.save_metadata.click()
        self.assertTrue(load_config(self.directory / 'settings.json')['save_metadata'])
        self.assertTrue(collection.download.isEnabled())
        self.assertEqual(collection.mode.itemText(0), '视频 + 信息')

        settings.save_metadata.click()
        reopened = VideoWorkbench(root_dir=self.directory)
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.settings_page.create_video_folder.isChecked())
        self.assertFalse(reopened.settings_page.save_metadata.isChecked())
        self.assertEqual(reopened.collection.mode.currentText(), '仅视频')

    def test_sidebar_entry_points_and_persisted_layout(self):
        window, layout = self.window, self.config['layout']
        self.assertIsNone(window.findChild(QMenuBar))
        page = window.collection
        self.until(lambda: page.columns.sizes()[0] > 100 and window.shell_splitter.sizes()[0] > 100)
        original_buttons = tuple(window.nav_buttons.values())
        window.shell_splitter.moveSplitter(229, 1)
        expected_width = layout['sidebar_width']
        self.assertGreater(expected_width, 200)
        window.sidebar_toggle.click()
        self.assertTrue(layout['sidebar_collapsed'])
        self.assertEqual(window.sidebar.width(), window.metrics.px(64))
        self.assertTrue(all(not button.text() and button.toolTip() for button in original_buttons))
        window.nav_buttons['about'].click()
        self.assertTrue(window.nav_buttons['about'].isChecked())
        self.assertEqual(window.active_page, 'about')
        window.sidebar_toggle.click()
        self.assertFalse(layout['sidebar_collapsed'])
        self.assertEqual(window.sidebar.width(), expected_width)
        window.nav_buttons['collect'].click()
        window.activateWindow()
        page.links.setFocus()
        self.application.processEvents()
        QTest.keyClick(page.links, Qt.Key.Key_S,
                       Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertTrue(layout['sidebar_collapsed'])
        self.assertEqual(tuple(window.nav_buttons.values()), original_buttons)
        window.sidebar_toggle.click()

        QTest.qWait(70)
        page.columns.moveSplitter(round(page.columns.width() * .58), 1)
        page.preview_split.moveSplitter(180, 1)
        page.vertical_split.moveSplitter(page.vertical_split.height() - 142, 1)
        expanded = dict(layout)
        self.assertNotEqual(expanded['workspace_left_percent'], DEFAULT_LAYOUT['workspace_left_percent'])
        self.assertNotEqual(expanded['preview_height'], DEFAULT_LAYOUT['preview_height'])
        window.download_strip.toggle.click()
        self.assertTrue(layout['progress_collapsed'])
        self.assertFalse(window.download_strip.scroll.isVisible())
        self.assertEqual(layout['progress_height'], expanded['progress_height'])
        window.sidebar_toggle.click()
        page.persist_layout()
        saved = load_config(self.directory / 'settings.json')
        self.assertEqual(saved['layout'], layout)
        reopened = VideoWorkbench(root_dir=self.directory, cover_cache=CoverCache(self.directory / 'reopen-covers'))
        self.addCleanup(reopened.close)
        reopened.show()
        QTest.qWait(150)
        self.assertEqual(reopened.config['layout'], layout)
        self.assertEqual(reopened.sidebar.width(), reopened.metrics.px(64))
        self.assertFalse(reopened.download_strip.scroll.isVisible())
        reopened.download_strip.toggle.click()
        self.assertTrue(reopened.download_strip.scroll.isVisible())
        reopened.reset_appearance()
        self.assertEqual(reopened.config['layout'], DEFAULT_LAYOUT)
        self.assertEqual(reopened.config['output_directory'], self.config['output_directory'])

    def test_existing_navigation_and_preview_playback_routes(self):
        window = self.window
        window.nav_buttons['sites'].click()
        self.assertEqual(window.active_page, 'settings')
        self.assertEqual(window.settings_page.tabs.tabData(window.settings_page.tabs.currentIndex()), 'sites')
        window.nav_buttons['updates'].click()
        self.assertEqual(window.settings_page.tabs.tabData(window.settings_page.tabs.currentIndex()), 'updates')
        window.nav_buttons['logs'].click()
        self.assertTrue(window._logs_dialog.isVisible())
        window._logs_dialog.close()
        window.theme_actions['dark'].trigger()
        self.assertTrue(window.metrics.dark)
        window.navigate('collect')
        item = {'url': URL, 'preview': {'url': URL, 'title': 'Routing example', 'qualities': []}}
        window.workflow.items['preview'] = item
        window.workflow.changed.emit()
        self.until(lambda: window.collection.table.rowCount() == 1)
        window.collection.table.selectRow(0)
        self.until(window.collection.open_source.isEnabled)
        with patch('qt_collection.QDesktopServices.openUrl', return_value=True) as launch:
            window.collection.open_source.click()
        self.assertEqual(launch.call_args.args[0].toString(), URL)
        self.assertFalse(window.collection.play_file.isEnabled())
        path = self.directory / 'example.mp4'
        path.write_bytes(b'file routing fixture')
        item['download_result'] = {'status': 'downloaded', 'files': [str(path)]}
        window.workflow.changed.emit()
        with patch('qt_collection.os.startfile') as launch_file:
            window.collection.play_file.click()
        launch_file.assert_called_once_with(str(path))
        self.assertEqual(window.transfer.table.rowCount(), 0)

    def test_automatic_import_cover_dedup_queue_and_actual_http(self):
        ffmpeg = collector.find_ffmpeg()
        self.assertIsNotNone(ffmpeg)
        fixture = self.directory / 'fixture.mp4'
        subprocess.run([ffmpeg, '-nostdin', '-loglevel', 'error', '-f', 'lavfi',
                        '-i', 'testsrc2=size=64x64:rate=5:duration=0.6', '-pix_fmt', 'yuv420p',
                        '-c:v', 'libx264', str(fixture)], check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        media = fixture.read_bytes()
        padding = 3 * 1024 * 1024
        server = TestServer(supports_range=True, delay=0.012)
        self.addCleanup(server.close)
        server.payload = media + padding.to_bytes(4, 'big') + b'free' + bytes(padding - 8)
        art = self.directory / 'cover.png'
        Image.new('RGB', (180, 102), '#356482').save(art)
        preview = {'url': URL, 'id': 'workbench-test', 'title': '真实回环传输样本', 'uploader': 'fixture',
                   'duration': 0.6, 'platform': 'youtube', 'thumbnail': 'https://example.test/cover.png',
                   'description': 'Test fixture', 'qualities': [{'label': '64p', 'height': 64}]}
        extracted = {'id': 'workbench-test', 'title': preview['title'], 'extractor_key': 'Youtube',
                     'extractor': 'youtube', 'formats': [{'format_id': 'b', 'url': server.url, 'ext': 'mp4',
                                                         'height': 64, 'vcodec': 'avc1', 'acodec': 'none'}]}

        # Only the remote extractor and thumbnail are fixtures. Local HTTP bytes, dispatch,
        # range/fallback logic, verification, persisted history and Qt presentation are real.
        def foreground_engine(url, settings, *, pause, stop, emit, progress_emit):
            with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(extracted)):
                return collector.collect(url, settings, emit=emit, stop=stop, progress_emit=progress_emit)

        snapshots = []
        workflow = self.window.workflow
        workflow.changed.connect(lambda: snapshots.append(dict(workflow.progress)) if workflow.progress else None)
        with patch('qt_workflow.preview_video', return_value=preview) as extract, \
                patch('qt_workflow.thumbnail_bytes', return_value=art.read_bytes()), \
                patch('qt_workflow.run_download', side_effect=foreground_engine):
            self.window.collection.links.setPlainText(URL + '\nhttps://youtu.be/BaW_jenozKc')
            self.until(lambda: workflow.items and next(iter(workflow.items.values())).get('cover'))
            self.assertEqual(extract.call_count, 1)
            self.assertEqual(self.window.collection.table.rowCount(), 1)
            self.assertIsNotNone(self.window.collection.cover.pixmap())
            self.assertEqual(self.window.transfer.table.rowCount(), 0)
            self.assertEqual(self.window.download_strip.heading.text(), '暂无下载任务')
            self.window.collection.download.click()
            self.assertEqual(self.window.active_page, 'collect')
            self.assertEqual(self.window.transfer.table.rowCount(), 1)
            self.assertNotEqual(self.window.download_strip.heading.text(), '暂无下载任务')
            self.until(lambda: not workflow.running)
        row = next(iter(workflow.items.values()))['download_result']
        self.assertEqual(row['status'], 'downloaded', row)
        self.assertGreaterEqual(server.max_active, 2)
        self.assertEqual(Path(row['files'][0]).read_bytes(), server.payload)
        self.assertTrue(any(event.get('collector_transfer_mode') == 'segmented' for event in snapshots))
        self.assertIn('100%', self.window.transfer.table.item(0, 2).text())
        self.window.navigate('history')
        self.until(lambda: not self.window.history.workers_alive())
        self.assertTrue(Path(row['report_path']).is_file() if 'report_path' in row
                        else list((self.directory / 'downloads' / 'reports').glob('*.json')))

    @unittest.skipUnless(os.name == 'nt', 'Windows display diagnostic')
    def test_native_dpi_with_manifest_context(self):
        hwnd = int(self.window.winId())
        get_dpi = ctypes.windll.user32.GetDpiForWindow
        get_dpi.argtypes = [ctypes.c_void_p]
        get_dpi.restype = ctypes.c_uint
        dpi = get_dpi(hwnd)
        self.assertGreaterEqual(dpi, 96)
        self.assertAlmostEqual(self.window.devicePixelRatioF(), dpi / 96, places=2)
