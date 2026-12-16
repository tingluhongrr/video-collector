"""Storage and preflight tests using synthetic files and no external services."""
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from cover_cache import CoverCache, export_cover, video_identity
from data_usage import inspect_data, remove_reviewed, video_usage
from download_checks import Candidate, check, failure_kind
from download_history import load_history
from path_manager import PathManager


def sample(i):
    url = f'https://www.youtube.com/watch?v=trial{i:06d}'
    return Candidate(str(i), f'Video {i}', url, url[-11:])


class CheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = PathManager.for_parent(Path(temp.name))
        self.paths.ensure()
        self.root = self.paths.video_dir

    def record(self, i):
        item = sample(i)
        return dict(url=item.url, video_id=item.video_id, title=item.title, platform='youtube',
                    status='downloaded', video_root=str(self.root), output_layout='flat',
                    directory=str(self.root), files=[str(self.root / f'{i}.mp4')])

    def test_100_candidates_single_scan_only_confirmed_missing_eligible(self):
        records = [self.record(i) for i in range(40)]
        for i in range(25):
            (self.root / f'{i}.mp4').write_bytes(b'finished')
        self.paths.reports.mkdir(exist_ok=True)
        (self.paths.reports / 'report.json').write_text(json.dumps(dict(mode='download', items=records)))
        self.paths.archive.write_text('youtube ' + sample(40).video_id + '\n', encoding='ascii')
        inputs = [sample(i) for i in range(96)]
        inputs += [Candidate('dup', 'copy', sample(2).url), Candidate('bad', 'invalid', '??'),
                   Candidate('err', 'error', sample(96).url, state='parse_error'),
                   Candidate('paused', 'paused', sample(97).url, state='paused')]
        with patch('download_checks.load_history', wraps=load_history) as scan:
            result = check(inputs, (self.root,), (self.paths.data_dir,))
            scan.assert_called_once()
        self.assertEqual(Counter(result.values()), dict(available=25, missing=15, unknown=1, new=55,
                                                       duplicate=1, invalid=1, parse_error=1, queued=1))
        (self.root / '25.mp4').write_bytes(b'restored')
        self.assertEqual(check([sample(25)], (self.root,), (self.paths.data_dir,))['25'], 'available')

    def test_offline_and_archive_only_not_counted_as_missing(self):
        row = self.record(1)
        row.update(output=str(self.root / 'offline'), availability='missing')
        row['files'] = [str(self.root / 'offline' / 'vanished.mp4')]
        with patch('download_checks.load_history', return_value=[row]):
            self.assertEqual(check([sample(1)], (), ()), {'1': 'unknown'})
            row.update(output=str(self.root), files=[])
            self.assertEqual(check([sample(1)], (), ()), {'1': 'unknown'})

    def test_part_number_separates_old_ids_and_queued_aliases(self):
        url = 'https://www.bilibili.com/video/BV1xx411c7mD?p='
        first, second = (Candidate(str(i), 'example', url + str(i), 'same') for i in (1, 2))
        path = self.root / 'first.mp4'
        path.write_bytes(b'done')
        match = dict(platform='bilibili', url=url + '1', video_id='same', availability='available',
                     output=str(self.root), files=[str(path)])
        with patch('download_checks.load_history', return_value=[match]):
            self.assertEqual(check([first, second], (), ()), {'1': 'available', '2': 'new'})
        queued = Candidate('other', 'queued', url + '2', 'same', 'download_active')
        self.assertEqual(check([first, second], (), (), (queued,)), {'1': 'new', '2': 'queued'})

    def test_video_size_tracks_disk_without_cache_or_fragments(self):
        sub = self.root / 'date' / 'nested'
        sub.mkdir(parents=True)
        (self.root / 'A.MP4').write_bytes(b'first')
        (sub / 'B.mp4').write_bytes(b'second')
        (sub / 'B.jpg').write_bytes(b'picture')
        (sub / 'zero.mp4').touch()
        for name in ('C.mp4.part', 'C.part.mp4', 'D.temp.mp4', 'E.f137.mp4', 'F.mp4', 'F.mp4.vc-verify-pending', 'G.jpg'):
            (sub / name).write_bytes(b'ignored')
        self.paths.cache.mkdir(exist_ok=True)
        (self.paths.cache / 'staging.mp4').write_bytes(b'ignored')
        errors = set()
        usage, disk = video_usage(self.paths, [], errors)
        self.assertEqual(usage, {'videos': [2, 11], 'images': [1, 7]})
        self.assertFalse(errors)
        self.assertGreater(disk.total, disk.free)
        (self.root / 'A.MP4').unlink()
        self.assertEqual(video_usage(self.paths, [], set())[0]['videos'], [1, 6])

    def test_unavailable_directory_is_not_an_empty_video_collection(self):
        errors = set()
        with patch('data_usage.os.scandir', side_effect=PermissionError):
            self.assertIsNone(video_usage(self.paths, [], errors)[0])
        self.assertIn('videos', errors)

    def test_cached_cover_no_overwrite_kept_after_cleanup(self):
        video = self.root / 'A.mp4'
        video.write_bytes(b'video')
        row = self.record(1)
        stream = BytesIO()
        Image.new('RGB', (11, 9), 'red').save(stream, format='JPEG')
        cache = CoverCache(self.paths.cache / 'covers')
        self.assertTrue(cache.store(video_identity(row), stream.getvalue()))
        fetch = Mock(side_effect=AssertionError)
        self.assertEqual(export_cover(video, self.paths, row, {}, fetch, None, None), 'saved')
        image = video.with_suffix('.jpg')
        self.assertEqual(image.read_bytes(), stream.getvalue())
        cleanup = inspect_data(self.paths)[1]['covers']
        self.assertEqual(remove_reviewed(self.paths, 'covers', cleanup)[0], 1)
        self.assertEqual(image.read_bytes(), stream.getvalue())
        image.write_bytes(b'personal image')
        self.assertEqual(export_cover(video, self.paths, row, {}, fetch, None, None), 'exists')
        self.assertEqual(image.read_bytes(), b'personal image')
        fetch.assert_not_called()

    def test_failure_categories_use_the_error_before_generic_advice(self):
        for error, kind in (('timeout', 'network'), ('No space left on device', 'storage'),
                            ('Sign in to confirm', 'access'), ('HTTP 403', 'site'),
                            ('requested format is not available', 'format'), ('校验失败', 'media'),
                            ('unexpected', 'other')):
            self.assertEqual(failure_kind(dict(error=error, hint='检查日志和代理')), kind)
