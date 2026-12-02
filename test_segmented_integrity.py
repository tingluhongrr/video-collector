"""Checks that merged segments are read back before publishing a download."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_dlp.utils import DownloadError

import segmented_downloader as segmented
from test_segmented_integration import TestServer, download


class MergeIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.parts = [folder / 'first', folder / 'second']
        self.parts[0].write_bytes(b'first segment')
        self.parts[1].write_bytes(b'second segment')
        self.ranges = [(0, 12), (13, 26)]
        self.merge = folder / 'result.tmp'

    def test_merged_output_is_verified_and_matches_segments(self):
        segmented._merge_and_verify(self.parts, self.ranges, self.merge)
        self.assertEqual(self.merge.read_bytes(), b'first segmentsecond segment')

    def test_short_segment_does_not_leave_merged_file(self):
        self.parts[0].write_bytes(b'too short')
        with self.assertRaisesRegex(DownloadError, '分段文件不完整'):
            segmented._merge_and_verify(self.parts, self.ranges, self.merge)
        self.assertFalse(self.merge.exists())
        self.assertTrue(all(part.exists() for part in self.parts))

    def test_changed_merged_bytes_fail_and_leave_segments(self):
        verify = segmented._verify_merged

        def corrupt_then_verify(merge, expected):
            with merge.open('r+b') as stream:
                stream.seek(3)
                stream.write(b'!')
            verify(merge, expected)

        with patch.object(segmented, '_verify_merged', side_effect=corrupt_then_verify):
            with self.assertRaisesRegex(DownloadError, '合并后的数据与分段不一致'):
                segmented._merge_and_verify(self.parts, self.ranges, self.merge)
        self.assertFalse(self.merge.exists())
        self.assertTrue(all(part.exists() for part in self.parts))

    def test_disk_error_is_reported_and_temporary_output_removed(self):
        with patch.object(segmented, '_verify_merged', side_effect=OSError('disk read error')):
            with self.assertRaisesRegex(DownloadError, '请检查磁盘和文件权限'):
                segmented._merge_and_verify(self.parts, self.ranges, self.merge)
        self.assertFalse(self.merge.exists())

    def test_failed_verification_never_publishes_final_file(self):
        server = TestServer(delay=0)
        self.addCleanup(server.close)
        target = self.merge.parent / 'video.mp4'
        verify = segmented._verify_merged

        def corrupt_then_verify(merge, expected):
            with merge.open('r+b') as stream:
                stream.seek(123)
                stream.write(b'!')
            verify(merge, expected)

        with patch.object(segmented, '_verify_merged', side_effect=corrupt_then_verify):
            with self.assertRaisesRegex(DownloadError, '合并后的数据与分段不一致'):
                download(server.url, target)
        self.assertFalse(target.exists())
        self.assertFalse(Path(str(target) + '.vc-merge').exists())
        self.assertTrue(Path(str(target) + '.vc-range').is_dir())


if __name__ == '__main__':
    unittest.main()
