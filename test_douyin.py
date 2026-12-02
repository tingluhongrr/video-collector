"""抖音接口兼容回归；使用合成会话和响应，不读取浏览器或联网。"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import collector as c
from douyin_extractor import DouyinIE, UpstreamDouyinIE
from media_downloader import VideoDownloader
from yt_dlp.utils import ExtractorError


VIDEO_ID = '6961737553342991651'
URL = f'https://www.douyin.com/video/{VIDEO_ID}'


class DouyinTests(unittest.TestCase):
    def setUp(self):
        self.downloader = VideoDownloader({'quiet': True, 'no_warnings': True, 'cachedir': False})
        self.addCleanup(self.downloader.close)
        self.ie = self.downloader.get_info_extractor('Douyin')
        self.detail = {
            'aweme_id': VIDEO_ID, 'desc': '测试抖音视频',
            'author': {'unique_id': 'test-account', 'nickname': '测试作者', 'uid': '42'},
            'video': {'width': 1280, 'height': 720, 'duration': 19000,
                      'play_addr': {'url_list': ['https://cdn.example.test/video.mp4']},
                      'cover': {'url_list': ['https://cdn.example.test/cover.jpg']}},
        }

    def test_upstream_success_uses_no_compatibility_requests(self):
        upstream = {'id': VIDEO_ID, 'title': '上游结果', 'channel': '昵称',
                    'thumbnails': [{'url': 'https://cdn.example.test/cover.jpg', 'preference': -1}]}
        with patch.object(UpstreamDouyinIE, '_real_extract', return_value=upstream), \
                patch.object(self.ie, '_session_cookies') as prepare:
            info = self.ie._real_extract(URL)
        prepare.assert_not_called()
        self.assertEqual(info['thumbnail'], upstream['thumbnails'][0]['url'])
        self.assertEqual(info['uploader'], '昵称')

    def test_other_upstream_errors_are_preserved(self):
        with patch.object(UpstreamDouyinIE, '_real_extract', side_effect=ExtractorError('Video unavailable')), \
                patch.object(self.ie, '_session_cookies') as prepare:
            with self.assertRaisesRegex(ExtractorError, 'Video unavailable'):
                self.ie._real_extract(URL)
        prepare.assert_not_called()

    def test_existing_cookies_are_preserved(self):
        saved = {'passport_csrf_token': 'saved-csrf', 'ttwid': 'saved-visitor',
                 'UIFID': 'saved-session', 'sid_tt': 'saved-login'}
        for name, value in saved.items():
            self.ie._set_cookie('.douyin.com', name, value)
        with patch.object(self.ie, '_request_webpage') as request:
            self.ie._session_cookies(VIDEO_ID)
            self.assertEqual(self.ie._session_id(VIDEO_ID), 'saved-session')
        request.assert_not_called()
        cookies = self.ie._get_cookies(self.ie._WEBPAGE_HOST)
        self.assertEqual({name: cookies[name].value for name in saved}, saved)

    def test_guest_session_uses_server_cookie_and_response_header(self):
        def response(url, *args, **kwargs):
            if url.endswith('ttwid/register'):
                self.ie._set_cookie('.douyin.com', 'ttwid', 'server-visitor')
            return SimpleNamespace(headers={'x-tt-trace-host': 'server-session'})

        with patch.object(self.ie, '_request_webpage', side_effect=response) as request:
            self.ie._session_cookies(VIDEO_ID)
            self.assertEqual(self.ie._session_id(VIDEO_ID), 'server-session')
        self.assertEqual(request.call_count, 2)
        cookies = self.ie._get_cookies(self.ie._WEBPAGE_HOST)
        self.assertEqual(cookies['ttwid'].value, 'server-visitor')
        self.assertEqual(len(cookies['passport_csrf_token'].value), 32)

    def test_server_session_cookie_takes_precedence_over_header(self):
        def response(*args, **kwargs):
            self.ie._set_cookie('.douyin.com', 'UIFID_TEMP', 'cookie-session')
            return SimpleNamespace(headers={'x-tt-trace-host': 'header-session'})

        with patch.object(self.ie, '_request_webpage', side_effect=response):
            self.assertEqual(self.ie._session_id(VIDEO_ID), 'cookie-session')

    def test_missing_session_stops_before_details_request(self):
        with patch.object(UpstreamDouyinIE, '_real_extract', side_effect=ExtractorError('Fresh cookies needed')), \
                patch.object(self.ie, '_session_cookies'), \
                patch.object(self.ie, '_request_webpage', return_value=SimpleNamespace(headers={})), \
                patch.object(self.ie, '_download_json') as request:
            with self.assertRaisesRegex(ExtractorError, '未返回可用会话信息'):
                self.ie._real_extract(URL)
        request.assert_not_called()

    def test_signed_query_matches_known_request(self):
        with patch.object(self.ie, '_session_id', return_value='test-session'), \
                patch('douyin_extractor.time.time', return_value=1700000000):
            query = self.ie._signed_query(VIDEO_ID)
        self.assertEqual(query['aweme_id'], VIDEO_ID)
        self.assertEqual(query['timestamp'], '1700000000')
        self.assertEqual(query['x-secsdk-web-signature'], '11e10d2bae7aa089dd5b1a8c7686dcdf')

    def test_preview_and_metadata_collection_use_compatible_extractor(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(UpstreamDouyinIE, '_real_extract', side_effect=ExtractorError('Fresh cookies needed')), \
                patch.object(DouyinIE, '_session_cookies'), \
                patch.object(DouyinIE, '_session_id', return_value='test-session'), \
                patch.object(DouyinIE, '_download_json', return_value={'aweme_detail': self.detail}) as request:
            settings = c.Settings(output=Path(temporary), interval=0)
            preview = c.preview_video(URL, settings)
            report = c.collect(URL, settings, emit=lambda _: None)
            metadata = json.loads(Path(report['items'][0]['metadata']).read_text(encoding='utf-8'))
        self.assertIs(type(self.ie), DouyinIE)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(preview['uploader'], '测试作者')
        self.assertEqual(preview['duration'], 19)
        self.assertEqual(preview['qualities'][0]['height'], 720)
        self.assertTrue(preview['thumbnail'])
        self.assertEqual(report['counts'], {'metadata_saved': 1})
        self.assertEqual(metadata['id'], VIDEO_ID)
        self.assertEqual(metadata['uploader'], '测试作者')

    def test_inaccessible_wrong_or_nonvideo_details_are_rejected(self):
        invalid = [({}, '未返回该视频'),
                   ({'aweme_id': 'another-video', 'video': {}}, '不一致'),
                   ({'aweme_id': VIDEO_ID}, '没有视频内容'),
                   ({'aweme_id': VIDEO_ID, 'video': {}}, '未提供可下载')]
        for detail, message in invalid:
            with self.subTest(message=message), \
                    patch.object(UpstreamDouyinIE, '_real_extract', side_effect=ExtractorError('Fresh cookies needed')), \
                    patch.object(self.ie, '_session_cookies'), \
                    patch.object(self.ie, '_session_id', return_value='test-session'), \
                    patch.object(self.ie, '_download_json', return_value={'aweme_detail': detail or None}):
                with self.assertRaisesRegex(ExtractorError, message):
                    self.ie._real_extract(URL)


if __name__ == '__main__':
    unittest.main()
