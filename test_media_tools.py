"""Exercise standalone tools with genuine loopback media, no live sites or user data."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image
from yt_dlp import YoutubeDL

import collector
from compatibility_encoder import probe_media
from media_tools import ExportCancelled, convert_video, download_clip, interval, save_artwork, verify_length
from path_manager import PathManager


URL = 'https://www.youtube.com/watch?v=example1234'


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def foreground(url, settings, *, pause, stop, emit, progress_emit):
    return collector.collect(url, settings, emit=emit, stop=stop, progress_emit=progress_emit, pause=pause)


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.assets = Path(tmp.name)
        cls.ffmpeg = collector.find_ffmpeg()
        cls.original = cls.assets / 'input.mp4'
        subprocess.run([cls.ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=160x90:rate=25:duration=5', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=5', '-c:v', 'mpeg4', '-c:a', 'aac',
                        '-movflags', '+faststart', str(cls.original)], check=True)
        Image.new('RGB', (130, 90), 'red').save(cls.assets / 'cover.png')
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=tmp.name))
        cls.addClassCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(server.shutdown)
        cls.host = 'http://127.0.0.1:%d/' % server.server_port

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = PathManager.for_parent(Path(tmp.name))
        self.paths.ensure()
        self.folder = self.paths.video_dir
        self.settings = collector.Settings(self.folder, download=True, hardware_encoding='cpu',
                                           data_directory=self.paths.data_dir)
        self.stop = threading.Event()
        self.item = dict(url=URL, quality='best', preview={'url': URL, 'platform': 'youtube', 'id': URL[-11:],
                         'title': '样片', 'duration': 5, 'thumbnail': self.host + 'cover.png'})

    def test_times(self):
        self.assertEqual(interval('1:02:03', '63:04', 4000), (3723, 3784))
        for start, end in [('1', '1'), ('5', '3'), ('', '2'), ('1', '6'), ('-1', '3'), ('1:60', '100')]:
            with self.assertRaises(ValueError):
                interval(start, end, 5)

    def test_local_copy_is_verified_and_source_unchanged(self):
        raw = self.original.read_bytes()
        user_file = self.folder / 'input [H.264].mp4'
        user_file.write_bytes(b'existing')
        events = []
        path = convert_video(self.original, self.settings, self.folder, self.stop, events.append)
        self.assertEqual(self.original.read_bytes(), raw)
        self.assertEqual(user_file.read_bytes(), b'existing')
        self.assertNotEqual(user_file, path)
        media = probe_media(path, self.ffmpeg)
        self.assertEqual((media['video_codec'], media['audio_codec']), ('h264', 'aac'))
        self.assertIn('verifying', [e['stage'] for e in events])
        self.assertFalse(self.paths.archive.exists())

    def test_explicit_cover_only_retains_existing_files(self):
        existing = self.folder / '样片.jpg'
        existing.write_bytes(b'original')
        with patch('media_tools.preview_video', side_effect=AssertionError):
            path = save_artwork(self.item, self.settings, self.folder, self.stop)
        self.assertEqual(existing.read_bytes(), b'original')
        with Image.open(path) as image:
            self.assertEqual((image.format, image.size), ('JPEG', (130, 90)))
        self.assertFalse(list(self.folder.glob('*.mp4')))
        self.assertFalse(self.paths.archive.exists())

    def test_cancel_before_io(self):
        self.stop.set()
        for operation, args in [(convert_video, (self.original, self.settings, self.folder, self.stop, print)),
                                (save_artwork, (self.item, self.settings, self.folder, self.stop)),
                                (download_clip, (self.item, self.settings, self.folder, (1, 4), self.stop, print))]:
            with self.assertRaises(ExportCancelled):
                operation(*args)
        self.assertFalse(list(self.folder.iterdir()))

    def test_rejects_full_length_response_and_discards_private_output(self):
        def full_video(url, settings, **kwargs):
            self.assertNotEqual(settings.data_directory, self.paths.data_dir)
            self.assertEqual(settings.clip_range, (1, 3))
            path = settings.output / 'not-a-clip.mp4'
            path.write_bytes(self.original.read_bytes())
            return {'items': [{'status': 'downloaded', 'confirmed_files': [str(path)]}]}

        with patch('media_tools.run_download', full_video), self.assertRaises(ValueError):
            download_clip(self.item, self.settings, self.folder, (1, 3), self.stop, lambda _: None)
        self.assertFalse(list(self.folder.iterdir()))
        self.assertFalse(self.paths.archive.exists())

    def test_hdr_clip_declined_before_reencoding(self):
        info = dict(id=URL[-11:], title='样片', duration=5, webpage_url=URL, extractor_key='Youtube',
                    extractor='youtube', formats=[dict(format_id='a', url=self.host + 'input.mp4',
                    vcodec='mpeg4', acodec='aac', height=90, width=160, ext='mp4', dynamic_range='HDR10')])
        with patch.object(YoutubeDL, 'extract_info', return_value=info), patch('media_tools.run_download', foreground):
            with self.assertRaisesRegex(ValueError, 'HDR'):
                download_clip(self.item, self.settings, self.folder, (1, 3), self.stop, lambda _: None)
        self.assertFalse(list(self.folder.iterdir()))

    def test_only_selected_segment_is_published_archive_and_full_file_untouched(self):
        self.paths.archive.write_bytes(b'youtube example1234\n')
        original = self.folder / '样片.mp4'
        original.write_bytes(b'user video')
        info = dict(id=URL[-11:], title='样片', duration=5, webpage_url=URL, extractor_key='Youtube',
                    extractor='youtube', formats=[dict(format_id='a', url=self.host + 'input.mp4',
                    vcodec='mpeg4', acodec='aac', height=90, width=160, ext='mp4')])
        with patch.object(YoutubeDL, 'extract_info', return_value=info), patch('media_tools.run_download', foreground):
            output = download_clip(self.item, self.settings, self.folder, (1, 3), self.stop, lambda _: None)
        verify_length(output, self.ffmpeg, 2, self.stop)
        self.assertIn('00-00-01_00-00-03', output.name)
        self.assertEqual(original.read_bytes(), b'user video')
        self.assertEqual(set(self.folder.iterdir()), {original, output})
        self.assertEqual(self.paths.archive.read_bytes(), b'youtube example1234\n')
        self.assertFalse(list(self.paths.reports.glob('*.json')))
