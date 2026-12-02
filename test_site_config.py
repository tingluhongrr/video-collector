import http.cookiejar
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import collector as c
import site_config as sc


def cookie(domain, name='session', expired=False):
    return http.cookiejar.Cookie(0, name, 'test-value', None, False, domain, True, domain.startswith('.'),
                                 '/', True, False, 1 if expired else None, not expired, None, None, {}, False)


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_domain_boundary_and_expiry(self):
        jar = [cookie('.bilibili.com'), cookie('.youtube.com'), cookie('.bilibili.com.evil.test'),
               cookie('.bilibili.com', 'old', expired=True)]
        result = sc.store_cookies(jar, self.root, 'bilibili', 'test')
        self.assertEqual(result['count'], 1)
        text = Path(result['path']).read_text()
        self.assertNotIn('youtube', text)
        self.assertNotIn('evil', text)
        self.assertNotIn('\told\t', text)

    def test_file_import_filters_other_sites(self):
        jar = http.cookiejar.MozillaCookieJar(str(self.root / 'input.txt'))
        jar.set_cookie(cookie('.douyin.com'))
        jar.set_cookie(cookie('.youtube.com'))
        jar.save(ignore_discard=True)
        result = sc.import_cookies(self.root / 'input.txt', self.root / 'managed', 'douyin')
        self.assertEqual(result['count'], 1)
        self.assertNotIn('youtube', Path(result['path']).read_text())

    def test_browser_button_delegates_and_filters(self):
        for browser in ('chrome', 'edge', 'firefox'):
            with patch('yt_dlp.cookies.extract_cookies_from_browser', return_value=[cookie('.douyin.com')]) as read:
                result = sc.read_browser_cookies(browser, self.root, 'douyin')
            self.assertEqual(read.call_args.args[0], browser)
            self.assertEqual(result['count'], 1)

    def test_missing_cookies_preserves_existing_file(self):
        sc.store_cookies([cookie('.douyin.com')], self.root, 'douyin', 'test')
        before = (self.root / 'douyin.cookies.txt').read_bytes()
        with self.assertRaises(ValueError):
            sc.store_cookies([cookie('.youtube.com')], self.root, 'douyin', 'test')
        self.assertEqual((self.root / 'douyin.cookies.txt').read_bytes(), before)

    def test_profiles_do_not_inherit_other_sites(self):
        settings = c.Settings(cookies='global.txt', proxy='http://global', site_profiles={
            'bilibili': {'cookies': 'bili.txt', 'proxy': ''},
            'youtube': {'cookies': '', 'proxy': 'http://youtube'},
            'douyin': {'cookies': 'douyin.txt', 'proxy': ''}})
        bili = c.settings_for_url(settings, 'https://b23.tv/abc')
        youtube = c.settings_for_url(settings, 'https://youtu.be/jNQXAC9IVRw')
        douyin = c.settings_for_url(settings, 'https://v.douyin.com/abc')
        self.assertEqual(bili.cookies, 'bili.txt')
        self.assertIsNone(bili.proxy)
        self.assertIsNone(youtube.cookies)
        self.assertEqual(youtube.proxy, 'http://youtube')
        self.assertEqual(douyin.cookies, 'douyin.txt')
        self.assertIsNone(douyin.proxy)

    def test_config_persists_separate_profiles(self):
        cfg = sc.default_config()
        cfg['sites']['youtube']['proxy'] = 'http://localhost:7890'
        sc.save_config(self.root / 'config.json', cfg)
        actual = sc.load_config(self.root / 'config.json')
        self.assertEqual(actual['sites']['youtube']['proxy'], 'http://localhost:7890')
        self.assertEqual(actual['sites']['douyin']['proxy'], '')

    def test_theme_is_saved_and_legacy_or_invalid_preferences_use_light(self):
        path = self.root / 'config.json'
        config = sc.default_config()
        config['theme'] = 'dark'
        config['sites']['youtube']['proxy'] = 'http://127.0.0.1:7890'
        sc.save_config(path, config)
        self.assertEqual(sc.load_config(path)['theme'], 'dark')
        self.assertEqual(sc.load_config(path)['sites']['youtube']['proxy'], config['sites']['youtube']['proxy'])
        for theme in (None, 'unknown-theme'):
            legacy = {'sites': config['sites'], 'update_proxy': 'http://127.0.0.1:7891'}
            if theme is not None:
                legacy['theme'] = theme
            path.write_text(json.dumps(legacy), encoding='utf-8')
            loaded = sc.load_config(path)
            self.assertEqual(loaded['theme'], 'light')
            self.assertEqual(loaded['sites'], config['sites'])
            self.assertEqual(loaded['update_proxy'], legacy['update_proxy'])

    def test_completion_notification_preference_is_boolean_and_defaults_on(self):
        path = self.root / 'config.json'
        self.assertIs(sc.default_config()['completion_notifications'], True)
        legacy = {'sites': sc.default_config()['sites'], 'update_proxy': ''}
        path.write_text(json.dumps(legacy), encoding='utf-8')
        self.assertIs(sc.load_config(path)['completion_notifications'], True)
        config = sc.default_config()
        config['completion_notifications'] = False
        sc.save_config(path, config)
        self.assertIs(sc.load_config(path)['completion_notifications'], False)

    def test_segment_count_is_validated_and_persisted(self):
        path = self.root / 'config.json'
        self.assertEqual(sc.load_config(path)['segment_workers'], 4)
        for workers in (1, 4, 16):
            sc.save_config(path, {'segment_workers': workers})
            self.assertEqual(sc.load_config(path)['segment_workers'], workers)
        for value in (0, 17, -1, True, None, 2.5, '8', []):
            with self.subTest(value=value):
                sc.save_config(path, {'segment_workers': value})
                self.assertEqual(sc.load_config(path)['segment_workers'], 4)

    def test_cookie_errors_suggest_manager(self):
        self.assertIn('尝试更新 Cookie', c.error_hint('Fresh cookies needed'))
        self.assertIn('网络和代理', c.error_hint('HTTP Error 403'))
        self.assertIn('降低频率', c.error_hint('HTTP Error 412'))
        for message in ('HTTP Error 403', 'HTTP Error 412', 'HTTP Error 429'):
            self.assertNotIn('尝试更新 Cookie', c.error_hint(message))

    def test_output_and_history_directories_survive_config_updates(self):
        path = self.root / 'config.json'
        config = sc.default_config()
        config['output_directory'] = str(self.root / '视频 保存')
        config['history_directories'] = [str(self.root / '旧视频'), str(self.root / '新视频')]
        sc.save_config(path, config)
        loaded = sc.load_config(path)
        self.assertEqual(loaded['output_directory'], config['output_directory'])
        self.assertEqual(loaded['history_directories'], config['history_directories'])
        loaded['sites']['youtube']['proxy'] = 'http://127.0.0.1:7890'
        loaded['theme'] = 'dark'
        sc.save_config(path, loaded)
        reopened = sc.load_config(path)
        self.assertEqual(reopened['output_directory'], config['output_directory'])
        self.assertEqual(reopened['history_directories'], config['history_directories'])

    def test_invalid_directory_preferences_are_ignored(self):
        path = self.root / 'config.json'
        for value in (None, False, 123, [], {}, '', '  ', 'bad\x00path', 'D:/bad?path', 'C:/name:stream'):
            with self.subTest(value=value):
                path.write_text(json.dumps({'output_directory': value, 'history_directories': value}), encoding='utf-8')
                loaded = sc.load_config(path)
                self.assertEqual(loaded['output_directory'], '')
                self.assertEqual(loaded['history_directories'], [])
        path.write_text(json.dumps({'history_directories': [None, 3, '', ' D:/Videos ', 'd:\\videos',
                                                          'D:/bad|path', 'D:/Other']}), encoding='utf-8')
        self.assertEqual(sc.load_config(path)['history_directories'], ['D:/Videos', 'D:/Other'])

    def test_legacy_config_has_empty_directory_preferences(self):
        path = self.root / 'config.json'
        sc.save_config(path, {'theme': 'dark'})
        loaded = sc.load_config(path)
        self.assertEqual(loaded['output_directory'], '')
        self.assertEqual(loaded['history_directories'], [])

    def test_file_management_preferences_handle_legacy_invalid_and_all_combinations(self):
        path = self.root / 'config.json'
        for key, value in (('create_video_folder', True), ('save_metadata', False)):
            with self.subTest(key=key):
                sc.save_config(path, {'theme': 'dark', key: value})
                config = sc.load_config(path)
                self.assertEqual(config['theme'], 'dark')
                self.assertEqual(sc.download_file_preferences(config), {**sc.DEFAULT_FILE_PREFERENCES, key: value})
        for folder in (False, True):
            for metadata in (False, True):
                with self.subTest(folder=folder, metadata=metadata):
                    expected = {'create_video_folder': folder, 'save_metadata': metadata}
                    sc.save_config(path, expected)
                    actual = sc.load_config(path)
                    self.assertIs(actual['create_video_folder'], folder)
                    self.assertIs(actual['save_metadata'], metadata)
        for preferences in ({}, {'create_video_folder': 1, 'save_metadata': 'false'}):
            sc.save_config(path, preferences)
            actual = sc.load_config(path)
            self.assertIs(actual['create_video_folder'], False)
            self.assertIs(actual['save_metadata'], True)


if __name__ == '__main__':
    unittest.main()
