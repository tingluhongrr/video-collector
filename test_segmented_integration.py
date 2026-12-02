"""Local HTTP integration checks for parallel, resumable media downloads."""
import hashlib
import http.server
import multiprocessing
import random
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from media_downloader import VideoDownloader


PAYLOAD = random.Random(428).randbytes(4 * 1024 * 1024 + 4864)


def download(url, target, events=None):
    options = {'quiet': True, 'no_warnings': True, 'cachedir': False,
               'continuedl': True, 'retries': 3, 'socket_timeout': 5,
               'collector_segmented': True, 'collector_segment_workers': 4,
               'collector_segment_min_size': 1}
    if events is not None:
        options['progress_hooks'] = [lambda value: events.append(dict(value))]
    info = {'url': url, 'protocol': 'http', 'ext': 'mp4', 'format_id': 'local'}
    with VideoDownloader(options) as downloader:
        return downloader.dl(str(target), info)


def child_download(url, target):
    download(url, target)


class TestServer:
    def __init__(self, *, supports_range=True, etag='"local-v1"', malformed=False,
                 disconnect_once=False, changed_etag_on_ranges=False, conditional_error=None, delay=0.001):
        self.supports_range = supports_range
        self.etag = etag
        self.malformed = malformed
        self.disconnect_once = disconnect_once
        self.changed_etag_on_ranges = changed_etag_on_ranges
        self.conditional_error = conditional_error
        self.payload = PAYLOAD
        self.delay = delay
        self.requests = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        state = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                payload = state.payload
                requested = self.headers.get('Range')
                match = re.fullmatch(r'bytes=(\d+)-(\d*)', requested or '')
                start = int(match[1]) if match and state.supports_range else 0
                end = min(int(match[2]) if match and match[2] else len(payload) - 1,
                          len(payload) - 1) if match and state.supports_range else len(payload) - 1
                with state.lock:
                    state.requests.append((requested, self.headers.get('If-Range')))
                    state.active += 1
                    state.max_active = max(state.max_active, state.active)
                    cut = bool(state.disconnect_once and match and end > start)
                    if cut:
                        state.disconnect_once = False
                try:
                    if state.conditional_error and self.headers.get('If-Match'):
                        self.send_response(state.conditional_error)
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                    self.send_response(206 if match and state.supports_range else 200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Content-Length', str(end - start + 1))
                    if state.etag:
                        response_etag = '"changed-mid-transfer"' if state.changed_etag_on_ranges and end > start and match else state.etag
                        self.send_header('ETag', response_etag)
                    if match and state.supports_range:
                        wrong_start = start + 1 if state.malformed else start
                        self.send_header('Content-Range', f'bytes {wrong_start}-{end}/{len(payload)}')
                    self.end_headers()
                    limit = min(end + 1, start + 32768) if cut else end + 1
                    for offset in range(start, limit, 16384):
                        self.wfile.write(payload[offset:min(offset + 16384, limit)])
                        self.wfile.flush()
                        if state.delay:
                            time.sleep(state.delay)
                    if cut:
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.close_connection = True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with state.lock:
                        state.active -= 1

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/video.mp4'

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class SegmentedIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.target = Path(self.temp.name) / 'video.mp4'

    def make_server(self, **kwargs):
        server = TestServer(**kwargs)
        self.addCleanup(server.close)
        return server

    def assert_payload(self):
        self.assertTrue(self.target.is_file())
        self.assertEqual(hashlib.sha256(self.target.read_bytes()).digest(),
                         hashlib.sha256(PAYLOAD).digest())

    def test_parallel_ranges_report_progress_and_join_exactly(self):
        server = self.make_server()
        events = []
        download(server.url, self.target, events)
        self.assert_payload()
        ranged = [value for value, _ in server.requests if value]
        self.assertGreaterEqual(len(ranged), 4, server.requests)
        self.assertGreaterEqual(server.max_active, 2, server.requests)
        self.assertTrue(any(e.get('status') == 'downloading' and e.get('downloaded_bytes', 0) > 0
                            and e.get('total_bytes') == len(PAYLOAD) for e in events), events)
        self.assertTrue(any(e.get('status') == 'finished' for e in events), events)
        segmented = [e for e in events if e.get('collector_transfer_mode') == 'segmented']
        self.assertTrue(segmented, events)
        for event in segmented:
            segments = event['collector_segments']
            self.assertEqual(len(segments), 4)
            self.assertEqual(sum(item['total'] for item in segments), len(PAYLOAD))
            self.assertEqual(sum(item['downloaded'] for item in segments), event['downloaded_bytes'])
            self.assertTrue(all(0 <= item['downloaded'] <= item['total'] for item in segments))
        self.assertTrue(all(item['downloaded'] == item['total']
                            for item in segmented[-1]['collector_segments']))

    def test_server_without_ranges_falls_back_to_normal_download(self):
        server = self.make_server(supports_range=False)
        events = []
        download(server.url, self.target, events)
        self.assert_payload()
        self.assertTrue(any(value is None for value, _ in server.requests), server.requests)
        self.assertFalse(any(e.get('collector_transfer_mode') == 'segmented' for e in events))
        self.assertTrue(any(e.get('collector_transfer_mode') == 'ordinary'
                            and e.get('collector_segments') == [] for e in events), events)

    def test_missing_or_weak_etag_uses_normal_download(self):
        for etag in (None, 'W/"weak"'):
            with self.subTest(etag=etag), tempfile.TemporaryDirectory() as temporary:
                server = self.make_server(etag=etag)
                target = Path(temporary) / 'ordinary.mp4'
                download(server.url, target)
                self.assertEqual(target.read_bytes(), PAYLOAD)
                self.assertTrue(any(value is None for value, _ in server.requests), server.requests)

    def test_invalid_content_range_falls_back_safely(self):
        server = self.make_server(malformed=True)
        download(server.url, self.target)
        self.assert_payload()
        self.assertTrue(any(value is None for value, _ in server.requests), server.requests)

    def test_etag_change_during_transfer_falls_back_safely(self):
        server = self.make_server(changed_etag_on_ranges=True)
        events = []
        download(server.url, self.target, events)
        self.assert_payload()
        self.assertTrue(any(value is None for value, _ in server.requests), server.requests)
        modes = [e.get('collector_transfer_mode') for e in events]
        self.assertIn('segmented', modes)
        self.assertIn('ordinary', modes)
        self.assertLess(modes.index('segmented'), modes.index('ordinary'))
        self.assertEqual(events[modes.index('ordinary')]['collector_segments'], [])

    def test_conditional_range_rejected_falls_back_safely(self):
        for status in (412, 416):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as temporary:
                server = self.make_server(conditional_error=status)
                target = Path(temporary) / 'conditional.mp4'
                download(server.url, target)
                self.assertEqual(target.read_bytes(), PAYLOAD)
                self.assertTrue(any(value is None for value, _ in server.requests), server.requests)
                self.assertFalse(Path(str(target) + '.vc-range').exists())

    def test_disconnected_range_is_retried_without_corruption(self):
        server = self.make_server(disconnect_once=True)
        download(server.url, self.target)
        self.assert_payload()
        self.assertFalse(server.disconnect_once, server.requests)

    def stale_ranges(self):
        folder = Path(str(self.target) + '.vc-range')
        folder.mkdir()
        (folder / 'manifest.json').write_text('{}', encoding='utf-8')
        (folder / 'manifest.tmp').write_text('{}', encoding='utf-8')
        (folder / 'part-0000').write_bytes(b'old partial data')
        return folder

    def test_successful_ordinary_fallback_cleans_old_interrupted_ranges(self):
        folder = self.stale_ranges()
        server = self.make_server(supports_range=False, delay=0)
        download(server.url, self.target)
        self.assert_payload()
        self.assertFalse(folder.exists())

    def test_ordinary_fallback_keeps_unowned_files_in_range_directory(self):
        folder = self.stale_ranges()
        unowned = folder / 'notes.txt'
        unowned.write_bytes(b'user notes')
        server = self.make_server(supports_range=False, delay=0)
        download(server.url, self.target)
        self.assert_payload()
        self.assertEqual(unowned.read_bytes(), b'user notes')
        self.assertFalse((folder / 'part-0000').exists())
        self.assertFalse((folder / 'manifest.json').exists())

    def test_failed_ordinary_fallback_keeps_interrupted_ranges(self):
        from yt_dlp.downloader.http import HttpFD

        folder = self.stale_ranges()
        server = self.make_server(supports_range=False, delay=0)
        with patch.object(HttpFD, 'real_download', return_value=False):
            result = download(server.url, self.target)
        self.assertFalse(result[0])
        self.assertEqual((folder / 'part-0000').read_bytes(), b'old partial data')
        self.assertTrue((folder / 'manifest.json').is_file())

    def interrupt_transfer(self, server):
        process = multiprocessing.get_context('spawn').Process(
            target=child_download, args=(server.url, str(self.target)))
        process.start()
        try:
            deadline = time.monotonic() + 15
            folder = Path(str(self.target) + '.vc-range')
            while time.monotonic() < deadline:
                sizes = [p.stat().st_size for p in folder.glob('part-*')] if folder.exists() else []
                if sum(sizes) >= 131072 and not self.target.exists():
                    break
                if not process.is_alive():
                    self.fail(f'transfer exited before interruption: {process.exitcode}')
                time.sleep(0.02)
            else:
                self.fail('transfer never created reusable partial ranges')
            process.terminate()
            process.join(5)
            saved = {int(p.name[-4:]): p.stat().st_size for p in folder.glob('part-*')}
            return saved
        finally:
            if process.is_alive():
                process.terminate()
            process.join(5)

    def test_terminated_transfer_resumes_saved_ranges(self):
        server = self.make_server(delay=0.01)
        saved = self.interrupt_transfer(server)
        expected_offsets = {len(PAYLOAD) * index // 4 + size
                            for index, size in saved.items()
                            if size and size < len(PAYLOAD) * (index + 1) // 4 - len(PAYLOAD) * index // 4}
        self.assertTrue(expected_offsets, saved)
        with server.lock:
            before = len(server.requests)
        events = []
        download(server.url, self.target, events)
        self.assert_payload()
        segmented = [e for e in events if e.get('collector_transfer_mode') == 'segmented']
        self.assertTrue(segmented, events)
        self.assertEqual([item['downloaded'] for item in segmented[0]['collector_segments']],
                         [saved.get(index, 0) for index in range(4)])
        with server.lock:
            resumed = server.requests[before:]
        resumed_offsets = {int(match[1]) for value, _ in resumed
                           if value and (match := re.match(r'bytes=(\d+)-', value))}
        self.assertTrue(expected_offsets & resumed_offsets, (saved, resumed))

    def test_changed_resource_discards_old_ranges_before_resume(self):
        server = self.make_server(delay=0.01)
        saved = self.interrupt_transfer(server)
        self.assertTrue(any(saved.values()), saved)
        server.payload = bytes(value ^ 0xff for value in PAYLOAD)
        server.etag = '"local-v2"'
        with server.lock:
            before = len(server.requests)
        download(server.url, self.target)
        self.assertEqual(self.target.read_bytes(), server.payload)
        with server.lock:
            resumed = server.requests[before:]
        range_offsets = {int(match[1]) for value, _ in resumed
                         if value and (match := re.match(r'bytes=(\d+)-', value))}
        starts = {len(PAYLOAD) * i // 4 for i in range(4)}
        self.assertTrue(starts.issubset(range_offsets), resumed)


if __name__ == '__main__':
    unittest.main()
