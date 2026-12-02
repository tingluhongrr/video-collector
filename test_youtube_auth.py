"""Real yt-dlp instances, synthetic cookies, and no browser/account access."""
import concurrent.futures
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from yt_dlp import YoutubeDL
from yt_dlp.cookies import YoutubeDLCookieJar
from yt_dlp.utils import DownloadError

import collector as c
import site_config as sc
import youtube_auth as auth
from cookie_validation import safe_cookie_jar, save_cookie_jar
from test_site_config import cookie


URL = 'https://www.youtube.com/watch?v=ZSaPaCtZ1eo'
AUTH_ERROR = "[youtube] Sign in to confirm you're not a bot. Use cookies for authentication"
INFO = {'id': 'ZSaPaCtZ1eo', 'title': 'Synthetic video', 'uploader': 'Test', 'duration': 1,
        'extractor_key': 'Youtube', 'formats': [{'format_id': 'test', 'height': 360, 'width': 640}]}


def jar(value='fresh'):
    result = YoutubeDLCookieJar()
    entry = cookie('.youtube.com', 'SAPISID')
    entry.value = value
    result.set_cookie(entry)
    return result


class YoutubeAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vc-auth-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'youtube.cookies.txt'
        save_cookie_jar(jar('old'), self.path)
        self.original = self.path.read_bytes()
        self.settings = c.Settings(output=self.root / 'output', cookies=str(self.path),
            cookie_auto_refresh=True, cookie_browser='chrome', browser_profile='Profile 2')
        self.logs = []
        self.browser_patch = patch('youtube_auth.browser_cookie_jar', return_value=jar())
        self.browser = self.browser_patch.start()
        self.addCleanup(self.browser_patch.stop)

    def preview(self):
        return c.preview_video(URL, self.settings, emit=self.logs.append)

    def test_explicit_auth_failure_refreshes_and_uses_new_downloader_once(self):
        instances, values = [], []
        def extract(ydl, *args, **kwargs):
            instances.append(ydl)
            values.append(next(iter(ydl.cookiejar)).value)
            self.assertIsNone(ydl.params.get('cookiefile'))
            if len(instances) == 1:
                raise DownloadError(AUTH_ERROR)
            return copy.deepcopy(INFO)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract):
            self.assertEqual(self.preview()['title'], INFO['title'])
        self.assertEqual(values, ['old', 'fresh'])
        self.assertIsNot(instances[0], instances[1])
        self.browser.assert_called_once_with('chrome', 'youtube', 'Profile 2', require_login=True)
        self.assertEqual(next(iter(safe_cookie_jar(self.path))).value, 'fresh')
        self.assertFalse(self.settings.output.exists())

    def test_second_auth_failure_is_final_without_a_third_attempt(self):
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)) as extract:
            with self.assertRaises(DownloadError):
                self.preview()
        self.assertEqual(extract.call_count, 2)
        self.assertEqual(self.browser.call_count, 1)

    def test_managed_refresh_keeps_external_cookie_and_uses_central_copy(self):
        self.settings.data_directory = self.root / 'VideoCollector_Data'
        managed_cookie = Path(c.settings_for_url(self.settings, URL).cookie_refresh_destination)
        locations = c.download_paths(self.settings)
        self.assertEqual(managed_cookie.parent, locations.cookies)
        with patch.object(YoutubeDL, 'extract_info', side_effect=[DownloadError(AUTH_ERROR), copy.deepcopy(INFO)]):
            self.assertEqual(self.preview()['title'], INFO['title'])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(next(iter(safe_cookie_jar(managed_cookie))).value, 'fresh')
        self.assertEqual(c.settings_for_url(self.settings, URL).cookies, str(managed_cookie))

    def test_network_format_and_access_errors_do_not_read_browser(self):
        for message in ('HTTP Error 403: Forbidden; try --cookies', 'HTTP Error 429', 'timed out',
                        'Requested format not available', 'PO Token required', 'Private video',
                        'This video is members-only', 'Signature extraction failed'):
            with self.subTest(message=message), patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(message)) as extract:
                with self.assertRaises(DownloadError): self.preview()
                self.assertEqual(extract.call_count, 1)
        self.browser.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_disabled_refresh_preserves_manual_cookie_behavior(self):
        self.settings.cookie_auto_refresh = False
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)) as extract:
            with self.assertRaises(DownloadError): self.preview()
        self.assertEqual(extract.call_count, 1)
        self.browser.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_successful_extraction_does_not_read_browser_or_rewrite_cookie_file(self):
        def extract(ydl, *args, **kwargs):
            next(iter(ydl.cookiejar)).value = 'server-updated-only-in-this-request'
            return copy.deepcopy(INFO)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract):
            self.preview()
        self.browser.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_browser_read_preserves_cookie_and_does_not_retry_network(self):
        self.browser.side_effect = sc.BrowserCookieError('Chrome 数据库被占用；原 Cookie 已保留。')
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)) as extract:
            with self.assertRaisesRegex(auth.CookieRefreshError, 'Chrome 数据库被占用'):
                self.preview()
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_failed_browser_is_not_hammered_by_additional_rows(self):
        self.browser.side_effect = sc.BrowserCookieError('浏览器读取失败')
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)):
            for _ in range(2):
                with self.assertRaises(auth.CookieRefreshError): self.preview()
        self.browser.assert_called_once()

    def test_file_replacement_failure_preserves_previous_cookie(self):
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)), \
                patch.object(Path, 'replace', side_effect=PermissionError('synthetic private path')):
            with self.assertRaisesRegex(auth.CookieRefreshError, '无法保存') as result: self.preview()
        self.assertNotIn('synthetic private path', str(result.exception))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_missing_initial_file_can_refresh_after_login_request(self):
        self.path.unlink()
        with patch.object(YoutubeDL, 'extract_info', side_effect=[DownloadError(AUTH_ERROR), copy.deepcopy(INFO)]):
            self.preview()
        self.assertTrue(self.path.is_file())
        self.browser.assert_called_once()

    def test_cancellation_after_browser_read_prevents_write_and_retry(self):
        cancelled = threading.Event()
        def read(*args, **kwargs):
            cancelled.set()
            return jar()
        def check():
            if cancelled.is_set(): raise c.DownloadPaused('cancelled')
        self.browser.side_effect = read
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)) as extract:
            with self.assertRaises(c.DownloadPaused):
                c.preview_video(URL, self.settings, check_cancel=check)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_newer_manual_import_during_refresh_wins(self):
        def read(*args, **kwargs):
            save_cookie_jar(jar('manual-newer'), self.path)
            return jar('browser-older')
        self.browser.side_effect = read
        values = []
        def extract(ydl, *args, **kwargs):
            values.append(next(iter(ydl.cookiejar)).value)
            if len(values) == 1: raise DownloadError(AUTH_ERROR)
            return copy.deepcopy(INFO)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract): self.preview()
        self.assertEqual(values, ['old', 'manual-newer'])
        self.assertEqual(next(iter(safe_cookie_jar(self.path))).value, 'manual-newer')

    def test_two_parallel_previews_share_refresh_without_cookie_overwrite(self):
        barrier = threading.Barrier(2)
        seen = []
        def extract(ydl, *args, **kwargs):
            value = next(iter(ydl.cookiejar)).value
            seen.append(value)
            if value == 'old':
                barrier.wait(5)
                raise DownloadError(AUTH_ERROR)
            return copy.deepcopy(INFO)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract), \
                concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.preview) for _ in range(2)]
            for future in futures: self.assertEqual(future.result(10)['id'], INFO['id'])
        self.assertEqual(seen.count('old'), 2)
        self.assertEqual(seen.count('fresh'), 2)
        self.browser.assert_called_once()
        self.assertEqual(next(iter(safe_cookie_jar(self.path))).value, 'fresh')

    def test_other_sites_do_not_refresh_youtube_browser(self):
        with patch.object(YoutubeDL, 'extract_info', side_effect=DownloadError(AUTH_ERROR)) as extract:
            with self.assertRaises(DownloadError):
                c.preview_video('https://www.bilibili.com/video/BV1xx411c7mD', self.settings)
        self.assertEqual(extract.call_count, 1)
        self.browser.assert_not_called()

    def test_download_metadata_step_refreshes_once_before_processing(self):
        self.settings.download = True
        with patch.object(YoutubeDL, 'extract_info', side_effect=[DownloadError(AUTH_ERROR), copy.deepcopy(INFO)]) as extract, \
                patch.object(YoutubeDL, 'process_ie_result', side_effect=RuntimeError('stop before synthetic transfer')) as process:
            result = c.collect(URL, self.settings, emit=self.logs.append)
        self.assertEqual(extract.call_count, 2)
        process.assert_called_once()
        self.browser.assert_called_once()
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['error'], 'stop before synthetic transfer')

    def test_transfer_error_does_not_restart_extraction_or_browser_refresh(self):
        self.settings.download = True
        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(INFO)) as extract, \
                patch.object(YoutubeDL, 'process_ie_result', side_effect=DownloadError(AUTH_ERROR)) as process:
            result = c.collect(URL, self.settings, emit=self.logs.append)
        self.assertEqual(extract.call_count, 1)
        process.assert_called_once()
        self.browser.assert_not_called()
        self.assertEqual(result['counts'], {'failed': 1})


