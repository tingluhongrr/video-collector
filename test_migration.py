"""Exercise migration and history using real files in isolated temporary roots."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from download_history import available_files, find_download, load_history
from migration import migrate_legacy
from path_manager import PathManager


YT = 'https://www.youtube.com/watch?v=BaW_jenozKc'
BILI = 'https://www.bilibili.com/video/BV13x41117TL?p=2'


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.paths = PathManager(self.root / 'Videos', self.root / 'VideoCollector_Data')
        self.paths.ensure()
        self.source = self.root / 'Legacy'
        self.source.mkdir()

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf-8'))
        return path

    def legacy_sample(self):
        directory = self.source / '2026-10-17' / '中文 [youtube_BaW_jenozKc]'
        media = self.write(directory / '中文.mp4', b'old media contents')
        sidecar = self.write(directory / 'metadata.json', {
            'id': 'BaW_jenozKc', 'title': '中文', 'platform': 'youtube', 'webpage_url': YT,
        })
        report = self.write(self.source / 'reports' / 'same-name.json', {'mode': 'download', 'items': [
            {'url': YT, 'status': 'downloaded', 'files': [str(media.relative_to(self.source))],
             'metadata': str(sidecar.relative_to(self.source)), 'directory': str(directory.relative_to(self.source))},
        ]})
        return media, sidecar, report

    def test_legacy_copy_does_not_overwrite_or_move_and_is_repeatable(self):
        media, sidecar, report = self.legacy_sample()
        source_archive = self.write(self.source / 'archive.txt', b'youtube BaW_jenozKc\n')
        before = {p: p.read_bytes() for p in (media, sidecar, report, source_archive)}
        destination_report = self.write(self.paths.reports / report.name, b'{"existing": "keep"}')
        self.write(self.paths.archive, b'douyin 12345')
        result = migrate_legacy(self.source, self.paths)
        self.assertEqual(result.errors, [], result)
        self.assertEqual(result.video_roots, [self.source])
        self.assertEqual(result.copied, 2)
        self.assertEqual(result.archive_entries_added, 1)
        self.assertEqual(len(result.conflicts), 1)
        self.assertEqual(destination_report.read_bytes(), b'{"existing": "keep"}')
        self.assertEqual(self.paths.archive.read_bytes(), b'douyin 12345\nyoutube BaW_jenozKc\n')
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(list(self.paths.video_dir.iterdir()), [])
        second = migrate_legacy(self.source, self.paths)
        self.assertEqual((second.copied, second.archive_entries_added), (0, 0))
        self.assertEqual(second.errors, [])
        row = find_download(self.paths.video_dir, 'youtube', 'BaW_jenozKc', YT,
                            data_roots=[self.paths.data_dir])
        self.assertEqual(available_files(row), [media])
        self.assertEqual(row['directory'], str(media.parent))
        self.assertEqual(len(load_history([self.source], data_roots=[self.paths.data_dir])), 2)

    def test_former_data_root_keeps_distinct_videos_with_same_file_name(self):
        old_paths = PathManager(self.root / 'Older_Videos', self.source)
        old_paths.ensure()
        old_video = self.write(old_paths.video_dir / '同名.mp4', b'A')
        existing_video = self.write(self.paths.video_dir / '同名.mp4', b'B')
        for directory, video, url, platform, video_id in (
            (old_paths, old_video, YT, 'youtube', 'BaW_jenozKc'),
            (self.paths, existing_video, BILI, 'bilibili', 'BV13x41117TL'),
        ):
            sidecar = self.write(directory.metadata / 'same.json', {
                'id': video_id, 'platform': platform, 'webpage_url': url,
                'title': '同名', 'video_root': str(video.parent), 'directory': str(video.parent),
                'output_layout': 'flat', 'media_filename': video.name, 'media_confirmed': True,
                'metadata_only': False,
            })
            self.write(directory.reports / 'same.json', {'mode': 'download', 'items': [
                {'video_root': str(video.parent), 'directory': str(video.parent), 'status': 'downloaded',
                 'media_filename': video.name, 'output_layout': 'flat', 'files': [str(video)],
                 'metadata': str(sidecar), 'title': '同名', 'url': url,
                 'video_id': video_id, 'platform': platform},
            ]})
        prior = (self.paths.metadata / 'same.json').read_bytes()
        result = migrate_legacy(self.source, self.paths)
        self.assertEqual(result.errors, [])
        self.assertIn(old_paths.video_dir, result.video_roots)
        self.assertEqual((self.paths.metadata / 'same.json').read_bytes(), prior)
        rows = load_history([self.paths.video_dir], data_roots=[self.paths.data_dir, self.source])
        self.assertEqual({available_files(row)[0] for row in rows}, {old_video, existing_video})
        self.assertEqual(len(rows), 2)

    def test_settings_and_cookies_conflicts_preserve_destination(self):
        self.write(self.paths.settings, b'{"theme":"light"}')
        old_settings = self.write(self.source / 'settings.json', b'{"theme":"dark"}')
        old_cookies = self.write(self.source / 'cookies' / 'youtube.cookies.txt', b'private')
        self.write(self.paths.cookies / old_cookies.name, b'newer private')
        self.write(self.source / 'cli.log', b'old log')
        self.write(self.source / 'unrelated.txt', b'separate personal file')
        result = migrate_legacy(self.source, self.paths)
        self.assertEqual(len(result.conflicts), 2)
        self.assertEqual(result.errors, [])
        self.assertEqual((self.paths.logs / 'cli.log').read_bytes(), b'old log')
        self.assertEqual(self.paths.settings.read_bytes(), b'{"theme":"light"}')
        self.assertEqual(old_settings.read_bytes(), b'{"theme":"dark"}')
        self.assertEqual(old_cookies.read_bytes(), b'private')
        self.assertEqual((self.paths.cookies / old_cookies.name).read_bytes(), b'newer private')
        self.assertFalse((self.paths.data_dir / 'unrelated.txt').exists())

    def test_copy_failure_retains_original_file(self):
        media, sidecar, report = self.legacy_sample()
        with patch('migration._write_bytes', side_effect=PermissionError('copy denied')):
            result = migrate_legacy(self.source, self.paths)
        self.assertEqual(result.copied, 0)
        self.assertEqual(len(result.errors), 2)
        self.assertTrue(all('copy denied' in message for message in result.errors))
        self.assertTrue(all(path.exists() for path in (media, sidecar, report)))
        self.assertFalse(list(self.paths.reports.glob('*.json')))

    def test_central_reports_cannot_claim_a_file_outside_declared_video_root(self):
        elsewhere = self.write(self.root / 'Elsewhere' / '别人.mp4', b'unrelated')
        self.write(self.paths.reports / 'new.json', {'mode': 'download', 'items': [
            {'video_root': str(self.paths.video_dir), 'directory': str(elsewhere.parent),
             'status': 'downloaded', 'files': [str(elsewhere)], 'url': YT,
             'video_id': 'BaW_jenozKc', 'platform': 'youtube', 'output_layout': 'folder'},
        ]})
        rows = load_history([self.paths.video_dir], data_roots=[self.paths.data_dir])
        self.assertEqual(len(rows), 1)
        self.assertEqual(available_files(rows[0]), [])


if __name__ == '__main__':
    unittest.main()
