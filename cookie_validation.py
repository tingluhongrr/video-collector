"""Read Netscape cookies without exposing malformed rows in errors or warnings."""
from __future__ import annotations

import http.cookiejar
import io
import math
import re
from pathlib import Path


class CookieValidationError(ValueError):
    """A fixed, user-facing cookie error that never includes file contents."""


_FORMAT_ERROR = 'Cookie 文件格式无效。请从浏览器重新导出 Netscape 格式的 cookies.txt 后再导入。'
_READ_ERROR = 'Cookie 文件无法读取。请确认文件存在、未被占用且当前用户有读取权限。'
_EXPIRY = re.compile(r'[0-9]+(?:\.[0-9]+)?')


def safe_cookie_jar(path):
    """Validate and load one immutable snapshot; return all cookies for filtering.

    yt-dlp prints rejected rows verbatim, and MozillaCookieJar may place a row in
    LoadError. Validate their input before loading and never forward their errors.
    Expired cookies remain available for callers' existing domain/expiry policy.
    """
    from yt_dlp.cookies import YoutubeDLCookieJar

    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except (OSError, UnicodeError, TypeError, ValueError):
        raise CookieValidationError(_READ_ERROR) from None
    lines = text.splitlines(keepends=True)
    if not lines or not http.cookiejar.NETSCAPE_MAGIC_RGX.match(lines[0]):
        raise CookieValidationError(_FORMAT_ERROR)
    http_only = set()
    for raw in lines[1:]:
        line = raw.rstrip('\r\n')
        protected = line.startswith('#HttpOnly_')
        if protected:
            line = line[len('#HttpOnly_'):]
        elif line.startswith('#') or not line.strip():
            continue
        fields = line.split('\t')
        if len(fields) != 7:
            raise CookieValidationError(_FORMAT_ERROR)
        domain, domain_flag, _, secure, expiry, _, _ = fields
        if (not domain or domain_flag != ('TRUE' if domain.startswith('.') else 'FALSE')
                or secure not in ('TRUE', 'FALSE')):
            raise CookieValidationError(_FORMAT_ERROR)
        if protected:
            http_only.add((domain.lower(), fields[2], fields[5] or fields[6]))
        if expiry:
            if not _EXPIRY.fullmatch(expiry):
                raise CookieValidationError(_FORMAT_ERROR)
            try:
                if not math.isfinite(float(expiry)):
                    raise ValueError
            except (ValueError, OverflowError):
                raise CookieValidationError(_FORMAT_ERROR) from None
    jar = YoutubeDLCookieJar()
    try:
        jar.load(io.StringIO(text), ignore_discard=True, ignore_expires=True)
    except Exception:
        raise CookieValidationError(_FORMAT_ERROR) from None
    # yt-dlp strips the prefix before MozillaCookieJar sees it; retain its flag.
    for cookie in jar:
        if (cookie.domain, cookie.path, cookie.name) in http_only:
            cookie.set_nonstandard_attr(http.cookiejar.HTTPONLY_ATTR, '')
    return jar


def save_cookie_jar(jar, path):
    """Write UTF-8 Netscape rows while retaining session and HttpOnly flags."""
    rows = []
    for cookie in jar:
        domain = ('#HttpOnly_' if cookie.has_nonstandard_attr(http.cookiejar.HTTPONLY_ATTR) else '') + cookie.domain
        name, value = (cookie.name, cookie.value) if cookie.value is not None else ('', cookie.name)
        fields = (domain, 'TRUE' if cookie.domain.startswith('.') else 'FALSE', cookie.path,
                  'TRUE' if cookie.secure else 'FALSE', '' if cookie.expires is None else str(cookie.expires),
                  name, value)
        if any(not isinstance(value, str) or any(char in value for char in '\t\r\n') for value in fields):
            raise CookieValidationError(_FORMAT_ERROR)
        rows.append('\t'.join(fields))
    Path(path).write_text('# Netscape HTTP Cookie File\n' + ''.join(row + '\n' for row in rows), encoding='utf-8')
