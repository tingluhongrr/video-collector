"""Exercise the installed yt-dlp selector without network or media downloads."""
import copy
import unittest
from unittest.mock import patch

from yt_dlp import YoutubeDL

from format_preferences import configure_format_selection, format_options


def video(key, codec='av01.0.08M.08', height=1080, fps=30, audio='none', **extra):
    return dict(format_id=key, url=f'https://example.invalid/{key}.mp4', ext='mp4',
                vcodec=codec, acodec=audio, height=height,
                width=round(height * 16 / 9) if height else None, fps=fps, **extra)


def audio(key, codec='mp4a.40.2', ext='m4a'):
    return dict(format_id=key, url=f'https://example.invalid/{key}.{ext}', ext=ext,
                vcodec='none', acodec=codec, abr=128)


class FormatPreferenceTests(unittest.TestCase):
    def selected(self, formats, quality='best', profile='editing'):
        info = dict(id='selection', title='Format selection', extractor='youtube',
                    extractor_key='Youtube', formats=copy.deepcopy(formats))
        options = dict(quiet=True, no_warnings=True, cachedir=False, check_formats=False,
                       merge_output_format='mp4/mkv', **format_options(quality, profile))
        with YoutubeDL(options) as ydl:
            configure_format_selection(ydl, quality, profile)
            with patch.object(ydl, 'urlopen', side_effect=AssertionError('Unexpected network request')):
                result = ydl.process_ie_result(info, download=False)
        return result

    @staticmethod
    def ids(result):
        return [fmt['format_id'] for fmt in result.get('requested_formats') or [result]]

    def test_avc_and_aac_preferred_at_equal_resolution_and_frame_rate(self):
        result = self.selected([video('av1'), video('avc', 'avc1.640028'),
                                audio('opus', 'opus', 'webm'), audio('aac')])
        self.assertEqual(self.ids(result), ['avc', 'aac'])

    def test_larger_resolution_is_not_downgraded_to_avoid_video_conversion(self):
        result = self.selected([video('4k-av1', height=2160), video('avc', 'avc1.640028'), audio('aac')])
        self.assertEqual(self.ids(result), ['4k-av1', 'aac'])
        self.assertEqual(result['height'], 2160)

    def test_frame_rate_is_not_downgraded_to_avoid_video_conversion(self):
        result = self.selected([video('60-av1', fps=60), video('30-avc', 'avc1.640028'), audio('aac')])
        self.assertEqual(self.ids(result), ['60-av1', 'aac'])
        self.assertEqual(result['fps'], 60)

    def test_full_width_is_preserved_before_frame_rate_at_equal_height(self):
        narrow = video('narrow-avc', 'h264', fps=60)
        narrow['width'] = 1440
        result = self.selected([narrow, video('full-av1', fps=30), audio('aac')])
        self.assertEqual(self.ids(result), ['full-av1', 'aac'])
        self.assertEqual(result['width'], 1920)

    def test_requested_height_cap_is_respected(self):
        result = self.selected([video('4k-avc', 'avc1.640033', height=2160),
                                video('1080-av1'), video('720-avc', 'avc1.64001f', height=720), audio('aac')],
                               quality='1080')
        self.assertEqual(self.ids(result), ['1080-av1', 'aac'])
        self.assertEqual(result['height'], 1080)

    def test_progressive_avc_competes_with_split_av1(self):
        result = self.selected([video('split-av1'), video('progressive-avc', 'avc1.640028', audio='mp4a.40.2'),
                                audio('aac')])
        self.assertEqual(self.ids(result), ['progressive-avc'])

    def test_eight_bit_420_preferred_over_high10_and_422(self):
        result = self.selected([video('high10', 'avc1.6e0028'),
                                video('422', 'h264', pix_fmt='yuv422p'),
                                video('420', 'avc1.640028', pix_fmt='yuv420p'), audio('aac')])
        self.assertEqual(self.ids(result), ['420', 'aac'])

    def test_split_aac_avoids_reencoding_progressive_opus(self):
        result = self.selected([video('progressive-opus', 'h264', audio='opus'),
                                video('split-avc', 'h264'), audio('aac')])
        self.assertEqual(self.ids(result), ['split-avc', 'aac'])

    def test_silent_video_is_supported_without_inventing_audio(self):
        result = self.selected([video('silent-av1'), video('silent-avc', 'h264')])
        self.assertEqual(self.ids(result), ['silent-avc'])
        self.assertEqual(result['acodec'], 'none')

    def test_original_profile_retains_old_options_and_codec_choice(self):
        self.assertEqual(format_options('1080', 'original'), {
            'format': 'bv[height<=1080]+ba/b[height<=1080]',
            'format_sort': ['res', 'ext:mp4:m4a']})
        self.assertEqual(format_options('best', 'original', False), {
            'format': 'b', 'format_sort': ['res', 'ext:mp4:m4a']})
        result = self.selected([video('av1'), video('avc', 'avc1.640028'), audio('aac')], profile='original')
        self.assertEqual(self.ids(result), ['av1', 'aac'])

    def test_selector_does_not_mutate_extractor_format_metadata(self):
        formats = [video('av1'), video('avc', 'avc1.640028'), audio('aac')]
        original = copy.deepcopy(formats)
        with YoutubeDL(dict(quiet=True, check_formats=False, **format_options('best', 'editing'))) as ydl:
            configure_format_selection(ydl, 'best', 'editing')
            list(ydl.format_selector(dict(formats=formats, has_merged_format=False, incomplete_formats=False)))
        self.assertEqual(formats, original)

    def test_invalid_profile_and_height_are_rejected(self):
        for quality, profile in [('0', 'editing'), ('1080]/b', 'editing'), ('best', 'unknown')]:
            with self.subTest(quality=quality, profile=profile), self.assertRaises(ValueError):
                format_options(quality, profile)


if __name__ == '__main__':
    unittest.main()
