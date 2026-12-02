"""Exercise verification and archive ordering with real local media downloads."""
import copy
import functools
import http.server
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import collector
import media_validation
from media_validation import validate_media
from yt_dlp import YoutubeDL
from test_segmented_integration import TestServer


SOURCE = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class VerificationWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.served = self.root / 'served'
        self.served.mkdir()
        self.output = self.root / 'downloads'
        ffmpeg = collector.find_ffmpeg()
        if not ffmpeg:
            self.skipTest('FFmpeg is not installed')
        self.file = self.served / 'source.mp4'
        subprocess.run([ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=5',
                        '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '1',
                        '-c:v', 'libx264', '-c:a', 'aac', str(self.file)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    def collect(self, *, validation=None, **server_options):
        server = TestServer(delay=0, **server_options)
        self.addCleanup(server.close)
        # Exceed the range downloader's minimum size while preserving the MP4.
        server.payload = self.file.read_bytes() + bytes(2 * 1024 * 1024)
        url = server.url
        info = {'id': 'validation-test', 'title': 'Validation', 'extractor_key': 'Youtube',
                'extractor': 'youtube', 'formats': [
                    {'format_id': 'b', 'url': url, 'ext': 'mp4', 'height': 64,
                     'vcodec': 'avc1', 'acodec': 'mp4a'}]}
        events = []
        archive_states = []

        def verify_before_archive(path, ffmpeg):
            archive = self.output / 'archive.txt'
            archive_states.append(archive.read_text(encoding='utf-8') if archive.exists() else '')
            return (validation or validate_media)(path, ffmpeg)

        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)), \
                patch.object(media_validation, 'validate_media', side_effect=verify_before_archive):
            report = collector.collect(SOURCE, collector.Settings(output=self.output, interval=0, download=True),
                                       emit=lambda _: None, progress_emit=events.append)
        return report, events, archive_states

    def test_valid_file_is_verified_before_being_archived(self):
        report, events, archive_states = self.collect()
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        self.assertEqual(archive_states, [''])
        self.assertIn('youtube validation-test', (self.output / 'archive.txt').read_text(encoding='utf-8'))
        stages = [event['stage'] for event in events]
        self.assertIn('verifying', stages)
        self.assertLess(stages.index('verifying'), stages.index('downloaded'))
        self.assertTrue(Path(report['items'][0]['files'][0]).is_file())

    def test_managed_real_parallel_pause_and_continue_preserve_only_video_in_output(self):
        server = TestServer(delay=.006)
        self.addCleanup(server.close)
        server.payload = self.file.read_bytes() + bytes(4 * 1024 * 1024)
        paths = collector.default_paths(self.root / 'managed')
        options = collector.Settings(output=paths.video_dir, data_directory=paths.data_dir,
                                     interval=0, download=True, save_metadata=False)
        info = {'id': 'managed-pause-test', 'title': 'Managed pause', 'extractor_key': 'Youtube',
                'extractor': 'youtube', 'formats': [
                    {'format_id': 'b', 'url': server.url, 'ext': 'mp4', 'height': 64,
                     'vcodec': 'avc1', 'acodec': 'mp4a'}]}
        pause = threading.Event()

        def progress(event):
            if event.get('collector_transfer_mode') == 'segmented' and event.get('downloaded', 0) > 0:
                pause.set()

        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)):
            interrupted = collector.collect(SOURCE, options, emit=lambda _: None, pause=pause, progress_emit=progress)
        self.assertEqual(interrupted['counts'], {'paused': 1}, interrupted)
        self.assertEqual(list(paths.video_dir.iterdir()), [])
        range_files = list(paths.cache.rglob('part-[0-9][0-9][0-9][0-9]'))
        self.assertTrue(range_files)
        self.assertGreater(sum(p.stat().st_size for p in range_files), 0)
        self.assertFalse(paths.archive.exists())
        events = []
        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)):
            completed = collector.collect(SOURCE, options, emit=lambda _: None, progress_emit=events.append)
        self.assertEqual(completed['counts'], {'downloaded': 1}, completed)
        first_range = next(event for event in events if event.get('collector_transfer_mode') == 'segmented')
        self.assertGreater(first_range['downloaded'], 0)
        video, = paths.video_dir.iterdir()
        self.assertEqual(video.read_bytes(), server.payload)
        self.assertEqual(paths.archive.read_text(encoding='utf-8').splitlines(), ['youtube managed-pause-test'])
        self.assertFalse(list(paths.cache.rglob('*.vc-range')))
        self.assertFalse(paths.metadata.exists())

    def test_corrupt_file_fails_verification_and_is_not_archived(self):
        self.file.write_bytes(self.file.read_bytes()[:512])
        report, events, archive_states = self.collect()
        self.assertEqual(report['counts'], {'failed': 1}, report)
        self.assertEqual(archive_states, [''])
        archive = self.output / 'archive.txt'
        self.assertFalse(archive.exists() and 'youtube validation-test' in archive.read_text(encoding='utf-8'))
        stages = [event['stage'] for event in events]
        self.assertIn('verifying', stages)
        self.assertLess(stages.index('verifying'), stages.index('failed'))
        self.assertIn('校验失败', report['items'][0]['error'])
        self.assertIn('原文件或未完成分段已保留', report['items'][0]['hint'])
        self.assertTrue(list(self.output.rglob('*.mp4')), report)

    def test_ordinary_download_is_validated_before_being_archived(self):
        report, events, archive_states = self.collect(supports_range=False)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        self.assertEqual(archive_states, [''])
        self.assertIn('verifying', [event['stage'] for event in events])
        self.assertIn('youtube validation-test', (self.output / 'archive.txt').read_text(encoding='utf-8'))

    def test_failed_segment_attempt_followed_by_ordinary_download_is_validated(self):
        report, events, archive_states = self.collect(changed_etag_on_ranges=True)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        modes = [event.get('collector_transfer_mode') for event in events]
        self.assertIn('segmented', modes)
        self.assertIn('ordinary', modes)
        self.assertEqual(archive_states, [''])
        self.assertIn('verifying', [event['stage'] for event in events])

    def test_corrupt_ordinary_download_is_preserved_and_never_archived(self):
        self.file.write_bytes(self.file.read_bytes()[:512])
        report, events, archive_states = self.collect(supports_range=False)
        self.assertEqual(report['counts'], {'failed': 1}, report)
        self.assertEqual(archive_states, [''])
        self.assertIn('verifying', [event['stage'] for event in events])
        self.assertNotIn('downloaded', [event['stage'] for event in events])
        self.assertFalse((self.output / 'archive.txt').exists())
        self.assertTrue(list(self.output.rglob('*.mp4')))
        self.assertTrue(list(self.output.rglob('*.mp4.vc-verify-pending')))

    def test_corrupt_range_fallback_is_never_archived(self):
        self.file.write_bytes(self.file.read_bytes()[:512])
        report, events, archive_states = self.collect(changed_etag_on_ranges=True)
        self.assertEqual(report['counts'], {'failed': 1}, report)
        self.assertEqual(archive_states, [''])
        self.assertIn('ordinary', [event.get('collector_transfer_mode') for event in events])
        self.assertFalse((self.output / 'archive.txt').exists())

    def test_existing_ordinary_file_is_verified_again_after_validation_failure(self):
        def fail_validation(_path, _ffmpeg):
            raise media_validation.MediaValidationError('模拟校验失败')

        first, _, first_checks = self.collect(validation=fail_validation, supports_range=False)
        self.assertEqual(first['counts'], {'failed': 1}, first)
        self.assertEqual(first_checks, [''])
        second, events, second_checks = self.collect(supports_range=False)
        self.assertEqual(second['counts'], {'downloaded': 1}, second)
        self.assertEqual(second_checks, [''])
        self.assertIn('verifying', [event['stage'] for event in events])
        self.assertFalse(list(self.output.rglob('*.mp4.vc-verify-pending')))

    def test_hls_uses_native_fragments_and_is_verified_before_archive(self):
        ffmpeg = collector.find_ffmpeg()
        playlist = self.served / 'stream.m3u8'
        subprocess.run([ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-i', str(self.file),
                        '-c', 'copy', '-f', 'hls', '-hls_time', '0.2', '-hls_list_size', '0', str(playlist)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        requests = []

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requests.append((self.path, self.headers.get('Range')))
                return super().do_GET()

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0),
                 functools.partial(Handler, directory=str(self.served)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            info = {'id': 'hls-validation-test', 'title': 'HLS', 'extractor_key': 'Youtube',
                    'extractor': 'youtube', 'formats': [{
                        'format_id': 'hls', 'url': f'http://127.0.0.1:{server.server_port}/stream.m3u8',
                        'protocol': 'm3u8_native', 'ext': 'mp4', 'height': 64,
                        'vcodec': 'avc1', 'acodec': 'mp4a'}]}
            events, archive_states = [], []

            def verify_before_archive(path, executable):
                archive_states.append((self.output / 'archive.txt').exists())
                return validate_media(path, executable)

            with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)), \
                    patch.object(media_validation, 'validate_media', side_effect=verify_before_archive):
                report = collector.collect(SOURCE, collector.Settings(output=self.output, interval=0, download=True),
                                           emit=lambda _: None, progress_emit=events.append)
            self.assertEqual(report['counts'], {'downloaded': 1}, report)
            self.assertEqual(archive_states, [False])
            self.assertTrue(any(path.endswith('.ts') for path, _ in requests), requests)
            self.assertTrue(all(value is None for _, value in requests), requests)
            self.assertFalse(any(event.get('collector_transfer_mode') == 'segmented' for event in events))
            self.assertIn('verifying', [event['stage'] for event in events])
            self.assertIn('youtube hls-validation-test', (self.output / 'archive.txt').read_text(encoding='utf-8'))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_existing_segmented_file_is_verified_again_after_validation_failure(self):
        def fail_validation(_path, _ffmpeg):
            raise media_validation.MediaValidationError('模拟校验失败')

        first, _, first_checks = self.collect(validation=fail_validation)
        self.assertEqual(first['counts'], {'failed': 1}, first)
        self.assertEqual(first_checks, [''])
        second, events, second_checks = self.collect()
        self.assertEqual(second['counts'], {'downloaded': 1}, second)
        self.assertEqual(second_checks, [''])
        self.assertIn('verifying', [event['stage'] for event in events])

    def test_mixed_streams_trigger_validation_if_either_is_segmented(self):
        for video_ranges in (True, False):
            with self.subTest(video_ranges=video_ranges), tempfile.TemporaryDirectory() as temporary:
                self.output = Path(temporary)
                video_server = TestServer(supports_range=video_ranges, delay=0)
                audio_server = TestServer(supports_range=not video_ranges, delay=0)
                self.addCleanup(video_server.close)
                self.addCleanup(audio_server.close)
                payload = self.file.read_bytes() + bytes(2 * 1024 * 1024)
                video_server.payload = payload
                audio_server.payload = payload
                info = {'id': 'mixed-validation-test', 'title': 'Mixed', 'extractor_key': 'Youtube',
                        'extractor': 'youtube', 'formats': [
                            {'format_id': 'v', 'url': video_server.url, 'ext': 'mp4', 'height': 64,
                             'vcodec': 'avc1', 'acodec': 'none'},
                            {'format_id': 'a', 'url': audio_server.url, 'ext': 'mp4',
                             'vcodec': 'none', 'acodec': 'mp4a'}]}
                events = []
                with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)), \
                        patch.object(media_validation, 'validate_media', wraps=validate_media) as verify:
                    report = collector.collect(SOURCE, collector.Settings(output=self.output, interval=0, download=True),
                                               emit=lambda _: None, progress_emit=events.append)
                self.assertEqual(report['counts'], {'downloaded': 1}, report)
                self.assertEqual(verify.call_count, 1)
                self.assertIn('verifying', [event['stage'] for event in events])


if __name__ == '__main__':
    unittest.main()
