"""Editing-compatible collection with real local transfers, media and archive rules.

Only the remote extractor response is replaced. HTTP transfer, format selection,
postprocessing, codec inspection, decoding, reports and archive writes stay real.
"""
import copy
import json
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL

import collector
import media_validation
from compatibility_encoder import probe_media
from download_history import find_download
from test_segmented_integration import TestServer


SOURCE = 'https://www.youtube.com/watch?v=BaW_jenozKc'
VIDEO_ID = 'editing-workflow'


class EditingWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = collector.find_ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest('FFmpeg is not installed')
        cls.fixtures = tempfile.TemporaryDirectory(prefix='editing-fixtures-')
        cls.addClassCleanup(cls.fixtures.cleanup)
        cls.fixture_root = Path(cls.fixtures.name)
        encoded = subprocess.run([cls.ffmpeg, '-hide_banner', '-encoders'],
            capture_output=True, text=True, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        cls.non_h264_codec = 'av1' if 'libaom-av1' in encoded else 'vp9'
        cls.h264 = cls.make_fixture('h264.mp4', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p'], ['-c:a', 'aac'])
        video_options = (['-c:v', 'libaom-av1', '-cpu-used', '8', '-row-mt', '1', '-crf', '40', '-b:v', '0']
                         if cls.non_h264_codec == 'av1' else ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8'])
        cls.non_h264 = cls.make_fixture('non-h264.mp4', video_options + ['-pix_fmt', 'yuv420p'], ['-c:a', 'aac'])
        cls.opus = cls.make_fixture('h264-opus.mkv', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p'], ['-c:a', 'libopus'])
        assert probe_media(cls.non_h264, cls.ffmpeg)['video_codec'] == cls.non_h264_codec

    @classmethod
    def make_fixture(cls, name, video_options, audio_options):
        target = cls.fixture_root / name
        command = [cls.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                   '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=5',
                   '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '0.8',
                   *video_options, *audio_options, '-shortest']
        if target.suffix == '.mp4':
            command += ['-movflags', '+faststart']
        subprocess.run([*command, str(target)], check=True, capture_output=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return target

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='editing-workflow-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / 'downloads'
        self.settings = collector.Settings(output=self.output, download=True, interval=0,
            output_profile='editing', hardware_encoding='cpu', ffmpeg=self.ffmpeg)
        self.logs, self.events, self.archive_states, self.validation_paths = [], [], [], []
        self.servers = []

    @staticmethod
    def padded_mp4(data):
        length = 3 * 1024 * 1024
        return data + length.to_bytes(4, 'big') + b'free' + bytes(length - 8)

    def serve(self, source, *, padded=True, data=None):
        server = TestServer(delay=.001)
        self.addCleanup(server.close)
        self.servers.append(server)
        payload = Path(source).read_bytes() if data is None else data
        server.payload = self.padded_mp4(payload) if padded else payload
        return server

    @staticmethod
    def format_for(server, codec='avc1.64000a', audio='mp4a.40.2', ext='mp4', format_id='local'):
        return dict(format_id=format_id, url=server.url, ext=ext, width=160, height=90,
                    fps=5, vcodec=codec, acodec=audio)

    @staticmethod
    def info(formats):
        return dict(id=VIDEO_ID, title='本地 兼容工作流 100% 标题', uploader='Local fixture',
                    duration=.8, extractor_key='Youtube', extractor='youtube', formats=formats)

    def collect(self, formats, *, settings=None, pause=None, on_progress=None, validation=None):
        def progress(event):
            self.events.append(copy.deepcopy(event))
            if on_progress:
                on_progress(event)

        real_validation = media_validation.validate_media

        def verify_before_archive(path, ffmpeg):
            archive = self.output / 'archive.txt'
            self.archive_states.append(archive.read_text(encoding='utf-8') if archive.exists() else '')
            self.validation_paths.append(Path(path))
            return (validation or real_validation)(path, ffmpeg)

        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(self.info(formats))), \
                patch.object(media_validation, 'validate_media', side_effect=verify_before_archive):
            return collector.collect(SOURCE, settings or self.settings, emit=self.logs.append,
                                     progress_emit=progress, pause=pause)

    def completed(self, report, *, video_encoder=None, audio_encoder='copy'):
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        row = report['items'][0]
        final = Path(row['files'][0])
        self.assertEqual(row['confirmed_files'], [str(final)])
        self.assertEqual(final.suffix, '.mp4')
        actual = probe_media(final, self.ffmpeg)
        self.assertEqual((actual['video_codec'], actual['audio_codec'], actual['pixel_format']),
                         ('h264', 'aac', 'yuv420p'))
        self.assertEqual((actual['width'], actual['height']), (160, 90))
        self.assertEqual(row['output_profile'], 'editing')
        self.assertEqual(row['output_video_codec'], 'h264')
        self.assertEqual(row['output_audio_codec'], 'aac')
        if video_encoder is not None:
            self.assertEqual(row['output_video_encoder'], video_encoder)
        self.assertEqual(row['output_audio_encoder'], audio_encoder)
        metadata = json.loads(Path(row['metadata']).read_text(encoding='utf-8'))
        for key in ('output_profile', 'output_video_encoder', 'output_audio_encoder',
                    'output_video_codec', 'output_audio_codec'):
            self.assertEqual(metadata[key], row[key])
        archive = (self.output / 'archive.txt').read_text(encoding='utf-8')
        self.assertEqual(archive.count('youtube ' + VIDEO_ID), 1)
        history = find_download(self.output, 'youtube', VIDEO_ID, SOURCE)
        self.assertEqual(history['availability'], 'available')
        self.assertIn(str(final), history['files'])
        self.assertFalse(list(final.parent.glob('.vc-edit-*')))
        return final

    def assert_range_and_verification(self):
        segments = [event for event in self.events if event.get('collector_transfer_mode') == 'segmented']
        self.assertTrue(segments)
        self.assertTrue(all(len(event['collector_segments']) == 4 for event in segments))
        for event in segments:
            self.assertEqual(sum(part['downloaded'] for part in event['collector_segments']), event['downloaded'])
            self.assertEqual(sum(part['total'] for part in event['collector_segments']), event['total'])
        stages = [event['stage'] for event in self.events]
        self.assertLess(stages.index('verifying'), stages.index('downloaded'))
        self.assertTrue(self.archive_states)
        self.assertTrue(all(not text for text in self.archive_states))

    def test_compatible_avc_is_selected_without_reencoding_and_keeps_source_bytes(self):
        avc = self.serve(self.h264)
        other = self.serve(self.non_h264)
        other_codec = 'av01.0.04M.08' if self.non_h264_codec == 'av1' else 'vp9'
        report = self.collect([self.format_for(avc, format_id='avc'),
                               self.format_for(other, codec=other_codec, format_id='other')])
        final = self.completed(report, video_encoder='copy')
        self.assertEqual(final.read_bytes(), avc.payload)
        self.assertFalse(other.requests, 'The unused AV1 alternative must not be downloaded')
        self.assertGreaterEqual(avc.max_active, 2)
        self.assert_range_and_verification()

    def test_non_avc_source_is_reencoded_with_cpu_before_archive_and_metadata_success(self):
        source = self.serve(self.non_h264)
        report = self.collect([self.format_for(source, codec=self.non_h264_codec)])
        final = self.completed(report, video_encoder='libx264')
        self.assertNotEqual(final.read_bytes(), source.payload)
        self.assertTrue(any('CPU' in message and 'libx264' in message for message in self.logs))
        self.assert_range_and_verification()

    def test_auto_encoding_produces_actual_editing_compatible_output(self):
        source = self.serve(self.non_h264)
        report = self.collect([self.format_for(source, codec=self.non_h264_codec)],
                              settings=replace(self.settings, hardware_encoding='auto'))
        self.completed(report)
        self.assertIn(report['items'][0]['output_video_encoder'],
                      ('h264_nvenc', 'h264_qsv', 'h264_amf', 'libx264'))
        self.assert_range_and_verification()

    def elementary_video(self, path):
        result = subprocess.run([self.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-i', str(path), '-map', '0:v:0', '-c:v', 'copy', '-an',
            '-bsf:v', 'h264_mp4toannexb', '-f', 'h264', '-'], capture_output=True, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return result.stdout

    def test_incompatible_audio_is_converted_while_h264_video_packets_are_preserved(self):
        source = self.serve(self.opus, padded=False)
        report = self.collect([self.format_for(source, audio='opus', ext='mkv')],
                              settings=replace(self.settings, hardware_encoding='auto'))
        final = self.completed(report, video_encoder='copy', audio_encoder='aac')
        self.assertEqual(self.elementary_video(final), self.elementary_video(self.opus))
        self.assertEqual(self.archive_states, [''], 'Converted output must be decoded before archive commit')
        self.assertEqual(len(self.validation_paths), 1, 'The successfully converted output is decoded only once')
        self.assertTrue(self.validation_paths[0].name.startswith('.vc-edit-'))
        self.assertFalse(any(event.get('collector_transfer_mode') == 'segmented' for event in self.events))
        self.assertFalse(any('正在尝试显卡' in message for message in self.logs))

    def test_corrupt_source_cannot_be_successful_or_archived_and_download_is_preserved(self):
        data = self.non_h264.read_bytes()
        cut = data.index(b'mdat') + 32
        source = self.serve(self.non_h264, data=data[:cut])
        report = self.collect([self.format_for(source, codec=self.non_h264_codec)])
        self.assertEqual(report['counts'], {'failed': 1}, report)
        row = report['items'][0]
        self.assertFalse(row.get('confirmed_files'))
        self.assertFalse(row.get('files'))
        downloaded = list(Path(row['directory']).glob('*.mp4'))
        self.assertEqual(len(downloaded), 1)
        self.assertEqual(downloaded[0].read_bytes(), source.payload)
        self.assertFalse(list(Path(row['directory']).glob('.vc-edit-*')))
        archive = self.output / 'archive.txt'
        self.assertFalse(archive.exists() and VIDEO_ID in archive.read_text(encoding='utf-8'))
        self.assertEqual(self.events[-1]['stage'], 'failed')
        self.assertNotIn('downloaded', [event['stage'] for event in self.events])
        self.assertTrue(row.get('error'))

    def test_late_conversion_validation_failure_preserves_source_and_retry_archives_once(self):
        source = self.serve(self.non_h264)
        formats = [self.format_for(source, codec=self.non_h264_codec)]
        checked = []
        real_validate = media_validation.validate_media

        def reject_completed_temporary(path, ffmpeg):
            temporary = Path(path)
            self.assertTrue(temporary.name.startswith('.vc-edit-'))
            self.assertEqual(probe_media(temporary, ffmpeg)['video_codec'], 'h264')
            real_validate(temporary, ffmpeg)
            originals = [file for file in temporary.parent.glob('*.mp4') if file != temporary]
            self.assertEqual(len(originals), 1)
            self.assertEqual(originals[0].read_bytes(), source.payload)
            checked.append(originals[0])
            raise media_validation.MediaValidationError('校验失败：转换临时文件的最终检查被测试拒绝')

        failed = self.collect(formats, validation=reject_completed_temporary)
        self.assertEqual(failed['counts'], {'failed': 1}, failed)
        self.assertEqual(len(checked), 1)
        original = checked[0]
        self.assertEqual(original.read_bytes(), source.payload)
        self.assertEqual(probe_media(original, self.ffmpeg)['video_codec'], self.non_h264_codec)
        self.assertFalse(list(original.parent.glob('.vc-edit-*')))
        self.assertFalse(failed['items'][0].get('confirmed_files'))
        archive = self.output / 'archive.txt'
        self.assertFalse(archive.exists() and VIDEO_ID in archive.read_text(encoding='utf-8'))
        self.assertEqual(self.events[-1]['stage'], 'failed')
        self.events.clear()
        recovered = self.collect(formats)
        self.assertEqual(self.completed(recovered, video_encoder='libx264'), original)
        self.assertTrue(all(not text for text in self.archive_states))

    def test_metadata_only_never_constructs_a_conversion_processor(self):
        with patch('compatibility_encoder.EditingCompatibleMP4PP', side_effect=AssertionError('No encoding for metadata')) as processor:
            report = self.collect([], settings=replace(self.settings, download=False))
        processor.assert_not_called()
        self.assertEqual(report['counts'], {'metadata_saved': 1}, report)
        self.assertFalse((self.output / 'archive.txt').exists())
        self.assertFalse(list(self.output.rglob('*.mp4')))
        metadata = json.loads(Path(report['items'][0]['metadata']).read_text(encoding='utf-8'))
        self.assertEqual(metadata['output_profile'], 'editing')
        self.assertNotIn('output_video_encoder', metadata)

    def test_pause_at_processing_preserves_download_then_resume_converts_and_archives_once(self):
        source = self.serve(self.non_h264)
        formats = [self.format_for(source, codec=self.non_h264_codec)]
        pause = threading.Event()

        def pause_processing(event):
            if event['stage'] == 'processing':
                pause.set()

        first = self.collect(formats, pause=pause, on_progress=pause_processing)
        self.assertEqual(first['counts'], {'paused': 1}, first)
        row = first['items'][0]
        original = list(Path(row['directory']).glob('*.mp4'))
        self.assertEqual(len(original), 1)
        self.assertEqual(original[0].read_bytes(), source.payload)
        self.assertTrue(any(event.get('collector_transfer_mode') == 'segmented' for event in self.events))
        self.assertFalse(list(Path(row['directory']).glob('.vc-edit-*')))
        archive = self.output / 'archive.txt'
        self.assertFalse(archive.exists() and VIDEO_ID in archive.read_text(encoding='utf-8'))
        pause.clear()
        self.events.clear()
        resumed = self.collect(formats, pause=pause)
        final = self.completed(resumed, video_encoder='libx264')
        self.assertEqual(final, original[0])
        stages = [event['stage'] for event in self.events]
        self.assertLess(stages.index('verifying'), stages.index('downloaded'))
        self.assertTrue(self.archive_states)
        self.assertTrue(all(not text for text in self.archive_states))


if __name__ == '__main__':
    unittest.main()
