"""Use synthetic data to check the two opt-in cleanup operations."""
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from data_usage import inspect_data, remove_reviewed
from path_manager import PathManager


class DataUsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.paths = PathManager.for_parent(self.root)
        self.paths.ensure()
        self.covers = self.paths.cache / 'covers'
        self.today = date.today()

    @staticmethod
    def put(path):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b'abc')
        return path

    def test_only_cover_and_past_logs_are_cleanup_targets(self):
        paths = self.paths
        old = self.put(paths.logs / f'{self.today - timedelta(days=1)}.log')
        cover = self.put(self.covers / ('e' * 64 + '.cover'))
        kept = [self.put(path) for path in (
            paths.logs / f'{self.today}.log', paths.logs / '2100-01-01.log',
            paths.logs / '2000-14-02.log', paths.logs / 'user.log',
            self.covers / 'custom.cover', paths.cookies / 'douyin.cookies.txt',
            paths.download_queue, paths.settings, paths.video_dir / 'video.mp4',
            paths.video_dir / 'video.mp4.part', paths.video_dir / 'old' / 'song.part',
            paths.cache / 'transfers' / ('f' * 24) / 'media.mp4.part.vc-range' / 'part-0000',
            paths.cache / 'transfers' / ('f' * 24) / 'media.webm.part',
            paths.video_dir / 'old' / 'extra' / 'ignored.part',
            paths.reports / 'report.json', paths.archive, paths.hidden)]
        totals, reviewed, errors = inspect_data(paths)
        self.assertEqual(errors, set())
        self.assertEqual(totals['parts'], [4, 12])
        self.assertEqual(totals['cookies'], [1, 3])
        self.assertEqual(totals['covers'], [1, 3])
        for key, item in (('covers', cover), ('logs', old)):
            self.assertEqual([x.path for x in reviewed[key]], [item])
            self.assertEqual(remove_reviewed(paths, key, reviewed[key]), (1, 3, 0))
            self.assertFalse(item.exists())
        self.assertTrue(all(path.read_bytes() == b'abc' for path in kept))

    def test_recheck_identity_directory_and_category_after_confirmation(self):
        path = self.put(self.covers / ('3' * 64 + '.cover'))
        selected = inspect_data(self.paths)[1]['covers']
        other = PathManager.for_parent(self.root / 'another')
        self.assertEqual(remove_reviewed(other, 'covers', selected), (0, 0, 1))
        self.assertEqual(remove_reviewed(self.paths, 'logs', selected), (0, 0, 1))
        path.write_bytes(b'new content')
        other_file = self.put(self.covers / ('1' * 64 + '.cover'))
        self.assertEqual(remove_reviewed(self.paths, 'covers', selected), (0, 0, 1))
        with self.assertRaises(ValueError):
            remove_reviewed(self.paths, 'cookies', selected)
        self.assertEqual(path.read_bytes(), b'new content')
        self.assertTrue(other_file.exists())

    def test_hard_links_and_linked_directories_do_not_qualify(self):
        old = self.put(self.paths.logs / '2020-01-01.log')
        seen = inspect_data(self.paths)[1]['logs']
        (self.root / 'linked.log').hardlink_to(old)
        self.assertEqual(remove_reviewed(self.paths, 'logs', seen), (0, 0, 1))
        self.assertFalse(inspect_data(self.paths)[1]['logs'])
        self.assertTrue(old.exists())
        cover = self.put(self.covers / ('5' * 64 + '.cover'))
        seen = inspect_data(self.paths)[1]['covers']
        original = Path.resolve

        def redirected(path, *args, **kw):
            return self.root / 'other' if path == self.covers else original(path, *args, **kw)

        with patch.object(Path, 'resolve', redirected):
            self.assertEqual(remove_reviewed(self.paths, 'covers', seen), (0, 0, 1))
            self.assertIn('covers', inspect_data(self.paths)[2])
        self.assertTrue(cover.exists())
