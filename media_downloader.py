"""保留 yt-dlp 的归档跳过原因，并确保新下载视频最终为 MP4。"""
from yt_dlp import YoutubeDL
from yt_dlp.postprocessor.ffmpeg import FFmpegVideoConvertorPP, FFmpegVideoRemuxerPP
from yt_dlp.utils import DownloadError, PostProcessingError
from yt_dlp.networking.exceptions import HTTPError, RequestError
from yt_dlp.downloader import HttpFD, get_suitable_downloader
from bilibili_extractor import BiliBiliIE
from douyin_extractor import DouyinIE
from segmented_downloader import SegmentedHttpFD


class VideoDownloader(YoutubeDL):
    def __init__(self, *args, **kwargs):
        self.archived_info = None
        super().__init__(*args, **kwargs)
        self.add_info_extractor(DouyinIE())
        self.add_info_extractor(BiliBiliIE())

    def process_info(self, info_dict):
        # At this point yt-dlp has chosen the actual stream pair, but has
        # neither prepared a filename nor started transferring media.
        prepare = self.params.get('collector_before_transfer')
        if prepare:
            prepare(info_dict)
        return super().process_info(info_dict)

    @staticmethod
    def _retry_node(error):
        if isinstance(error, HTTPError):
            return error.status in (403, 404, 408, 416, 429) or error.status >= 500
        if isinstance(error, RequestError):
            return True
        message = str(error).lower()
        if any(text in message for text in ('unable to open for writing', 'unable to write data',
                                            'permission', 'no space left', 'access is denied')):
            return False
        return any(text in message for text in (
            'ssl', 'tls', 'eof', 'timed out', 'timeout', 'connection reset',
            'connection aborted', 'connection refused', 'remote end closed',
            'unable to connect', 'http error 403', 'http error 404', 'http error 5',
            'did not get any data blocks', 'content too short', 'bytes, expected',
            'incomplete read', 'incompleteread', 'bytes read,'))

    def dl(self, name, info, subtitle=False, test=False):
        backups = info.get('_collector_backup_urls') or []
        if not backups or subtitle or test or info.get('requested_formats') or info.get('fragments'):
            return self._download_one(name, info, subtitle, test)
        urls = list(dict.fromkeys([info['url'], *backups]))
        missing = object()
        original_retries = self.params.get('retries', missing)
        try:
            for index, url in enumerate(urls):
                # 先切换同一清晰度的节点，最后一个节点保留用户的重试次数。
                self.params['retries'] = (0 if index < len(urls) - 1 else
                                          3 if original_retries is missing else original_retries)
                try:
                    return self._download_one(name, {**info, 'url': url}, subtitle, test)
                except (DownloadError, RequestError) as exc:
                    if index == len(urls) - 1 or not self._retry_node(exc):
                        raise
                    self.report_warning(f'B站下载节点连接失败，正在切换备用节点（{index + 2}/{len(urls)}）。')
        finally:
            if original_retries is missing:
                self.params.pop('retries', None)
            else:
                self.params['retries'] = original_retries

    def _download_one(self, name, info, subtitle, test):
        if self.params.get('collector_segmented', False) and not subtitle and not test:
            # The next format may be audio or video, and it may not support
            # byte ranges. Clear the previous format's segment display while
            # the downloader is selected and the resource is checked.
            progress = {'status': 'downloading', 'filename': name, 'downloaded_bytes': 0,
                        'collector_transfer_mode': 'checking', 'collector_segments': [],
                        'info_dict': info}
            for hook in self._progress_hooks:
                hook(progress)
        eligible = (self.params.get('collector_segmented', False) and not subtitle and not test
                    and isinstance(name, str) and name != '-' and not info.get('requested_formats')
                    and not info.get('fragments') and not info.get('is_live')
                    and not info.get('section_start') and not info.get('section_end')
                    and not any(self.params.get(key) for key in
                                ('min_filesize', 'max_filesize', 'ratelimit', 'throttledratelimit', 'http_chunk_size'))
                    and info.get('url', '').startswith(('http://', 'https://')))
        if not eligible or get_suitable_downloader(info.copy(), self.params, to_stdout=False) is not HttpFD:
            return super().dl(name, info, subtitle=subtitle, test=test)
        fd = SegmentedHttpFD(self, self.params)
        for hook in self._progress_hooks:
            fd.add_progress_hook(hook)
        new_info = self._copy_infodict(info)
        if new_info.get('http_headers') is None:
            new_info['http_headers'] = self._calc_headers(new_info)
        return fd.download(name, new_info, subtitle)

    def in_download_archive(self, info_dict):
        if self.params.get('collector_force_download'):
            return False
        matched = super().in_download_archive(info_dict)
        if matched:
            self.archived_info = dict(info_dict)
        return matched


class EnsureMP4PP(FFmpegVideoConvertorPP):
    def __init__(self, downloader):
        super().__init__(downloader, preferedformat='mp4')

    def run(self, info):
        if info['ext'].lower() == 'mp4':
            return [], info
        try:
            return FFmpegVideoRemuxerPP(self._downloader, preferedformat='mp4').run(info)
        except PostProcessingError:
            self.to_screen('无法直接封装为 MP4，正在转码；较长视频可能需要一些时间。')
            return super().run(info)
