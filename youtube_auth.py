"""Opt-in YouTube auth retry, with isolated cookie jars and bounded refreshes."""
from __future__ import annotations

import copy
import hashlib
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from cookie_validation import safe_cookie_jar, save_cookie_jar
from site_config import BROWSERS, BrowserCookieError, browser_cookie_jar


class CookieRefreshError(RuntimeError):
    """Public message from a failed automatic refresh; contains no credentials."""


def youtube_auth_reason(message):
    text = str(message).lower().replace('’', "'")
    if 'not a bot' in text and 'sign in' in text:
        return 'verification'
    if 'cookie' in text and any(mark in text for mark in
            ('no longer valid', 'have expired', 'has expired', 'cookies expired', 'cookies are invalid', 'cookies have been rotated')):
        return 'expired'
    if any(mark in text for mark in ('sign in to confirm your age', 'login required',
                                     'authentication required', 'please sign in', 'sign in to view this video')):
        return 'login'
    return None


_refresh_lock = threading.Lock()
_recent = OrderedDict()
_COOLDOWN = 60


def _fingerprint(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _refresh(settings, previous, emit, check):
    path = Path(settings.cookie_refresh_destination or settings.cookies)
    key = (str(path.resolve()).casefold(), settings.cookie_browser, settings.browser_profile)
    # Serialize browser database access across the preview workers. Waiting can
    # be cancelled and no worker or permanent background service is created.
    while not _refresh_lock.acquire(timeout=.1):
        check()
    try:
        check()
        current = _fingerprint(path)
        if current != previous and current is not None:
            emit('检测到 Cookie 已更新，使用更新后的登录信息重试一次。')
            return safe_cookie_jar(path)
        recent = _recent.get(key)
        if recent and time.monotonic() - recent[0] < _COOLDOWN:
            raise CookieRefreshError(recent[1] or 'YouTube 自动刷新后仍要求验证。请先在浏览器确认登录和视频访问权限，稍后再试。')
        emit(f'YouTube 要求验证登录，正在从 {settings.cookie_browser.title()} 自动刷新一次…')
        try:
            jar = browser_cookie_jar(settings.cookie_browser, 'youtube', settings.browser_profile or None,
                                     require_login=True)
        except BrowserCookieError as exc:
            message = 'YouTube 自动刷新未完成：' + str(exc)
            _remember(key, message)
            raise CookieRefreshError(message) from None
        check()
        # Manual imports or another process may have updated the file while
        # browser reading was in progress; prefer that newer file.
        if _fingerprint(path) != previous and path.is_file():
            return safe_cookie_jar(path)
        temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            save_cookie_jar(jar, temporary)
            check()
            temporary.replace(path)
        except OSError:
            message = 'YouTube 自动刷新未完成：无法保存新的登录信息。请检查 Cookie 文件位置和权限；原 Cookie 已保留。'
            _remember(key, message)
            raise CookieRefreshError(message) from None
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        _remember(key, '')
        emit('YouTube 登录信息已刷新，正在重试一次。')
        return jar
    finally:
        _refresh_lock.release()


def _remember(key, error):
    _recent[key] = (time.monotonic(), error)
    _recent.move_to_end(key)
    while len(_recent) > 32:
        _recent.popitem(last=False)


def _clone(jar):
    from yt_dlp.cookies import YoutubeDLCookieJar
    clone = YoutubeDLCookieJar()
    for entry in jar:
        clone.set_cookie(copy.copy(entry))
    return clone


@contextmanager
def extracted_video(factory, options, url, settings, emit, *, prepare=None, check=lambda: None):
    """Retry extraction at most once; never replay downloads or postprocessors."""
    youtube = (urlsplit(url).hostname or '').lower() in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be')
    options = dict(options)
    jar, previous = None, None
    enabled = (youtube and settings.cookie_auto_refresh is True and settings.cookie_browser in BROWSERS
               and bool(settings.cookies))
    if settings.cookies and (youtube or settings.data_directory is not None):
        path = Path(settings.cookies)
        if path.is_file():
            jar = safe_cookie_jar(path)
        elif not enabled:
            raise ValueError('Cookie 文件不存在。')
        if enabled:
            destination = Path(settings.cookie_refresh_destination or settings.cookies)
            previous = _fingerprint(destination)
        # yt-dlp normally rewrites cookiefile on close. Each request instead
        # owns an in-memory jar, so older workers cannot overwrite a refresh.
        options.pop('cookiefile', None)
    for attempt in range(2):
        check()
        retry = False
        with factory(options) as ydl:
            if jar is not None:
                ydl.cookiejar = _clone(jar)
            if prepare is not None:
                prepare(ydl)
            try:
                info = ydl.extract_info(url, download=False, process=False)
            except Exception as exc:
                if not enabled or attempt or not youtube_auth_reason(exc):
                    raise
                retry = True
            if not retry:
                check()
                yield ydl, info
                return
        # The failed downloader is closed before refreshing. Retrying with a
        # new instance also resets extractor authentication caches.
        check()
        jar = _refresh(settings, previous, emit, check)