class RefreshConfigurationTests(unittest.TestCase):
    def test_legacy_configuration_never_enables_browser_access(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'settings.json'
            path.write_text(json.dumps({'sites': {'youtube': {'cookies': 'old.txt', 'proxy': 'http://proxy'}}}))
            profile = sc.load_config(path)['sites']['youtube']
        self.assertIs(profile['cookie_auto_refresh'], False)
        self.assertEqual(profile['cookies'], 'old.txt')
        self.assertEqual(profile['proxy'], 'http://proxy')
        self.assertEqual(profile['cookie_browser'], 'chrome')

    def test_refresh_preferences_roundtrip_and_do_not_cross_sites(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'settings.json'
            cfg = sc.default_config()
            cfg['sites']['youtube'].update(cookie_auto_refresh=True, cookie_browser='chrome', browser_profile='Profile 2')
            sc.save_config(path, cfg)
            restored = sc.load_config(path)
        settings = c.Settings(site_profiles=restored['sites'])
        youtube = c.settings_for_url(settings, URL)
        bili = c.settings_for_url(settings, 'https://b23.tv/abcd')
        self.assertTrue(youtube.cookie_auto_refresh)
        self.assertEqual(youtube.browser_profile, 'Profile 2')
        self.assertEqual(Path(youtube.cookies).name, 'youtube.cookies.txt')
        self.assertFalse(bili.cookie_auto_refresh)
        self.assertEqual(bili.cookie_browser, '')

    def test_invalid_config_does_not_turn_on_refresh(self):
        self.assertIs(sc.youtube_refresh_config({'cookie_auto_refresh': 'true'})['cookie_auto_refresh'], False)
        result = sc.youtube_refresh_config({'cookie_browser': [], 'browser_profile': False})
        self.assertEqual(result, {'cookie_auto_refresh': False, 'cookie_browser': 'chrome', 'browser_profile': ''})

    def test_cookie_failure_classifier_is_conservative(self):
        for message in (AUTH_ERROR, 'YouTube account cookies are no longer valid', 'Your cookies have expired',
                        'Sign in to confirm your age', 'Authentication required'):
            self.assertIsNotNone(auth.youtube_auth_reason(message))
        for message in ('HTTP Error 403 with --cookies example', 'Use cookies from browser', 'Cookie file missing'):
            self.assertIsNone(auth.youtube_auth_reason(message))

    def test_browser_failures_do_not_expose_internal_messages(self):
        with patch('yt_dlp.cookies.extract_cookies_from_browser', side_effect=RuntimeError('PRIVATE_COOKIE_SECRET')):
            with self.assertRaises(sc.BrowserCookieError) as error:
                sc.browser_cookie_jar('chrome', 'youtube', require_login=True)
        self.assertNotIn('PRIVATE_COOKIE_SECRET', str(error.exception))

    def test_browser_filters_domains_and_requires_login_cookie(self):
        entries = [cookie('.youtube.com', 'SAPISID'), cookie('.google.com', 'SID'),
                   cookie('.youtube.com.evil.test', 'SID'), cookie('.bilibili.com', 'SID'),
                   cookie('.youtube.com', 'old', expired=True)]
        with patch('yt_dlp.cookies.extract_cookies_from_browser', return_value=entries):
            selected = sc.browser_cookie_jar('chrome', 'youtube', require_login=True)
        self.assertEqual({c.domain for c in selected}, {'.youtube.com', '.google.com'})
        with patch('yt_dlp.cookies.extract_cookies_from_browser', return_value=[cookie('.youtube.com', 'VISITOR_INFO1_LIVE')]):
            with self.assertRaises(sc.BrowserCookieError):
                sc.browser_cookie_jar('chrome', 'youtube', require_login=True)


if __name__ == '__main__':
    unittest.main()
