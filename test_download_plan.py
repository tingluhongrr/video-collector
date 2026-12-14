"""Check name safety and the preflight model independently of the network."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from download_plan import (DEFAULT_TEMPLATE, PRESETS, estimate, plans_for, preferences, prefer_minimum,
                           render_name, resolution, totals, validate_template)
from download_targets import utf16_length
from site_config import default_config, load_config, save_config


class DownloadPlanTests(unittest.TestCase):
    def setUp(self):
        self.info = {'title': '山/水', 'uploader': '清风', 'id': 'ABC123', 'duration': 8, 'formats': [
            {'width': 3840, 'height': 2160, 'fps': 59.94, 'vcodec': 'av01', 'acodec': 'none',
             'tbr': 8000, 'url': 'https://example.test/secret'},
            {'width': 1920, 'height': 1080, 'fps': 30, 'vcodec': 'avc1', 'acodec': 'mp4a',
             'filesize': 700, 'filesize_approx': 800},
            {'height': 1080, 'width': 1920, 'fps': 30, 'vcodec': 'vp9', 'acodec': 'none',
             'filesize': 950},
            {'height': 4320, 'has_drm': True, 'filesize': 3000},
            {'vcodec': 'none', 'acodec': 'aac', 'abr': 192, 'filesize_approx': 123},
            {'vcodec': 'none', 'acodec': 'opus', 'abr': 240, 'filesize': 234}]}
        self.preview = {'plans': plans_for(self.info)}

    def test_presets_metadata_and_short_edge(self):
        fmt = self.info['formats'][0]
        for template, expected in zip(PRESETS, ('山_水', '清风 - 山_水', '[B站] 山_水',
                                                '2026-12-14 山_水', '山_水 [4K60FPS]'), strict=True):
            self.assertEqual(render_name(template, self.info, 'bilibili', '2026-12-14', fmt), expected)
        self.assertEqual(resolution({'width': 720, 'height': 1280}), 720)
        self.assertEqual(resolution({'height': '1080'}), 1080)
        self.assertEqual(resolution({'width': 720}), 0)
        self.assertEqual(render_name('{id} {quality}{fps}', self.info, 'youtube', '', {}), 'ABC123 画质未知')

    def test_template_rejects_paths_traversal_and_unexpected_fields(self):
        for value in ('', 'same', '{title.__class__}', '{author[0]}', '{id!r}', '{title:2}', '{}',
                      '{title}.mp4', '{url}', './{title}', '..\\{title}', '{title', 'a'*160 + '{id}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_template(value)
        self.assertEqual(render_name('{title}', {'title': 'NUL.txt'}, '', '', {}), '_NUL.txt')
        stem = render_name('{title}', {'title': '🎥'*150}, '', '', {}, budget=39)
        self.assertLessEqual(utf16_length(stem), 39)
        self.assertTrue(stem.endswith('🎥'))

    def test_preferences_round_trip_and_safe_defaults(self):
        defaults = preferences({})
        self.assertEqual(defaults, {'filename_template': DEFAULT_TEMPLATE, 'minimum_quality': 0,
                                    'quality_policy': 'skip'})
        self.assertEqual(preferences({'filename_template': ['{id}'], 'quality_policy': {},
                                      'minimum_quality': True}), defaults)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            cfg = dict(default_config(), filename_template='{id} {title}', minimum_quality=1080,
                       quality_policy='ask')
            save_config(path, cfg)
            self.assertEqual(preferences(load_config(path)), preferences(cfg))

    def test_sizes_include_one_audio_only_for_split_and_respect_profile(self):
        self.assertNotIn('secret', json.dumps(self.preview))
        high = estimate(self.preview, 'best', 'editing')
        self.assertEqual(high['bytes'], 8000123)
        self.assertTrue(high['transcode'])
        self.assertEqual(estimate(self.preview, 'best', 'original')['bytes'], 8000234)
        compatible = estimate(self.preview, '1080', 'editing')
        self.assertEqual(compatible['bytes'], 700)
        self.assertFalse(compatible['transcode'])
        self.assertEqual(estimate(self.preview, '1080', 'original')['bytes'], 1184)
        self.assertFalse(estimate(self.preview, '720', 'editing'))

    def test_prefer_eligible_streams_without_removing_audio_or_mutating_metadata(self):
        mixed = {'formats': [{'width': 720, 'height': 1280}, {'width': 1920, 'height': 1080},
                             {'width': 3840, 'height': 2160}, {'vcodec': 'none', 'acodec': 'aac'}]}
        filtered = prefer_minimum(mixed, '1440', 1080)
        self.assertEqual(filtered['formats'], [mixed['formats'][3], mixed['formats'][1]])
        self.assertIs(prefer_minimum(mixed, '720', 1080), mixed)
        self.assertIs(prefer_minimum(mixed, 'best', 0), mixed)
        self.assertEqual(len(mixed['formats']), 4)

    def test_unknown_sizes_and_pending_are_not_counted_as_zero(self):
        other = {'preview': {'qualities': [{'height': 1080, 'width': 1920}]}}
        first = {'preview': self.preview, 'quality': 'best'}
        second = dict(first, quality='1080')
        completed = dict(first, download_result={'status': 'downloaded', 'confirmed_files': ['a.mp4']})
        items = [first, other, second, dict(first, duplicate_of='x'), completed, {}]
        self.assertEqual(totals(items, {}), dict(count=3, size=8000823, unknown=1, convert=1, uncertain=1, held=0))
        for policy in ('ask', 'skip', 'best'):
            plan = totals(items, {'minimum_quality': 2160, 'quality_policy': policy})
            self.assertEqual(plan['held'], 0 if policy == 'best' else 2)
            self.assertEqual(plan['size'], 8000823 if policy == 'best' else 8000123)

    def test_invalid_numbers_and_incomplete_audio_do_not_inflate_size(self):
        for number in (float('nan'), float('inf'), [], True, 0, -10, 10**500):
            plan = plans_for({'height': 720, 'filesize': number, 'tbr': number, 'duration': 120})
            self.assertIsNone(plan['editing'][0]['bytes'])
        formats = [dict(height=720, vcodec='avc1', acodec='none', filesize=100),
                   dict(vcodec='none', acodec='aac')]
        self.assertIsNone(plans_for({'formats': formats})['editing'][0]['bytes'])
