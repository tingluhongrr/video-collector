"""Check progress events across the collector's real download workflow."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL

import collector
from test_segmented_integration import PAYLOAD, TestServer


SOURCE = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class SegmentedProgressWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)

    @staticmethod
    def info(url):
        return {'id': 'segment-progress', 'title': 'Segment progress', 'extractor_key': 'Youtube',
                'extractor': 'youtube', 'formats': [{'format_id': 'b', 'url': url, 'ext': 'mp4',
                                                   'height': 64, 'vcodec': 'avc1', 'acodec': 'mp4a'}]}

    def run_transfer(self, **server_options):
        server = TestServer(**server_options)
        self.addCleanup(server.close)
        events = []
        # TestServer provides random payload, so decoding is outside this test's scope.
        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(self.info(server.url))), \
                patch('media_validation.validate_media'):
            report = collector.collect(SOURCE, collector.Settings(output=self.output, interval=0, download=True),
                                       emit=lambda _: None, progress_emit=events.append)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        self.assertEqual(Path(report['items'][0]['files'][0]).read_bytes(), PAYLOAD)
        return server, [event for event in events if event['stage'] == 'downloading']

    def test_collector_forwards_real_segment_progress(self):
        server, events = self.run_transfer(delay=0.002)
        segmented = [e for e in events if e.get('collector_transfer_mode') == 'segmented']
        self.assertTrue(segmented, events)
        self.assertGreaterEqual(server.max_active, 2)
        for event in segmented:
            segments = event['collector_segments']
            self.assertEqual(len(segments), 4)
            self.assertEqual(sum(s['total'] for s in segments), len(PAYLOAD))
            self.assertEqual(sum(s['downloaded'] for s in segments), event['downloaded'])
            self.assertEqual(event['total'], len(PAYLOAD))
            self.assertTrue(all(0 <= s['downloaded'] <= s['total'] for s in segments))
        self.assertTrue(all(s['downloaded'] == s['total'] for s in segmented[-1]['collector_segments']))

    def test_server_without_ranges_reports_ordinary_download(self):
        server, events = self.run_transfer(supports_range=False, delay=0)
        self.assertTrue(any(not requested for requested, _ in server.requests))
        self.assertTrue(events)
        self.assertTrue(any(e.get('collector_transfer_mode') == 'ordinary' for e in events), events)
        self.assertTrue(all(e.get('collector_transfer_mode') in ('checking', 'ordinary') for e in events), events)
        self.assertTrue(all(not e.get('collector_segments') for e in events), events)

    def test_mode_and_filename_changes_are_not_hidden_by_progress_throttle(self):
        events = []
        emitted = [
            {'status': 'downloading', 'filename': 'video.mp4', 'downloaded_bytes': 20,
             'total_bytes': 100, 'collector_transfer_mode': 'segmented',
             'collector_segments': [{'downloaded': 20, 'total': 100}]},
            {'status': 'downloading', 'filename': 'video.mp4', 'downloaded_bytes': 5,
             'total_bytes': 100, 'collector_transfer_mode': 'ordinary'},
            {'status': 'downloading', 'filename': 'audio.m4a', 'downloaded_bytes': 2,
             'total_bytes': 100, 'collector_transfer_mode': 'ordinary'},
        ]

        def fake_download(ydl, _info, download=True):
            for event in emitted:
                ydl.params['progress_hooks'][0](dict(event))
            raise RuntimeError('end of simulated transfer')

        with patch.object(YoutubeDL, 'extract_info', return_value=self.info('http://127.0.0.1/video')), \
                patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=fake_download), \
                patch.object(collector.time, 'monotonic', return_value=100):
            collector.collect(SOURCE, collector.Settings(output=self.output, interval=0, download=True),
                              emit=lambda _: None, progress_emit=events.append)
        transfers = [event for event in events if event['stage'] == 'downloading']
        self.assertEqual([(e['filename'], e['collector_transfer_mode']) for e in transfers],
                         [('video.mp4', 'segmented'), ('video.mp4', 'ordinary'), ('audio.m4a', 'ordinary')])
        self.assertFalse(transfers[1]['collector_segments'])


if __name__ == '__main__':
    unittest.main()
