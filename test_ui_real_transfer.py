"""Integrated progress-strip checks driven by actual local HTTP/FFmpeg data.

Only the remote extractor response is replaced. Media transfer, Range splitting,
progress events, final decoding and the GUI event consumer all run normally.
"""
import copy
import hashlib
import subprocess
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL

import collector
from gui import App
from site_config import default_config
from test_segmented_integration import TestServer


SOURCE = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class RealTransferUiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vc-ui-transfer-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        ffmpeg = collector.find_ffmpeg()
        if not ffmpeg:
            self.skipTest('FFmpeg is not installed')
        source = self.directory / 'source.mp4'
        subprocess.run(
            [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
             '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=5',
             '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '0.6',
             '-c:v', 'libx264', '-c:a', 'aac', str(source)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.media = source.read_bytes()
        # A valid MP4 free box exceeds the engine's real 2 MiB threshold.
        free_size = 4 * 1024 * 1024
        self.padding = free_size.to_bytes(4, 'big') + b'free' + bytes(free_size - 8)
        self.root = tk.Tk()
        self.root.attributes('-alpha', 0)
        self.addCleanup(self.destroy_gui)
        # Isolate personal Cookie/proxy settings without replacing engine data.
        with patch('gui.load_config', return_value=default_config()):
            self.app = App(self.root)
        self.app.items['0'] = {
            'url': SOURCE,
            'preview': {'title': 'Real local media', 'uploader': 'Local test',
                        'duration': 0.6, 'platform': 'youtube', 'qualities': []},
        }
        self.app.tree.insert('', 'end', iid='0', values=('Real local media', '待下载'))
        self.app.tree.selection_set('0')
        self.root.geometry('1240x840')
        self.root.update()

    def destroy_gui(self):
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()

    def transfer(self, *, workers=4, supports_range=True, corrupt=False):
        server = TestServer(supports_range=supports_range, delay=0.012)
        self.addCleanup(server.close)
        server.payload = (self.media[:512] if corrupt else self.media) + self.padding
        info = {
            'id': 'real-ui-transfer', 'title': 'Real local media',
            'extractor_key': 'Youtube', 'extractor': 'youtube',
            'formats': [{'format_id': 'b', 'url': server.url, 'ext': 'mp4',
                         'height': 64, 'vcodec': 'avc1', 'acodec': 'mp4a'}],
        }
        snapshots = []
        render = self.app.show_progress

        def observe(event):
            render(event)
            self.root.update_idletasks()
            canvas = self.app.segment_canvas
            tracks = [tuple(canvas.coords(item)) for item in canvas.find_withtag('segment-track')]
            fills = [tuple(canvas.coords(item)) for item in canvas.find_withtag('segment-fill')]
            # Read the rendered strip geometry, independently of segment_values.
            rendered = []
            for left, _, right, _ in tracks:
                matching = [fill for fill in fills if abs(fill[0] - (left + 1)) < .01]
                rendered.append(100 * (matching[0][2] - matching[0][0]) / (right - left - 2)
                                if matching else 0)
            snapshots.append({
                'event': copy.deepcopy(event),
                'segments': list(self.app.segment_values),
                'rendered': rendered,
                'track_count': len(tracks),
                'strip_visible': bool(self.app.segment_row.winfo_ismapped()),
                'progress_visible': bool(self.app.progress.winfo_ismapped()),
                'title': self.app.progress_title.get(),
                'detail': self.app.progress_detail.get(),
                'summary': self.app.transfer_summary.get(),
                'percent': self.app.percent.get(),
                'progress': float(self.app.progress['value']),
                'mode': str(self.app.progress['mode']),
                'task': self.app.current_task.get(),
            })

        def deliver(event):
            # This is the same key decoration and queue path used by the worker.
            self.app.events.put(('progress', {**event, 'key': '0'}))
            self.app.poll()

        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)), \
                patch.object(self.app, 'show_progress', side_effect=observe) as spy:
            report = collector.collect(
                SOURCE, collector.Settings(output=self.directory / 'downloads',
                                           interval=0, download=True, segment_workers=workers),
                emit=self.app.log_event, progress_emit=deliver)
        self.app.poll()
        self.assertEqual(spy.call_count, len(snapshots))
        self.assertTrue(snapshots)
        return report, server, snapshots

    def assert_segmented_success(self, workers):
        report, server, snapshots = self.transfer(workers=workers)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        self.assertGreaterEqual(server.max_active, 2)
        transfers = [s for s in snapshots
                     if s['event'].get('collector_transfer_mode') == 'segmented']
        self.assertTrue(transfers)
        for snapshot in transfers:
            event = snapshot['event']
            expected = [(p['downloaded'], p['total']) for p in event['collector_segments']]
            self.assertEqual(len(expected), workers)
            self.assertEqual(snapshot['segments'], expected)
            self.assertEqual(sum(total for _, total in expected), len(server.payload))
            self.assertEqual(sum(done for done, _ in expected), event['downloaded'])
            self.assertEqual(event['total'], len(server.payload))
            self.assertEqual(snapshot['track_count'], workers)
            self.assertTrue(snapshot['strip_visible'])
            for index, (done, total) in enumerate(expected):
                self.assertAlmostEqual(snapshot['rendered'][index], 100 * done / total)
            self.assertAlmostEqual(snapshot['progress'], 100 * event['downloaded'] / event['total'])
            self.assertIn(f'{workers} 段', snapshot['summary'])
            self.assertEqual(snapshot['task'], 'Real local media')
        self.assertTrue(all(done == total for done, total in transfers[-1]['segments']))
        stages = [s['event']['stage'] for s in snapshots]
        self.assertLess(stages.index('verifying'), stages.index('downloaded'))
        verifying = next(s for s in snapshots if s['event']['stage'] == 'verifying')
        self.assertIn('正在校验视频', verifying['title'])
        self.assertIn('检查音画完整性', verifying['detail'])
        self.assertEqual(verifying['mode'], 'indeterminate')
        self.assertEqual(verifying['segments'], [])
        self.assertEqual(snapshots[-1]['percent'], '100%')
        self.assertEqual(snapshots[-1]['mode'], 'determinate')
        final = Path(report['items'][0]['files'][0])
        self.assertEqual(hashlib.sha256(final.read_bytes()).digest(),
                         hashlib.sha256(server.payload).digest())
        self.assertIn('最终视频音画校验通过。', self.app.logs)

    def test_four_real_ranges_reach_integrated_strip_and_decode(self):
        self.assert_segmented_success(4)

    def test_sixteen_real_ranges_reach_independent_strip_sections(self):
        self.assert_segmented_success(16)

    def test_real_ordinary_fallback_never_displays_segment_progress(self):
        report, server, snapshots = self.transfer(supports_range=False)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        transfers = [s for s in snapshots if s['event']['stage'] == 'downloading']
        self.assertTrue(any(s['event'].get('collector_transfer_mode') == 'ordinary' for s in transfers))
        self.assertTrue(all(s['segments'] == [] for s in snapshots))
        self.assertTrue(all(not s['strip_visible'] and not s['track_count'] for s in snapshots))
        self.assertTrue(all(s['progress_visible'] for s in snapshots))
        self.assertTrue(all(not s['event'].get('collector_segments') for s in snapshots))
        ordinary = [s for s in transfers if s['event'].get('collector_transfer_mode') == 'ordinary']
        self.assertTrue(all('常规下载' in s['summary'] for s in ordinary))
        self.assertIn('verifying', [s['event']['stage'] for s in snapshots])
        self.assertEqual(snapshots[-1]['percent'], '100%')
        final = Path(report['items'][0]['files'][0])
        self.assertEqual(final.read_bytes(), server.payload)

    def test_real_corrupt_media_failure_is_displayed_and_not_archived(self):
        report, _, snapshots = self.transfer(corrupt=True)
        self.assertEqual(report['counts'], {'failed': 1}, report)
        stages = [s['event']['stage'] for s in snapshots]
        self.assertIn('verifying', stages)
        self.assertNotIn('downloaded', stages)
        self.assertLess(stages.index('verifying'), stages.index('failed'))
        self.assertIn('失败', snapshots[-1]['title'])
        self.assertIn('文件校验未通过', snapshots[-1]['detail'])
        self.assertIn('已保留', snapshots[-1]['detail'])
        self.assertTrue(any('校验失败' in message for message in self.app.logs))
        self.assertEqual(snapshots[-1]['segments'], [])
        self.assertFalse(snapshots[-1]['strip_visible'])
        self.assertFalse(snapshots[-1]['track_count'])
        self.assertNotEqual(snapshots[-1]['percent'], '100%')
        archive = self.directory / 'downloads' / 'archive.txt'
        self.assertFalse(archive.exists() and 'youtube real-ui-transfer' in archive.read_text(encoding='utf-8'))
        self.assertTrue(list((self.directory / 'downloads').rglob('*.mp4')))


if __name__ == '__main__':
    unittest.main()
