"""Failure and concurrency checks for user-data commits."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from persistence import atomic_json
from site_config import load_config, save_config, default_config


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'settings.json'
        atomic_json(self.path, {'previous': '完整数据'})
        self.original = self.path.read_bytes()

    def assert_preserved(self):
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_serialization_failure_preserves_last_document_and_removes_temp(self):
        with self.assertRaises(TypeError):
            atomic_json(self.path, {'not_json': object()})
        self.assert_preserved()

    def test_disk_flush_failure_preserves_last_document_and_removes_temp(self):
        with patch('persistence.os.fsync', side_effect=OSError(28, 'No space left on device')):
            with self.assertRaises(OSError):
                atomic_json(self.path, {'next': 'data'})
        self.assert_preserved()

    def test_locked_destination_preserves_last_document_and_removes_temp(self):
        with patch('persistence.os.replace', side_effect=PermissionError('file in use')):
            with self.assertRaises(PermissionError):
                atomic_json(self.path, {'next': 'data'})
        self.assert_preserved()

    def test_concurrent_writers_commit_complete_documents_without_colliding(self):
        payloads = [{'writer': index, 'text': str(index) * 2000} for index in range(16)]
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda payload: atomic_json(self.path, payload), payloads))
        self.assertIn(json.loads(self.path.read_text(encoding='utf-8')), payloads)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_settings_keep_legacy_fields_and_accept_utf8_bom(self):
        config = default_config()
        config.update(theme='dark', output_directory='D:/videos', history_directories=['D:/old'])
        config['sites']['youtube']['proxy'] = 'http://localhost:7890'
        self.path.write_text(json.dumps(config), encoding='utf-8-sig')
        self.assertEqual(load_config(self.path), config)
        save_config(self.path, config)
        self.assertEqual(load_config(self.path), config)

    def test_transient_windows_sharing_conflict_retries_complete_commit(self):
        original_replace = os.replace
        busy = PermissionError('temporarily in use')
        busy.winerror = 32
        attempts = []

        def replace_once_busy(source, destination):
            attempts.append(source)
            if len(attempts) == 1:
                raise busy
            return original_replace(source, destination)

        with patch('persistence.os.replace', side_effect=replace_once_busy), patch('persistence.time.sleep'):
            atomic_json(self.path, {'committed': True})
        self.assertEqual(len(attempts), 2)
        self.assertEqual(json.loads(self.path.read_text()), {'committed': True})
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_permanent_windows_access_error_is_bounded_and_preserves_old_document(self):
        denied = PermissionError('destination locked')
        denied.winerror = 5
        with patch('persistence.os.replace', side_effect=denied) as replace, patch('persistence.time.sleep'):
            with self.assertRaises(PermissionError):
                atomic_json(self.path, {'committed': False})
        self.assertEqual(replace.call_count, 4)
        self.assert_preserved()

    def test_cleanup_error_does_not_hide_the_original_commit_error(self):
        original = PermissionError('destination is read-only')
        with patch('persistence.os.replace', side_effect=original), \
                patch('persistence.Path.unlink', side_effect=PermissionError('temporary file is held')):
            with self.assertRaises(PermissionError) as raised:
                atomic_json(self.path, {'next': 'data'})
        self.assertIs(raised.exception, original)
        self.assertEqual(self.path.read_bytes(), self.original)
        for path in self.root.glob('.*.tmp'):
            path.unlink()
        self.assert_preserved()


if __name__ == '__main__':
    unittest.main()
