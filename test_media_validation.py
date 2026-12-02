import subprocess
import tempfile
import unittest
from pathlib import Path

from collector import find_ffmpeg
from media_validation import MediaValidationError, validate_media


class MediaValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = find_ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest('FFmpeg is not installed')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def generate(self, name, *arguments):
        target = self.directory / name
        subprocess.run([self.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                        *arguments, str(target)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return target

    def video(self):
        return self.generate('video.mp4', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=5',
                             '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '1',
                             '-c:v', 'libx264', '-c:a', 'aac')

    def test_valid_video_and_audio_decode(self):
        validate_media(self.video(), self.ffmpeg)

    def test_truncated_file_fails_without_modifying_file(self):
        target = self.video()
        data = target.read_bytes()[:512]
        target.write_bytes(data)
        with self.assertRaisesRegex(MediaValidationError, '校验失败'):
            validate_media(target, self.ffmpeg)
        self.assertEqual(target.read_bytes(), data)

    def test_audio_only_is_not_accepted_as_video(self):
        target = self.generate('audio.mp4', '-f', 'lavfi', '-i', 'sine=frequency=440',
                               '-t', '1', '-c:a', 'aac')
        with self.assertRaisesRegex(MediaValidationError, '校验失败'):
            validate_media(target, self.ffmpeg)

    def test_missing_executable_reports_error_and_preserves_file(self):
        target = self.video()
        data = target.read_bytes()
        with self.assertRaisesRegex(MediaValidationError, '无法启动 FFmpeg'):
            validate_media(target, self.directory / 'missing-ffmpeg.exe')
        self.assertEqual(target.read_bytes(), data)


if __name__ == '__main__':
    unittest.main()
