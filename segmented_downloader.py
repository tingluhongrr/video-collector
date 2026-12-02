"""Safe, resumable parallel ranges for ordinary yt-dlp HTTP downloads."""
import concurrent.futures
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from yt_dlp.downloader.http import HttpFD
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadError
from yt_dlp.utils.networking import HTTPHeaderDict


class _UnsafeRange(Exception):
    pass


def validation_marker(filename):
    """Keep the requirement to validate across interruptions and stream merges."""
    return Path(filename).parent / '.vc-verify-pending'


def _verify_merged(merge, expected):
    """Re-read the merged file and check each original segment's size and hash."""
    with merge.open('rb') as merged:
        for length, digest in expected:
            remaining = length
            actual = hashlib.sha256()
            while remaining:
                block = merged.read(min(1024 * 1024, remaining))
                if not block:
                    raise DownloadError('下载文件校验失败：合并文件不完整。')
                actual.update(block)
                remaining -= len(block)
            if actual.digest() != digest:
                raise DownloadError('下载文件校验失败：合并后的数据与分段不一致。')
        if merged.read(1):
            raise DownloadError('下载文件校验失败：合并文件长度不正确。')


def _merge_and_verify(paths, ranges, merge):
    """Build a temporary output and verify it before it can become a final file."""
    expected = []
    try:
        with merge.open('wb') as output:
            for path, (start, end) in zip(paths, ranges):
                length = end - start + 1
                remaining = length
                digest = hashlib.sha256()
                with path.open('rb') as source:
                    while remaining:
                        block = source.read(min(1024 * 1024, remaining))
                        if not block:
                            raise DownloadError('下载文件校验失败：分段文件不完整。')
                        output.write(block)
                        digest.update(block)
                        remaining -= len(block)
                    if source.read(1):
                        raise DownloadError('下载文件校验失败：分段文件长度不正确。')
                expected.append((length, digest.digest()))
        _verify_merged(merge, expected)
    except Exception as exc:
        try:
            merge.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, OSError):
            raise DownloadError(f'下载文件合并或校验失败，请检查磁盘和文件权限：{exc}') from exc
        raise


