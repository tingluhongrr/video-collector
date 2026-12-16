"""Regression coverage for persisted Qt settings and non-destructive history actions."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QMessageBox

from download_history import find_download, load_history
from qt_app import create_application
from qt_history import QtHistory
from qt_settings import QtSettings
from qt_shell import WorkbenchShell
from site_config import DEFAULT_APPEARANCE, DEFAULT_WINDOW, default_config, load_config, save_config


URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class ConfigMigrationTests(unittest.TestCase):
    def test_legacy_preferences_survive_a_malformed_category(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.json'
            save_config(target, {'sites': [], 'theme': 'system', 'appearance': {'density': 'spacious', 'scale': 115},
                                 'window': {'x': -230, 'y': 80, 'width': 1400, 'height': 810, 'maximized': True},
                                 'output_directory': str(Path(directory) / 'old downloads'), 'segment_workers': 12})
            loaded = load_config(target)
            self.assertEqual(loaded['theme'], 'system')
            self.assertEqual(loaded['appearance'], {**DEFAULT_APPEARANCE, 'density': 'spacious', 'scale': 115})
            self.assertEqual(loaded['window'], {'x': -230, 'y': 80, 'width': 1400, 'height': 810, 'maximized': True})
            self.assertEqual(loaded['output_directory'], str(Path(directory) / 'old downloads'))
            self.assertEqual(loaded['segment_workers'], 12)
            self.assertEqual(loaded['sites'], default_config()['sites'])

    def test_invalid_appearance_and_window_are_reset_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.json'
            save_config(target, {'theme': 'dark', 'appearance': {'density': 'unknown', 'scale': 119, 'motion': False, 'material': []},
                                 'window': {'x': False, 'width': 0, 'height': 900000, 'maximized': 'yes'}})
            loaded = load_config(target)
            self.assertEqual(loaded['theme'], 'dark')
            self.assertEqual(loaded['appearance'], DEFAULT_APPEARANCE)
            self.assertEqual(loaded['window'], DEFAULT_WINDOW)
            target.write_text('{', encoding='utf-8')
            self.assertEqual(load_config(target), default_config())


class QtPreferencesHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config_path = self.root / 'settings.json'
        self.config = default_config()
        self.shell = WorkbenchShell(self.config, self._save)
        self.addCleanup(self.shell.deleteLater)
        self.addCleanup(self.shell.close)

    def _save(self):
        save_config(self.config_path, self.config)
        return True

    def _until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.application.processEvents()
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_appearance_applies_and_reset_preserves_download_preferences(self):
        output_changed, check_updates = Mock(), Mock()
        legacy_directory = self.root / '旧保存目录'
        self.config['output_directory'] = str(legacy_directory)
        page = QtSettings(self.shell, root_dir=self.root, output_changed=output_changed, check_updates=check_updates)
        self.shell.set_page('settings', '设置', '', page)
        page.theme.setCurrentIndex(page.theme.findData('dark'))
        page.density.setCurrentIndex(page.density.findData('spacious'))
        page.scale.setValue(113)
        self.assertTrue(self.shell.metrics.dark)
        self.assertEqual(page.scale.value(), 115)
        self.assertEqual(load_config(self.config_path)['appearance'], {**DEFAULT_APPEARANCE, 'density': 'spacious', 'scale': 115})
        page.motion.setCurrentIndex(page.motion.findData('reduced'))
        page.material.setCurrentIndex(page.material.findData('solid'))
        self.assertFalse(self.shell.metrics.animations_enabled)
        self.assertFalse(self.shell.metrics.glass_enabled)
        saved_appearance = load_config(self.config_path)['appearance']
        self.assertEqual(saved_appearance['motion'], 'reduced')
        self.assertEqual(saved_appearance['material'], 'solid')
        destination = self.root / '保存视频'
        page.output.setText(str(destination))
        page.output.setModified(True)
        page.segments.setValue(8)
        page.notifications.setChecked(False)
        self.assertTrue(page.save())
        output_changed.assert_called_once_with(destination)
        page.reset_appearance()
        loaded = load_config(self.config_path)
        self.assertEqual(loaded['theme'], default_config()['theme'])
        self.assertEqual(loaded['appearance'], DEFAULT_APPEARANCE)
        self.assertEqual(loaded['output_directory'], str(destination))
        self.assertEqual(loaded['segment_workers'], 8)
        self.assertEqual(loaded['history_directories'], [str(legacy_directory), str(destination)])
        self.assertFalse(loaded['completion_notifications'])
        page.update_proxy.setText('http://127.0.0.1:7890')
        page._check_for_updates()
        check_updates.assert_called_once_with()
        self.assertEqual(load_config(self.config_path)['update_proxy'], 'http://127.0.0.1:7890')

    def test_import_and_disable_youtube_cookie_use_existing_storage(self):
        page = QtSettings(self.shell, root_dir=self.root, output_changed=Mock(), check_updates=Mock())
        self.shell.set_page('settings', '设置', '', page)
        source = self.root / 'example.txt'
        source.write_text('# Netscape HTTP Cookie File\n'
                          '.youtube.com\tTRUE\t/\tTRUE\t0\tfixture\tyoutube-value\n'
                          '.bilibili.com\tTRUE\t/\tTRUE\t0\tother\tbilibili-value\n', encoding='utf-8')
        with patch('qt_settings.QFileDialog.getOpenFileName', return_value=(str(source), '')):
            page._import_cookie('youtube')
        self._until(page.save_button.isEnabled)
        self.assertTrue(page.save())
        imported = Path(load_config(self.config_path)['sites']['youtube']['cookies'])
        self.assertIn('youtube-value', imported.read_text(encoding='utf-8'))
        self.assertNotIn('bilibili-value', imported.read_text(encoding='utf-8'))
        page._sites['youtube']['cookie_auto_refresh'].setChecked(True)
        page._disable_cookie('youtube')
        self.assertTrue(page.save())
        self.assertEqual(load_config(self.config_path)['sites']['youtube']['cookies'], '')
        self.assertFalse(load_config(self.config_path)['sites']['youtube']['cookie_auto_refresh'])
        self.assertTrue(imported.is_file())

    def _seed_history(self):
        downloads = self.root / 'downloads'
        report = downloads / 'reports' / 'history.json'
        report.parent.mkdir(parents=True)
        rows, videos = [], []
        for tag in ('原始', '副本'):
            file = downloads / tag / '视频.mp4'
            file.parent.mkdir()
            file.write_bytes(b'preservation sentinel')
            videos.append(file)
            rows.append({'status': 'downloaded', 'title': tag, 'url': URL, 'video_id': 'BaW_jenozKc',
                         'platform': 'youtube', 'files': [str(file)], 'directory': str(file.parent)})
        report.write_text(json.dumps({'mode': 'download', 'items': rows}, ensure_ascii=False), encoding='utf-8')
        (downloads / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        return downloads, report, videos

    def _make_history(self, downloads):
        history = QtHistory(self.shell, root_dir=self.root, roots=lambda: [downloads], add_root=Mock(),
                            redownload=Mock(), busy_reason=lambda: '')
        self.shell.set_page('history', '下载历史', '', history)
        history.refresh()
        self._until(history.refresh_button.isEnabled)
        return history

    def test_remove_selected_and_clear_preserve_files_report_and_deduplication(self):
        downloads, report, videos = self._seed_history()
        original_report = report.read_bytes()
        history = self._make_history(downloads)
        self.assertEqual(history.model.rowCount(), 2)
        history.table.selectRow(0)
        with patch('qt_history.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
            history.delete_selected()
        self.assertEqual(history.model.rowCount(), 2)
        with patch('qt_history.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            history.delete_selected()
        self.assertEqual(history.model.rowCount(), 1)
        self.assertIn(history.model.rows[0]['title'], ('原始', '副本'))
        reopened = self._make_history(downloads)
        self.assertEqual(reopened.model.rowCount(), 1)
        with patch('qt_history.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            reopened.clear_history()
        self.assertEqual(reopened.model.rowCount(), 0)
        self.assertEqual(self._make_history(downloads).model.rowCount(), 0)
        self.assertEqual(report.read_bytes(), original_report)
        self.assertTrue(all(video.read_bytes() == b'preservation sentinel' for video in videos))
        self.assertEqual(len(load_history(downloads)), 2)
        self.assertIsNotNone(find_download(downloads, 'youtube', 'BaW_jenozKc', URL))

    def test_flat_copies_can_be_removed_from_history_individually(self):
        downloads = self.root / 'downloads'
        report = downloads / 'reports' / 'flat-copies.json'
        report.parent.mkdir(parents=True)
        paths = [downloads / name for name in ('原文件.mp4', '重新下载.mp4')]
        for path in paths:
            path.write_bytes(b'untouched')
        report.write_text(json.dumps({'mode': 'download', 'items': [
            {'status': 'downloaded', 'title': path.stem, 'platform': 'youtube', 'url': URL,
             'video_id': 'BaW_jenozKc', 'directory': str(downloads), 'output_layout': 'flat',
             'media_filename': path.name, 'files': [str(path)]}
            for path in paths]}, ensure_ascii=False), encoding='utf-8')
        history = self._make_history(downloads)
        self.assertEqual(history.model.rowCount(), 2)
        history.table.selectRow(0)
        removed = history.model.rows[0]['files'][0]
        with patch('qt_history.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            history.delete_selected()
        reopened = self._make_history(downloads)
        self.assertEqual(reopened.model.rowCount(), 1)
        self.assertNotEqual(reopened.model.rows[0]['files'][0], removed)
        self.assertTrue(all(path.read_bytes() == b'untouched' for path in paths))
