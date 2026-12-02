"""抖音详情接口兼容处理；保留 yt-dlp 的提取器标识和下载归档。

接口变更及请求签名依据：
https://github.com/yt-dlp/yt-dlp/pull/17826
上游成功时直接采用上游结果，兼容路径仅用于其 Cookie / 403 错误。
"""
import hashlib
import json
import time
import uuid
from urllib.parse import urlencode

from yt_dlp.extractor.tiktok import DouyinIE as UpstreamDouyinIE
from yt_dlp.utils import ExtractorError


class DouyinIE(UpstreamDouyinIE):
    # 类名保留 DouyinIE，保证原有 douyin 视频归档继续生效。
    _SEC_SALT = 'A96D855A08C0A9707F8BEF0D9A527E4E'
    _UIFID_NAMES = ('UIFID', 'UIFID_TEMP', 'UIFIDTEMP', 'uifid', 'uifid_temp', 'uifidtemp')

    def _session_cookies(self, video_id):
        cookies = self._get_cookies(self._WEBPAGE_HOST)
        if not cookies.get('passport_csrf_token'):
            self._set_cookie('.douyin.com', 'passport_csrf_token', uuid.uuid4().hex)
        if not cookies.get('ttwid'):
            self._request_webpage(
                self._WEBPAGE_HOST + 'ttwid/register', video_id,
                note='正在初始化抖音访客会话',
                data=json.dumps({'aid': 6383, 'service': 'www.douyin.com'}).encode(),
                headers={'Content-Type': 'application/json'})
        if not self._get_cookies(self._WEBPAGE_HOST).get('ttwid'):
            raise ExtractorError(
                '无法初始化抖音会话，请在浏览器确认视频能播放后更新抖音 Cookie。', expected=True)

    def _session_id(self, video_id):
        def existing():
            cookies = self._get_cookies(self._WEBPAGE_HOST)
            return next((cookies[name].value for name in self._UIFID_NAMES
                         if cookies.get(name) and cookies[name].value), None)

        if value := existing():
            return value
        response = self._request_webpage(
            self._WEBPAGE_HOST, video_id, note='正在获取抖音会话信息')
        # 优先使用服务器设置的 Cookie；访客响应也可能在此头中返回会话标识。
        value = existing() or response.headers.get('x-tt-trace-host')
        if not value:
            raise ExtractorError(
                '抖音未返回可用会话信息，请在浏览器完成验证后更新抖音 Cookie。', expected=True)
        return value

    def _signed_query(self, video_id):
        session_id = self._session_id(video_id)
        timestamp = str(int(time.time()))
        query = {'aweme_id': video_id, 'uifid': session_id, 'timestamp': timestamp}
        digest = hashlib.md5(
            f'{session_id}_{timestamp}_{self._SEC_SALT}_{urlencode(query)}'.encode()).hexdigest()
        return {**query, 'x-secsdk-web-signature': digest}

    @staticmethod
    def _display_fields(info):
        # process=False 的预览不会替上游补全单数 thumbnail 或昵称。
        if not info.get('thumbnail'):
            covers = [cover for cover in info.get('thumbnails') or [] if cover.get('url')]
            if covers:
                info['thumbnail'] = max(covers, key=lambda cover: cover.get('preference') or 0)['url']
        info['uploader'] = info.get('channel') or info.get('uploader')
        return info

    def _real_extract(self, url):
        try:
            return self._display_fields(super()._real_extract(url))
        except ExtractorError as exc:
            if not any(reason in str(exc).lower() for reason in ('fresh cookies', '403')):
                raise

        video_id = self._match_id(url)
        self.to_screen('抖音常规解析未成功，正在尝试兼容接口')
        self._session_cookies(video_id)
        data = self._download_json(
            self._WEBPAGE_HOST + 'aweme/v1/web/aweme/detail/', video_id,
            note='正在读取抖音视频详情', errnote='抖音详情请求失败',
            query=self._signed_query(video_id))
        detail = data.get('aweme_detail') if isinstance(data, dict) else None
        if not isinstance(detail, dict):
            raise ExtractorError(
                '抖音未返回该视频的详情，视频可能不可访问，或当前会话需要在浏览器验证。', expected=True)
        if str(detail.get('aweme_id')) != video_id:
            raise ExtractorError('抖音返回的视频与输入链接不一致，已停止处理。', expected=True)
        if not isinstance(detail.get('video'), dict):
            raise ExtractorError('该抖音作品没有视频内容，暂不支持图文作品。', expected=True)
        info = self._parse_aweme_video_app(detail)
        if not info.get('formats'):
            raise ExtractorError('抖音未提供可下载的视频格式，请在浏览器确认该作品可以播放。', expected=True)
        info['title'] = detail.get('desc') or info.get('title')
        return self._display_fields(info)
