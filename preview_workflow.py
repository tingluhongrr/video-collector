"""Preview validation and retrieval shared by the desktop frontends."""

from collector import settings_for_url
from cover_cache import valid_cover, video_identity


def missing_preview_fields(data):
    required = ('id', 'title', 'uploader', 'duration', 'platform', 'qualities', 'url', 'thumbnail', 'description')
    missing = {field for field in required if field not in data}
    missing.update(field for field in ('id', 'title', 'uploader', 'platform', 'url') if not data.get(field))
    if data.get('duration') is None:
        missing.add('duration')
    if not data.get('qualities'):
        missing.add('qualities')
    return missing


def fetch_preview_info(source, settings, cancelled, *, extract, log):
    def check_cancel():
        if cancelled.is_set():
            raise RuntimeError('解析已取消。')

    def emit(message):
        check_cancel()
        log(message)

    if not cancelled.is_set():
        return extract(source, settings, emit=emit, check_cancel=check_cancel)


def fetch_preview_cover(info, settings, cancelled, *, cache, fetch, log):
    identity = video_identity(info)
    if not identity:
        raise ValueError('没有可用于封面缓存的视频标识。')
    with cache.lock_for(identity):
        if cancelled.is_set():
            return None
        data = cache.load(identity)
        if data is not None:
            return data
        if not info.get('thumbnail'):
            raise ValueError('平台未返回封面地址，请重新解析信息后重试封面。')
        proxy = settings_for_url(settings, info['url']).proxy
        data = fetch(info['thumbnail'], proxy, cancel=cancelled)
        if cancelled.is_set():
            return None
        if not valid_cover(data):
            raise ValueError('封面未获取到有效图片，可单独重试。')
        if not cache.store(identity, data):
            log('封面已获取；本地缓存无法写入，本次仍可预览。')
        return data
