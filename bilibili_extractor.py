"""保留 B站返回的同一音视频流的备用地址，优先使用 UPOS 节点。"""
from urllib.parse import urlsplit

from yt_dlp.extractor.bilibili import BiliBiliIE as UpstreamBiliBiliIE


class BiliBiliIE(UpstreamBiliBiliIE):
    def extract_formats(self, play_info):
        formats = super().extract_formats(play_info)
        dash = play_info.get('dash') or {}
        streams = [*(dash.get('video') or []), *(dash.get('audio') or []),
                   *((dash.get('dolby') or {}).get('audio') or [])]
        if isinstance((dash.get('flac') or {}).get('audio'), dict):
            streams.append(dash['flac']['audio'])
        if len(play_info.get('durl') or []) == 1:
            streams.extend(play_info['durl'])
        sources = {}
        for stream in streams:
            primary = stream.get('baseUrl') or stream.get('base_url') or stream.get('url')
            if not primary:
                continue
            backups = stream.get('backupUrl') or stream.get('backup_url') or []
            if not isinstance(backups, list):
                backups = []
            candidates = [primary, *backups]
            # HTTPS 流只使用 HTTPS 备用地址，保持原有证书检查。
            scheme = urlsplit(primary).scheme
            urls = list(dict.fromkeys(url for url in candidates
                                     if isinstance(url, str) and urlsplit(url).scheme == scheme
                                     and urlsplit(url).hostname))
            urls.sort(key=lambda url: not (urlsplit(url).hostname or '').startswith('upos-'))
            sources[primary] = urls
        for fmt in formats:
            urls = sources.get(fmt.get('url'))
            if urls and not fmt.get('fragments'):
                fmt['url'] = urls[0]
                if len(urls) > 1:
                    fmt['_collector_backup_urls'] = urls[1:]
        return formats
