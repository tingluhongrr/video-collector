"""Installer handoff, offline reading, and local data actions in the Qt app."""
import json
from pathlib import Path
from string import Formatter
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from build_installer import prepare_documents
from collector import ROOT
from cover_cache import CoverCache
from localization import LANGUAGES, activate, format_count, language, resolve_language, tr
from path_manager import PathManager
from qt_app import VideoWorkbench, create_application
from qt_documents import DOCUMENTS, read_document
from site_config import default_config, load_config
from translations import ENGLISH_SINGULAR, MESSAGES


class DocumentTests(unittest.TestCase):
    def test_language_priority_and_invalid_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            marker = folder / 'ui-language.txt'
            for system, expected in (('zh_CN', 'zh-CN'), ('zh_HK', 'zh-TW'), ('zh-Hant', 'zh-TW'),
                                     ('zh_TW', 'zh-TW'), ('en_US', 'en'), ('de_DE', 'en')):
                self.assertEqual(resolve_language('default', folder, system), expected)
            marker.write_text('zh-TW', encoding='ascii')
            self.assertEqual(resolve_language('en', folder, 'zh_CN'), 'en')
            self.assertEqual(resolve_language('default', folder, 'zh_CN'), 'zh-TW')
            self.assertEqual(resolve_language('system', folder, 'zh_CN'), 'zh-CN')
            marker.write_bytes(b'\xff\x00')
            self.assertEqual(resolve_language([], folder, 'zh_CN'), 'zh-CN')
            config = folder / 'settings.json'
            config.write_text(json.dumps({'ui_language': '../custom'}), encoding='utf-8')
            self.assertEqual(load_config(config)['ui_language'], 'default')

    def test_localized_documents_and_original_are_bundled_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            prepare_documents(folder, ['Third party original text'], 'Third party original text')
            for code in LANGUAGES:
                docs = folder / 'documents' / code
                self.assertEqual((docs / 'language.txt').read_text('ascii'), code)
                agreement = (docs / 'agreement.txt').read_text('utf-8-sig')
                for key in DOCUMENTS:
                    content = read_document(folder, key, code).strip()
                    if key != 'third-party':
                        self.assertEqual(content, read_document(ROOT, key, code).strip())
                    if key != 'guide':
                        self.assertIn(content, agreement)
                self.assertIn('LicenseRef-VideoCollector-NonCommercial-1.0', agreement)
                self.assertIn('Third party original text', agreement)
            with self.assertRaises(ValueError):
                read_document(folder, '../settings', 'en')
            with self.assertRaises(ValueError):
                read_document(folder, 'license', '../en')
            (folder / 'documents' / 'en' / 'privacy.txt').unlink()
            with self.assertRaises(FileNotFoundError):
                read_document(folder, 'privacy', 'en')

    def test_all_placeholders_are_preserved(self):
        def fields(s):
            return sorted((key, spec, conv) for _, key, spec, conv in Formatter().parse(s) if key is not None)
        for key, translations in MESSAGES.items():
            for text in translations:
                self.assertTrue(text.strip(), key)
                self.assertEqual(fields(text), fields(key), key)
        for key, (index, singular) in ENGLISH_SINGULAR.items():
            self.assertIn(key, MESSAGES)
            self.assertIn(str(index), {field[0] for field in fields(key)})
            self.assertEqual(fields(singular), fields(key))

    def test_number_agreement_uses_the_specified_count(self):
        self.addCleanup(activate, language())
        activate('en')
        self.assertEqual(format_count('{0} 个文件 · {1}', 1, '1 KB'), '1 file · 1 KB')
        self.assertEqual(format_count('{0} 个文件 · {1}', 2, '1 KB'), '2 files · 1 KB')
        self.assertEqual(format_count('{0} {1} 项', 'Selected', 1), 'Selected  1 item')
        self.assertEqual(format_count('{0} 项', 0), '0 items')
        activate('zh-TW')
        self.assertEqual(format_count('{0} 个文件 · {1}', 1, '1 KB'), '1 個檔案 · 1 KB')


class TranslatedWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = PathManager.legacy(self.root)
        self.addCleanup(activate, 'zh-CN')
        self.marker = self.root / 'ui-language.txt'
        self.marker.write_text('en', encoding='ascii')
        self.window = None
        self.addCleanup(self.stop)

    def open(self, config=None):
        self.window = VideoWorkbench(root_dir=self.root, config=config, startup=True,
                                     cover_cache=CoverCache(self.paths.cache / 'covers'))
        self.window.show()
        self.app.processEvents()
        return self.window

    def wait(self, ready):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.app.processEvents()
            if ready():
                return
            QTest.qWait(10)
        self.fail('Worker did not finish')

    def stop(self):
        if self.window:
            self.window.history.cancel_refresh()
            self.window.workflow.close()
            self.wait(self.window.workers_done)
            self.window.close()
            self.window.deleteLater()
            self.app.processEvents()
            self.window = None

    def test_installer_language_saved_override_and_restart(self):
        w = self.open(default_config())
        self.assertEqual(language(), 'en')
        self.assertEqual(w.collection.download.text(), 'Download selected')
        self.assertEqual(w.history.model.headerData(0, Qt.Orientation.Horizontal), 'Video')
        w.navigate('about')
        w.reader.display('license')
        self.assertIn('Noncommercial License', w.reader.content.toPlainText())
        w.reader.original.click()
        self.assertEqual(w.reader.content.toPlainText().strip(), (ROOT / 'LICENSE').read_text('utf-8-sig').strip())
        w.reader.close()
        w.show_settings_category('general')
        combo = w.settings_page.language
        combo.setCurrentIndex(combo.findData('zh-TW'))
        self.assertEqual(language(), 'en')
        self.assertEqual(load_config(w.config_path)['ui_language'], 'zh-TW')
        self.stop()
        w = self.open()
        self.assertEqual(language(), 'zh-TW')
        self.assertEqual(w.collection.download.text(), '下載所選')
        self.assertEqual(tr('用户自己的视频.mp4'), '用户自己的视频.mp4')
        w.reader.display('privacy')
        self.assertIn('隱私', w.reader.content.toPlainText())

    def test_queue_verified_file_sizes_and_failure_filter(self):
        from test_live_queue import entry
        w = self.open(default_config())
        video = self.root / 'same.mp4'
        video.write_bytes(b'content')
        video.with_suffix('.jpg').write_bytes(b'cover')
        flow = w.workflow
        for i in range(2):
            flow.downloads[str(i)] = dict(entry(i), state='downloaded', status='已完成',
                                           download_result=dict(status='downloaded', files=[str(video)]))
        for i, error in [(2, 'connection failed'), (3, 'disk full')]:
            flow.downloads[str(i)] = dict(entry(i), state='failed', status='下载失败',
                                           download_result=dict(status='failed', error=error))
            flow._download_requests[str(i)] = flow.settings()
        w.navigate('queue')
        page = w.transfer
        page.refresh()
        self.assertIn('7 B', page.transfer_counts.text())
        page.state_filter.setCurrentIndex(page.state_filter.findData('network'))
        self.assertEqual(list(page.matching_rows()), ['2'])
        self.assertIn('7 B', page.transfer_counts.text())
        with patch.object(flow, 'retry_failure_category') as retry:
            page.retry_all_button.click()
            retry.assert_called_once_with('network')

    def test_storage_page_and_cover_preference(self):
        w = self.open(default_config())
        w.workflow.output.mkdir(exist_ok=True)
        (w.workflow.output / 'movie.mp4').write_bytes(b'video')
        (w.workflow.output / 'movie.jpg').write_bytes(b'image')
        w.nav_buttons['data'].click()
        self.wait(lambda: not w.data_page.workers_alive())
        self.assertEqual(w.active_page, 'data')
        self.assertEqual(w.data_page.stats['videos'].text(), '5 B')
        self.assertEqual(w.data_page.stats['images'].text(), '5 B')
        self.assertNotIn('data', w.settings_page._pages)
        w.data_page.actions['cookies'].click()
        self.assertEqual(w.active_page, 'settings')
        self.assertEqual(w.settings_page.tabs.tabData(w.settings_page.tabs.currentIndex()), 'sites')
        w.show_download_settings()
        self.assertTrue(w.settings_page.save_cover.isChecked())
        w.settings_page.save_cover.setChecked(False)
        self.assertFalse(w.workflow.settings().save_cover)
        self.assertFalse(load_config(w.config_path)['save_cover'])

    def test_check_and_recheck_before_recovery(self):
        from test_live_queue import entry
        w = self.open(default_config())
        flow = w.workflow
        flow.output.mkdir(exist_ok=True)
        flow.items.update({'0': entry(0), '1': entry(1)})
        flow.changed.emit()
        file = flow.output / 'gone.mp4'
        row = dict(title='Missing', url=flow.items['0']['url'], platform='youtube', video_id='queue000000',
                   availability='missing', output=str(flow.output), files=[str(file)])
        with patch('download_checks.load_history', return_value=[row]), patch.object(flow, 'start_download') as start:
            dialog = w.collection.preflight()
            self.wait(lambda: not dialog.busy)
            self.assertEqual(dialog.result, {'0': 'missing', '1': 'new'})
            start.assert_not_called()
            file.write_bytes(b'restored')
            dialog.missing.click()
            self.wait(lambda: not dialog.busy)
            self.assertFalse(dialog.missing.isEnabled())
            start.assert_not_called()
            dialog.refresh.click()
            self.wait(lambda: not dialog.busy)
            dialog.new.click()
            self.wait(lambda: not dialog.busy)
            start.assert_called_once_with(['1'], force=False)
            self.assertEqual(w.active_page, 'queue')

    def test_history_batch_only_includes_confirmed_missing(self):
        from test_live_queue import entry
        w = self.open(default_config())
        flow = w.workflow
        flow.output.mkdir(exist_ok=True)
        videos = [flow.output / f'{i}.mp4' for i in range(3)]
        videos[0].write_bytes(b'already saved')
        rows = [dict(title=str(i), url=entry(i)['url'], platform='youtube', video_id=entry(i)['preview']['id'],
                     availability='missing' if i else 'available', directory=str(flow.output),
                     output=str(flow.output), files=[str(path)]) for i, path in enumerate(videos)]
        w.history.model.replace_rows(rows)
        w.history.update_actions()
        with patch('download_checks.load_history', return_value=rows), patch.object(flow, '_submit_videos') as start:
            dialog = w.history.recover_missing()
            self.wait(lambda: not dialog.busy)
            self.assertEqual(dialog.keys('missing'), ['1', '2'])
            dialog.missing.click()
            self.wait(lambda: not dialog.busy)
            jobs, request = start.call_args.args
            self.assertEqual([job['url'] for _, job in jobs], [entry(1)['url'], entry(2)['url']])
            self.assertTrue(request.force_download)
            self.assertEqual(videos[0].read_bytes(), b'already saved')

    def test_failed_save_reverts_and_data_cleanup_requires_confirmation(self):
        w = self.open(default_config())
        combo = w.settings_page.language
        with patch.object(w, 'save_preferences', return_value=False):
            combo.setCurrentIndex(combo.findData('zh-CN'))
        self.assertEqual(combo.currentData(), 'default')
        self.assertEqual(w.config['ui_language'], 'default')
        logs = self.paths.logs
        logs.mkdir(exist_ok=True, parents=True)
        log = logs / '2020-02-29.log'
        log.write_bytes(b'old')
        w.show_settings_category('data')
        data = w.settings_page.data_page
        self.wait(lambda: not data.workers_alive())
        self.assertTrue(data.actions['logs'].isEnabled())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as ask:
            data.actions['logs'].click()
            self.assertEqual(ask.call_args.args[-1], QMessageBox.StandardButton.No)
            self.assertEqual(log.read_bytes(), b'old')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            data.actions['logs'].click()
            self.assertFalse(w.workflow.can_preview)
            self.wait(lambda: not data.workers_alive())
        self.assertFalse(log.exists())
        self.assertFalse(data.actions['logs'].isEnabled())
        self.assertTrue(w.workflow.can_preview)
        self.assertIn('Removed 1', data.note.text())