class SegmentedHttpFD(HttpFD):
    FD_NAME = 'collector-ranges'

    def real_download(self, filename, info_dict):
        folder = Path(str(filename) + '.vc-range')

        def cleanup_ranges():
            # Only remove files owned by this downloader, and only after a
            # completed ordinary fallback. Failed transfers remain resumable.
            if folder.is_dir() and not folder.is_symlink():
                for part in folder.glob('part-[0-9][0-9][0-9][0-9]'):
                    if part.is_file() and not part.is_symlink():
                        part.unlink(missing_ok=True)
                for name in ('manifest.json', 'manifest.tmp'):
                    path = folder / name
                    if path.is_file() and not path.is_symlink():
                        path.unlink(missing_ok=True)
                try:
                    folder.rmdir()
                except OSError:
                    pass

        def ordinary_download():
            # Immediately clear any previous range display before a fallback starts.
            self._hook_progress({'status': 'downloading', 'filename': filename,
                                 'downloaded_bytes': 0, 'collector_transfer_mode': 'ordinary',
                                 'collector_segments': []}, info_dict)
            result = super(SegmentedHttpFD, self).real_download(filename, info_dict)
            if result:
                try:
                    cleanup_ranges()
                except OSError as exc:
                    self.report_warning(f'下载已完成，但旧分段缓存未能清理：{exc}')
            return result

        # Preserve yt-dlp's existing partial-file resume semantics.
        if os.path.exists(self.temp_name(filename)):
            return ordinary_download()
        workers = max(1, min(16, int(self.params.get('collector_segment_workers', 4))))
        minimum = max(1, int(self.params.get('collector_segment_min_size', 2 * 1024 * 1024)))
        if workers < 2:
            return ordinary_download()

        headers = HTTPHeaderDict(info_dict.get('http_headers') or {})
        headers['Accept-Encoding'] = 'identity'
        if headers.get('Range') or info_dict.get('request_data') or info_dict.get('impersonate'):
            return ordinary_download()
        url = info_dict['url']

        def request(start, end, etag=None):
            h = HTTPHeaderDict(headers)
            h['Range'] = f'bytes={start}-{end}'
            if etag:
                h['If-Match'] = etag
                h['If-Range'] = etag
            return self.ydl.urlopen(Request(url, headers=h))

        def check(response, start, end, size=None, etag=None, final_url_hash=None):
            if response.status != 206 or response.headers.get('Content-Encoding', 'identity').lower() not in ('', 'identity'):
                raise _UnsafeRange('server did not return an unencoded range')
            match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', '').strip(), re.I)
            if not match:
                raise _UnsafeRange('invalid Content-Range')
            actual_start, actual_end, total = map(int, match.groups())
            if actual_start != start or actual_end != end or total <= end or (size is not None and total != size):
                raise _UnsafeRange('inconsistent Content-Range')
            value = response.headers.get('ETag', '').strip()
            if not re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', value) or (etag is not None and value != etag):
                raise _UnsafeRange('missing or changed strong ETag')
            if final_url_hash is not None and hashlib.sha256(response.url.encode()).hexdigest() != final_url_hash:
                raise _UnsafeRange('redirect target changed')
            length = response.headers.get('Content-Length')
            if length is not None and (not length.isdigit() or int(length) != end - start + 1):
                raise _UnsafeRange('inconsistent Content-Length')
            return total, value

        try:
            with request(0, 0) as response:
                size, etag = check(response, 0, 0)
                final_url_hash = hashlib.sha256(response.url.encode()).hexdigest()
                if len(response.read(2)) != 1:
                    raise _UnsafeRange('invalid probe body')
        except Exception:
            return ordinary_download()
        if size < minimum or size < workers:
            return ordinary_download()

        if folder.exists() and not folder.is_dir():
            return ordinary_download()
        folder.mkdir(parents=True, exist_ok=True)
        manifest = folder / 'manifest.json'
        identity = {'version': 1, 'url_sha256': hashlib.sha256(url.encode()).hexdigest(),
                    'final_url_sha256': final_url_hash, 'size': size, 'etag': etag, 'workers': workers}
        try:
            old = json.loads(manifest.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            old = None
        if old != identity or not self.params.get('continuedl', True):
            for part in folder.glob('part-[0-9][0-9][0-9][0-9]'):
                if part.is_file():
                    part.unlink()
            tmp = folder / 'manifest.tmp'
            tmp.write_text(json.dumps(identity), encoding='utf-8')
            os.replace(tmp, manifest)

        ranges = [(size * i // workers, size * (i + 1) // workers - 1) for i in range(workers)]
        paths = [folder / f'part-{i:04d}' for i in range(workers)]
        for path, (start, end) in zip(paths, ranges):
            if path.exists() and path.stat().st_size > end - start + 1:
                path.unlink()
        lock = threading.Lock()
        abort = threading.Event()
        counts = [p.stat().st_size if p.exists() else 0 for p in paths]
        initial = sum(counts)
        started = time.monotonic()

        def segments_snapshot():
            with lock:
                return [{'downloaded': count, 'total': end - start + 1}
                        for count, (start, end) in zip(counts, ranges)]

        self._hook_progress({'status': 'downloading', 'filename': filename,
                             'downloaded_bytes': initial, 'total_bytes': size,
                             'speed': None, 'eta': None,
                             'collector_transfer_mode': 'segmented',
                             'collector_segments': segments_snapshot()}, info_dict)

        def work(i):
            start, end = ranges[i]
            path = paths[i]
            retries = int(self.params.get('retries', 3))
            failures = 0
            while not abort.is_set():
                offset = path.stat().st_size if path.exists() else 0
                if offset == end - start + 1:
                    return
                try:
                    with request(start + offset, end, etag) as response:
                        check(response, start + offset, end, size, etag, final_url_hash)
                        with path.open('ab') as output:
                            remaining = end - start + 1 - offset
                            while remaining and not abort.is_set():
                                block = response.read(min(65536, remaining))
                                if not block:
                                    raise OSError('incomplete range response')
                                output.write(block)
                                output.flush()
                                remaining -= len(block)
                                with lock:
                                    counts[i] += len(block)
                            if not abort.is_set() and response.read(1):
                                raise _UnsafeRange('range response exceeds expected length')
                    if abort.is_set():
                        return
                    return
                except _UnsafeRange:
                    abort.set()
                    raise
                except HTTPError as exc:
                    if exc.status in (412, 416):
                        abort.set()
                        raise _UnsafeRange('range precondition failed') from exc
                    failures += 1
                    if failures > retries:
                        abort.set()
                        raise DownloadError(f'Range download failed: {exc}') from exc
                except OSError as exc:
                    # File failures should not be retried as network failures.
                    if getattr(exc, 'errno', None) in (13, 28, 30):
                        abort.set()
                        raise
                    failures += 1
                    if failures > retries:
                        abort.set()
                        raise DownloadError(f'Range download failed: {exc}') from exc
                except Exception as exc:
                    failures += 1
                    if failures > retries:
                        abort.set()
                        raise DownloadError(f'Range download failed: {exc}') from exc

        futures = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(work, i) for i in range(workers)]
                pending = set(futures)
                try:
                    while pending:
                        done, pending = concurrent.futures.wait(pending, timeout=0.15, return_when=concurrent.futures.FIRST_COMPLETED)
                        for future in done:
                            future.result()
                        segments = segments_snapshot()
                        downloaded = sum(segment['downloaded'] for segment in segments)
                        elapsed = max(time.monotonic() - started, 0.001)
                        speed = (downloaded - initial) / elapsed
                        self._hook_progress({'status': 'downloading', 'filename': filename,
                                             'downloaded_bytes': downloaded, 'total_bytes': size,
                                             'speed': speed, 'eta': (size - downloaded) / speed if speed else None,
                                             'collector_transfer_mode': 'segmented',
                                             'collector_segments': segments}, info_dict)
                except BaseException:
                    abort.set()
                    raise
        except BaseException as exc:
            abort.set()
            unsafe = isinstance(exc, _UnsafeRange) or any(
                f.done() and not f.cancelled() and isinstance(f.exception(), _UnsafeRange)
                for f in futures)
            if unsafe:
                # Inconsistent bytes must never be reused on a later attempt.
                for path in paths:
                    path.unlink(missing_ok=True)
                manifest.unlink(missing_ok=True)
                try:
                    folder.rmdir()
                except OSError:
                    pass
            if unsafe and isinstance(exc, (DownloadError, _UnsafeRange)):
                self.to_screen('[download] Range response inconsistent; falling back to normal download')
                return ordinary_download()
            raise
        if any(p.stat().st_size != end - start + 1 for p, (start, end) in zip(paths, ranges)):
            raise DownloadError('Incomplete range files')
        merge = Path(str(filename) + '.vc-merge')
        self.to_screen('[download] 正在校验合并后的文件，请稍候。')
        _merge_and_verify(paths, ranges, merge)
        try:
            # Persist before publishing the completed stream: a later retry can
            # reuse this file without calling the segmented downloader again.
            marker = self.params.get('collector_validation_marker') or validation_marker(filename)
            marker.touch(exist_ok=True)
            os.replace(merge, filename)
        except OSError as exc:
            raise DownloadError(f'已通过校验，但无法保存下载文件，请检查磁盘和文件权限：{exc}') from exc
        self.to_screen('[download] 分段合并校验通过。')
        for path in paths:
            path.unlink(missing_ok=True)
        manifest.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
        self._hook_progress({'status': 'finished', 'filename': filename,
                             'downloaded_bytes': size, 'total_bytes': size,
                             'collector_transfer_mode': 'segmented',
                             'collector_segments': segments_snapshot()}, info_dict)
        return True
