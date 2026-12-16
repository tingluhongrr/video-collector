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
