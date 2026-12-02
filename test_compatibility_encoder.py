"""Real media and failure-safety checks for the editing output processor."""
import hashlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL
from yt_dlp.utils import PostProcessingError

from collector import find_ffmpeg
from compatibility_encoder import EditingCompatibleMP4PP, _run_process, probe_media
from media_validation import validate_media


class PauseRequested(Exception):
    pass


class CompatibilityEncoderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = find_ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest('FFmpeg is not installed')

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vc-edit-test-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.logs = []
        owner = self
        class Log:
            def debug(self, message): owner.logs.append(message)
            def warning(self, message): owner.logs.append(message)
            def error(self, message): owner.logs.append(message)
        self.downloader = YoutubeDL({'ffmpeg_location': self.ffmpeg, 'quiet': True,
                                     'logger': Log(), 'noprogress': True})
        self.addCleanup(self.downloader.close)

    def media(self, name='source.webm', *, video='libvpx-vp9', audio='libopus', odd=False,
              transfer=None, ten_bit=False):
        target = self.directory / name
        command = [self.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                   '-f', 'lavfi', '-i', 'testsrc=size=161x91:rate=5' if odd else 'testsrc2=size=160x90:rate=5']
        if audio:
            command.extend(['-f', 'lavfi', '-i', 'sine=frequency=440'])
        command.extend(['-t', '0.6', '-c:v', video])
        if video == 'libaom-av1':
            command.extend(['-cpu-used', '8', '-crf', '40', '-b:v', '0'])
        if odd:
            command.extend(['-pix_fmt', 'yuv444p'])
        elif ten_bit:
            command.extend(['-pix_fmt', 'yuv420p10le'])
        if transfer:
            primaries, matrix = ('bt709', 'bt709') if transfer == 'bt709' else ('bt2020', 'bt2020nc')
            command.extend(['-vf', f'setparams=color_primaries={primaries}:color_trc={transfer}:colorspace={matrix}'])
        if audio:
            command.extend(['-c:a', audio])
        command.append(str(target))
        result = subprocess.run(command, capture_output=True, text=True,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        return target

    def processor(self, hardware='cpu'):
        return EditingCompatibleMP4PP(self.downloader, hardware_encoding=hardware)

    @staticmethod
    def info(path, **extra):
        return {'filepath': str(path), 'ext': path.suffix[1:], **extra}

    def assert_compatible(self, path):
        media = probe_media(path, self.ffmpeg)
        self.assertEqual(media['video_codec'], 'h264')
        self.assertEqual(media['pixel_format'], 'yuv420p')
        self.assertTrue(all(codec == 'aac' for codec in media['audio_codecs']))
        validate_media(path, self.ffmpeg)

    def test_already_compatible_mp4_is_kept_byte_for_byte(self):
        source = self.media('compatible.mp4', video='libx264', audio='aac')
        before = source.read_bytes()
        pp = self.processor('auto')
        with patch.object(pp, '_encode', side_effect=AssertionError('must not transcode')):
            deleted, info = pp.run(self.info(source))
        self.assertEqual(deleted, [])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(info['output_video_encoder'], 'copy')
        self.assertEqual(info['output_audio_encoder'], 'copy')

    def test_real_av1_is_detected_despite_h264_extractor_label_and_converted(self):
        source = self.media('av1.mp4', video='libaom-av1', audio='aac')
        self.assertEqual(probe_media(source, self.ffmpeg)['video_codec'], 'av1')
        _, info = self.processor().run(self.info(source, vcodec='avc1', acodec='mp4a'))
        self.assertEqual(info['output_video_encoder'], 'libx264')
        self.assertEqual(info['output_audio_encoder'], 'copy')
        self.assertEqual(info['output_video_codec'], 'h264')
        self.assert_compatible(source)

    def test_vp9_opus_is_converted_and_source_only_marked_for_deletion_after_success(self):
        source = self.media()
        before = source.read_bytes()
        deleted, info = self.processor().run(self.info(source))
        self.assertEqual(deleted, [str(source)])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(info['output_audio_encoder'], 'aac')
        self.assert_compatible(source.with_suffix('.mp4'))
        self.assertFalse(list(source.parent.glob('.vc-edit-*')))

    def test_only_incompatible_audio_is_encoded_and_video_stream_is_copied(self):
        source = self.media('audio.mkv', video='libx264', audio='libopus')
        pp = self.processor('auto')
        with patch.object(pp, '_encoder_names', side_effect=AssertionError('no video encoding needed')):
            _, info = pp.run(self.info(source))
        self.assertEqual(info['output_video_encoder'], 'copy')
        self.assertEqual(info['output_audio_encoder'], 'aac')
        self.assert_compatible(source.with_suffix('.mp4'))

    def test_silent_video_remains_silent(self):
        source = self.media('silent.webm', audio=None)
        _, info = self.processor().run(self.info(source))
        self.assertEqual(info['output_audio_codec'], 'none')
        self.assertIsNone(info['output_audio_encoder'])
        self.assertEqual(probe_media(source.with_suffix('.mp4'), self.ffmpeg)['audio_codecs'], [])
        self.assert_compatible(source.with_suffix('.mp4'))

    def test_gpu_runtime_failure_falls_back_to_real_cpu_encode(self):
        source = self.media()
        before = source.read_bytes()
        pp = self.processor('auto')
        original = pp._encode
        attempted = []
        def encode(*args):
            encoder = args[2]
            attempted.append(encoder)
            self.assertEqual(source.read_bytes(), before)
            if encoder == 'h264_nvenc':
                raise PostProcessingError('test: driver cannot initialize')
            return original(*args)
        with patch.object(pp, '_encoder_names', return_value={'h264_nvenc'}), patch.object(pp, '_encode', side_effect=encode):
            _, info = pp.run(self.info(source))
        self.assertEqual(attempted, ['h264_nvenc', 'libx264'])
        self.assertEqual(info['output_video_encoder'], 'libx264')
        self.assertFalse(info['output_hardware_encoding'])
        self.assertTrue(any('回退' in message for message in self.logs))
        self.assert_compatible(source.with_suffix('.mp4'))

    def test_failed_conversion_preserves_source_and_removes_only_owned_temporary(self):
        source = self.media('source.mp4', video='libaom-av1', audio='aac')
        before = source.read_bytes()
        pp = self.processor()
        with patch.object(pp, '_encode', side_effect=PostProcessingError('test: conversion failed')):
            with self.assertRaisesRegex(PostProcessingError, '原下载文件已保留'):
                pp.run(self.info(source))
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse(list(self.directory.glob('.vc-edit-*')))

    def test_existing_non_source_target_is_not_overwritten(self):
        source = self.media()
        target = source.with_suffix('.mp4')
        target.write_bytes(b'existing personal video')
        before = source.read_bytes()
        with self.assertRaisesRegex(PostProcessingError, '目标 MP4 已存在'):
            self.processor().run(self.info(source))
        self.assertEqual(target.read_bytes(), b'existing personal video')
        self.assertEqual(source.read_bytes(), before)

    def test_pause_escapes_unchanged_without_gpu_fallback_and_cleans_temporary(self):
        source = self.media()
        before = source.read_bytes()
        pp = self.processor('auto')
        def pause(*_args):
            raise PauseRequested('paused')
        with patch.object(pp, '_encoder_names', return_value={'h264_nvenc'}), patch.object(pp, '_encode', side_effect=pause) as encode:
            with self.assertRaises(PauseRequested):
                pp.run(self.info(source))
        self.assertEqual(encode.call_count, 1)
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse(list(self.directory.glob('.vc-edit-*')))

    def test_subprocess_is_terminated_when_pause_callback_raises(self):
        started = time.monotonic()
        processes = []
        popen = subprocess.Popen
        def capture(*args, **kwargs):
            child = popen(*args, **kwargs)
            processes.append(child)
            return child
        def check_pause():
            if time.monotonic() - started >= .2:
                raise PauseRequested('paused')
        with patch('compatibility_encoder.subprocess.Popen', side_effect=capture):
            with self.assertRaises(PauseRequested):
                _run_process([sys.executable, '-c', 'import time; time.sleep(10)'], check_pause)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].poll())

    def test_odd_dimensions_are_padded_by_at_most_one_pixel(self):
        source = self.media('odd.mkv', video='libx264', audio=None, odd=True)
        self.assertEqual((probe_media(source, self.ffmpeg)['width'], probe_media(source, self.ffmpeg)['height']), (161, 91))
        _, info = self.processor().run(self.info(source))
        self.assertEqual((info['output_width'], info['output_height']), (162, 92))
        self.assert_compatible(source.with_suffix('.mp4'))

    def test_probe_rejects_invalid_media_without_ffprobe(self):
        source = self.directory / 'invalid.mp4'
        source.write_bytes(b'not a video')
        with self.assertRaises(PostProcessingError):
            probe_media(source, self.ffmpeg)
        self.assertEqual(source.read_bytes(), b'not a video')

    def test_hdr_reencoding_is_refused_before_any_encoder_and_preserves_source(self):
        for transfer in ('smpte2084', 'arib-std-b67'):
            with self.subTest(transfer=transfer):
                source = self.media(f'hdr-{transfer}.webm', transfer=transfer, ten_bit=True)
                self.assertEqual(probe_media(source, self.ffmpeg)['color_transfer'], transfer)
                before = source.read_bytes()
                pp = self.processor('auto')
                with patch.object(pp, '_encoder_names', side_effect=AssertionError('HDR must fail before GPU discovery')), \
                        patch.object(pp, '_encode', side_effect=AssertionError('HDR must not be encoded')):
                    with self.assertRaisesRegex(PostProcessingError, 'HDR.*保留原编码.*原下载文件已保留'):
                        pp.run(self.info(source))
                self.assertEqual(source.read_bytes(), before)
                self.assertFalse(source.with_suffix('.mp4').exists())
                self.assertFalse(list(self.directory.glob('.vc-edit-*')))

    def test_sdr_ten_bit_video_can_still_use_editing_conversion(self):
        source = self.media('sdr-tenbit.webm', transfer='bt709', ten_bit=True)
        self.assertEqual(probe_media(source, self.ffmpeg)['pixel_format'], 'yuv420p10le')
        _, info = self.processor().run(self.info(source))
        self.assertEqual(info['output_color_transfer'], 'bt709')
        self.assert_compatible(source.with_suffix('.mp4'))

    def test_existing_compatible_hdr_h264_stream_is_copied_without_colour_change(self):
        source = self.media('hdr-h264.mp4', video='libx264', audio='aac', transfer='smpte2084')
        before = source.read_bytes()
        with patch.object(EditingCompatibleMP4PP, '_encode', side_effect=AssertionError('already-compatible HDR must not encode')):
            _, info = self.processor().run(self.info(source))
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(info['output_video_encoder'], 'copy')
        self.assertEqual(info['output_color_transfer'], 'smpte2084')

    def test_actual_container_is_checked_even_when_suffix_is_mp4(self):
        original = self.media('disguised.mkv', video='libx264', audio='aac')
        source = original.with_suffix('.mp4')
        original.rename(source)
        self.assertIn('matroska', probe_media(source, self.ffmpeg)['container'])
        before = source.read_bytes()
        _, info = self.processor().run(self.info(source))
        self.assertNotEqual(source.read_bytes(), before)
        self.assertIn('mp4', probe_media(source, self.ffmpeg)['container'].split(','))
        self.assertEqual(info['output_video_encoder'], 'copy')
        self.assertEqual(info['output_audio_encoder'], 'copy')

    def test_full_decode_failure_preserves_source_and_does_not_mark_validated(self):
        source = self.media('validate-fail.mp4', video='libaom-av1', audio='aac')
        before = source.read_bytes()
        validated = self.downloader.params['collector_validated_outputs'] = set()
        pp = self.processor()
        with patch.object(pp, '_validate_output', side_effect=PostProcessingError('校验失败：测试解码错误')):
            with self.assertRaisesRegex(PostProcessingError, '校验失败.*原下载文件已保留'):
                pp.run(self.info(source))
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse(validated)
        self.assertFalse(list(self.directory.glob('.vc-edit-*')))

    def test_full_decode_is_reported_before_committing_validated_output(self):
        source = self.media('validated.webm')
        validated = self.downloader.params['collector_validated_outputs'] = set()
        statuses = []
        self.downloader.params['collector_encoding_status'] = lambda stage, detail: statuses.append(
            (stage, detail, source.read_bytes(), set(validated)))
        before = source.read_bytes()
        self.processor().run(self.info(source))
        self.assertEqual([stage for stage, *_ in statuses], ['processing', 'verifying'])
        self.assertTrue(all(data == before and not marked for _, _, data, marked in statuses))
        self.assertEqual(validated, {str(source.with_suffix('.mp4').resolve())})


if __name__ == '__main__':
    unittest.main()
