"""Bounded local cover cache keyed by stable video identity.

Only image bytes are stored. Request URLs, cookies and proxy settings never
enter the cache. No operation walks, clears or deletes a download directory.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import re
import tempfile
import threading
import time
import weakref
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image


MAX_COVER_BYTES = 5 * 1024 * 1024
MAX_COVER_PIXELS = 20_000_000
_COMMIT_LOCK = threading.Lock()


def default_cache_root():
    """Use per-user application storage, independent of the video output path."""
    from path_manager import load_paths
    return load_paths().cache / 'covers'


def video_identity(info):
    """Return a stable platform/video key, preserving Bilibili's selected part.

    Extractor IDs take priority so title/thumbnail/CDN changes do not invalidate
    the association. URL identities also support existing in-memory preview
    records from older callers that did not include the extractor ID.
    """
    if not isinstance(info, dict):
        return None
    platform = info.get('platform')
    platform = platform.casefold() if isinstance(platform, str) else ''
    try:
        url = urlsplit(info.get('url') if isinstance(info.get('url'), str) else '')
        host = (url.hostname or '').casefold()
        query = parse_qs(url.query)
    except ValueError:
        return None
    inferred = ('youtube' if host in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be')
                else 'bilibili' if host in ('bilibili.com', 'www.bilibili.com', 'm.bilibili.com')
                else 'douyin' if host in ('douyin.com', 'www.douyin.com', 'iesdouyin.com', 'www.iesdouyin.com')
                else '')
    platform = platform or inferred
    if platform not in ('youtube', 'bilibili', 'douyin') or inferred and platform != inferred:
        return None
    video_id = info.get('id')
    if not isinstance(video_id, (str, int)) or isinstance(video_id, bool) or not str(video_id).strip():
        video_id = info.get('video_id')
    video_id = (str(video_id).strip() if isinstance(video_id, (str, int)) and not isinstance(video_id, bool) else '')
    if not video_id:
        if platform == 'youtube':
            if host == 'youtu.be':
                video_id = url.path.strip('/')
            elif url.path == '/watch':
                video_id = query.get('v', [''])[0]
            elif match := re.fullmatch(r'/(?:shorts|embed)/([^/]+)/?', url.path):
                video_id = match[1]
        elif platform == 'bilibili':
            if match := re.fullmatch(r'/video/(BV[A-Za-z0-9]{10}|av\d+)/?', url.path):
                video_id = match[1]
        elif match := re.fullmatch(r'/(?:video|share/video)/(\d+)/?', url.path):
            video_id = match[1]
        elif platform == 'douyin':
            video_id = query.get('modal_id', [''])[0]
    if not video_id:
        return None
    if platform == 'bilibili':
        part = query.get('p', ['1'])[0]
        if not part.isdigit() or int(part) < 1:
            return None
        return f'{platform}:{video_id}:p{int(part)}'
    return f'{platform}:{video_id}'


def valid_cover(data):
    """Require bounded image data that Pillow can actually verify and decode."""
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_COVER_BYTES:
        return False
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width <= 0 or image.height <= 0 or image.width * image.height > MAX_COVER_PIXELS:
                return False
            image.verify()
        # verify() alone does not force JPEG pixel decoding.
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except Exception:
        return False
    return True


def export_cover(video, paths, row, info, fetch, proxy, stop):
    """Best effort after the MP4 is committed. Only publish a complete, validated JPEG."""
    from download_targets import _move_exclusive

    destination = video.with_suffix('.jpg')
    temporary = None
    try:
        if os.path.lexists(destination):
            return 'exists'
        if video.parent.resolve(strict=True) != video.parent or (stop and stop.is_set()):
            return 'failed'
        cache = CoverCache(paths.cache / 'covers')
        identity = video_identity(row)
        data = cache.load(identity) if identity else None
        if data is None:
            url = info.get('thumbnail') or next((item.get('url') for item in reversed(info.get('thumbnails') or [])
                                                 if isinstance(item, dict) and item.get('url')), None)
            if not url:
                return 'unavailable'
            data = fetch(url, proxy, cancel=stop)
            if not valid_cover(data):
                return 'failed'
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.vc-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            with Image.open(io.BytesIO(data)) as image:
                if image.format == 'JPEG':
                    output.write(data)
                else:
                    image.convert('RGB').save(output, 'JPEG', quality=94)
        _move_exclusive(temporary, destination)
        return 'saved'
    except FileExistsError:
        return 'exists'
    except Exception:
        return 'failed'
    finally:
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


class CoverCache:
    def __init__(self, root=None, ttl_seconds=7 * 86400, clock=time.time):
        self.root = Path(root) if root is not None else default_cache_root()
        self.ttl_seconds = float(ttl_seconds)
        if not math.isfinite(self.ttl_seconds) or self.ttl_seconds < 0:
            raise ValueError('Cover cache TTL must be finite and non-negative')
        self.clock = clock
        self._locks_guard = threading.Lock()
        self._locks = weakref.WeakValueDictionary()

    def _path(self, identity):
        if not isinstance(identity, str) or not identity.strip():
            return None
        token = hashlib.sha256(identity.encode('utf-8')).hexdigest()
        return self.root / (token + '.cover')

    def lock_for(self, identity):
        """Share one lock while callers fetch the same uncached video cover.

        Callers should load again inside the lock before requesting the network.
        The weak registry releases unused locks after all callers finish.
        """
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError('A stable video identity is required')
        with self._locks_guard:
            lock = self._locks.get(identity)
            if lock is None:
                lock = threading.RLock()
                self._locks[identity] = lock
            return lock

    def load(self, identity):
        path = self._path(identity)
        if path is None:
            return None
        try:
            if path.is_symlink():
                return None
            stat = path.stat()
            age = self.clock() - stat.st_mtime
            if not 0 <= age <= self.ttl_seconds or not 0 < stat.st_size <= MAX_COVER_BYTES:
                return None
            with path.open('rb') as stream:
                data = stream.read(MAX_COVER_BYTES + 1)
            return data if valid_cover(data) else None
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    def store(self, identity, data):
        path = self._path(identity)
        if path is None or not valid_cover(data):
            return False
        temporary = None
        try:
            now = float(self.clock())
            if not math.isfinite(now):
                return False
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='wb', prefix='.vc-cover-', suffix='.tmp',
                                             dir=self.root, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.utime(temporary, (now, now))
            with _COMMIT_LOCK:
                for attempt, delay in enumerate((0.02, 0.06, 0.12, 0)):
                    try:
                        os.replace(temporary, path)
                        return True
                    except OSError as exc:
                        if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 3:
                            raise
                        time.sleep(delay)
        except (OSError, ValueError, TypeError, OverflowError):
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return False

    def invalidate(self, identity):
        """Remove only the exact cache entry owned by this identity, if present."""
        path = self._path(identity)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
