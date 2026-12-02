"""Real image/cache and concurrency tests; all files live in temporary roots."""
import io
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from cover_cache import CoverCache, MAX_COVER_BYTES, default_cache_root, valid_cover, video_identity


def image_bytes(colour='blue', *, fmt='PNG', size=(64, 40)):
    stream = io.BytesIO()
    Image.new('RGB', size, colour).save(stream, format=fmt)
    return stream.getvalue()


class CoverIdentityTests(unittest.TestCase):
    def test_extractor_id_survives_title_and_thumbnail_changes(self):
        original = {'platform': 'youtube', 'id': 'stable-id', 'title': 'first',
                    'url': 'https://www.youtube.com/watch?v=stable-id', 'thumbnail': 'https://a.test/1?token=a'}
        changed = {**original, 'title': 'renamed', 'thumbnail': 'https://b.test/2?token=b'}
        self.assertEqual(video_identity(original), video_identity(changed))
        self.assertEqual(video_identity(original), 'youtube:stable-id')

    def test_bilibili_parts_stay_distinct_even_with_shared_extractor_id(self):
        data = {'platform': 'bilibili', 'id': 'stable-cid', 'url': 'https://www.bilibili.com/video/BV13x41117TL?p=1'}
        self.assertNotEqual(video_identity(data), video_identity({**data, 'url': data['url'].replace('p=1', 'p=2')}))
        self.assertEqual(video_identity(data), video_identity({**data, 'url': data['url'].replace('BV13x41117TL', 'av170001')}))

    def test_legacy_preview_url_fallback_ignores_share_parameters(self):
        youtube = video_identity({'url': 'https://youtu.be/jNQXAC9IVRw?t=10'})
        self.assertEqual(youtube, video_identity({'platform': 'youtube', 'url': 'https://www.youtube.com/watch?v=jNQXAC9IVRw&list=anything'}))
        self.assertEqual(video_identity({'url': 'https://www.douyin.com/video/12345'}), 'douyin:12345')
        self.assertEqual(video_identity({'platform': 'douyin', 'url': 'https://www.douyin.com/?modal_id=12345'}), 'douyin:12345')

    def test_invalid_or_incomplete_identity_cannot_reuse_another_video(self):
        for info in (None, {}, [], {'platform': 'unknown', 'id': 'x'}, {'platform': 'youtube'},
                     {'platform': 'youtube', 'url': 'https://www.douyin.com/video/12345'},
                     {'platform': 'bilibili', 'id': 'x', 'url': 'https://www.bilibili.com/video/BV13x41117TL?p=bad'}):
            with self.subTest(info=info):
                self.assertIsNone(video_identity(info))


class CoverCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='vc-cover-cache-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.now = 1000.0
        self.cache = CoverCache(self.directory / 'cache', ttl_seconds=30, clock=lambda: self.now)
        self.identity = 'youtube:jNQXAC9IVRw'

    def test_constructor_is_lazy_and_default_storage_is_independent_of_downloads(self):
        self.assertFalse(self.cache.root.exists())
        from path_manager import default_paths
        paths = default_paths(self.directory)
        with patch('path_manager.load_paths', return_value=paths):
            root = default_cache_root()
            self.assertEqual(root, paths.cache / 'covers')
            self.assertFalse(root.exists())

    def test_valid_cached_cover_is_reused_from_a_new_cache_instance(self):
        data = image_bytes()
        self.assertTrue(self.cache.store(self.identity, data))
        other = CoverCache(self.cache.root, ttl_seconds=30, clock=lambda: self.now)
        self.assertEqual(other.load(self.identity), data)
        self.assertIsNone(other.load('youtube:other-id'))
        self.assertEqual(len(list(self.cache.root.iterdir())), 1)

    def test_expired_or_future_cache_is_a_miss_without_deleting_files(self):
        self.assertTrue(self.cache.store(self.identity, image_bytes()))
        original = list(self.cache.root.iterdir())
        self.now += 31
        self.assertIsNone(self.cache.load(self.identity))
        self.assertEqual(list(self.cache.root.iterdir()), original)
        self.now = 999
        self.assertIsNone(self.cache.load(self.identity))

    def test_bad_response_or_corrupt_cache_is_rejected(self):
        for data in (None, b'', b'<html>not a cover</html>', image_bytes(fmt='JPEG')[:50], b'x' * (MAX_COVER_BYTES + 1)):
            with self.subTest(size=len(data) if isinstance(data, bytes) else None):
                self.assertFalse(valid_cover(data))
                self.assertFalse(self.cache.store(self.identity, data))
        self.assertFalse(self.cache.root.exists())
        self.assertTrue(self.cache.store(self.identity, image_bytes()))
        next(self.cache.root.iterdir()).write_bytes(b'corrupt cache')
        self.assertIsNone(self.cache.load(self.identity))

    def test_oversized_pixel_dimensions_are_rejected_before_pixel_decoding(self):
        with patch('cover_cache.Image.open') as opening:
            image = opening.return_value.__enter__.return_value
            image.width, image.height = 5000, 5000
            self.assertFalse(valid_cover(b'fake header'))
            image.load.assert_not_called()
            image.verify.assert_not_called()

    def test_cache_write_or_replace_failure_keeps_previous_cover(self):
        original = image_bytes('blue')
        self.assertTrue(self.cache.store(self.identity, original))
        for operation in ('os.fsync', 'os.replace'):
            with self.subTest(operation=operation), patch('cover_cache.' + operation, side_effect=PermissionError('held')):
                self.assertFalse(self.cache.store(self.identity, image_bytes('red')))
            self.assertEqual(self.cache.load(self.identity), original)
            self.assertEqual(len(list(self.cache.root.iterdir())), 1)

    def test_unwritable_or_missing_cache_is_a_miss_not_a_video_error(self):
        with patch('cover_cache.Path.mkdir', side_effect=PermissionError('not writable')):
            self.assertFalse(self.cache.store(self.identity, image_bytes()))
        self.assertIsNone(self.cache.load(self.identity))
        self.assertIsNone(self.cache.load(None))
        self.assertFalse(self.cache.store(None, image_bytes()))

    def test_cache_filenames_are_hashes_and_invalidation_keeps_downloads_and_other_entries(self):
        downloads = self.directory / 'downloads'
        downloads.mkdir()
        movie = downloads / 'keep.mp4'
        movie.write_bytes(b'user downloaded bytes')
        other = 'youtube:second'
        self.assertTrue(self.cache.store('../../downloads/keep.mp4?token=secret', image_bytes()))
        self.assertTrue(self.cache.store(other, image_bytes('red')))
        names = [path.name for path in self.cache.root.iterdir()]
        self.assertTrue(all(len(name) == 70 and name.endswith('.cover') for name in names))
        self.cache.invalidate('../../downloads/keep.mp4?token=secret')
        self.assertEqual(self.cache.load(other), image_bytes('red'))
        self.assertEqual(movie.read_bytes(), b'user downloaded bytes')
        self.assertEqual(len(list(self.cache.root.iterdir())), 1)

    def test_same_identity_lock_double_check_avoids_duplicate_network_fetches(self):
        fetches = []
        gate = threading.Barrier(6)
        data = image_bytes()

        def worker(_):
            gate.wait(timeout=3)
            with self.cache.lock_for(self.identity):
                cached = self.cache.load(self.identity)
                if cached is None:
                    fetches.append(1)
                    self.assertTrue(self.cache.store(self.identity, data))
                    return data
                return cached

        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(worker, range(6)))
        self.assertEqual(results, [data] * 6)
        self.assertEqual(len(fetches), 1)

    def test_different_video_locks_do_not_block_one_another(self):
        one = self.cache.lock_for('youtube:one')
        self.assertIs(one, self.cache.lock_for('youtube:one'))
        with one:
            other = self.cache.lock_for('youtube:other')
            self.assertTrue(other.acquire(blocking=False))
            other.release()


if __name__ == '__main__':
    unittest.main()
