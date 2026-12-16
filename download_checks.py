"""Read-only checks for the collection list and explicit history recovery."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import stat

from collector import normalize_url, validate_host
from download_history import _url_key, available_files, load_history
from queue_store import ACTIVE


FAILURES = {
    'storage': '磁盘与文件权限', 'access': '登录与验证', 'site': '平台限制或不可用',
    'network': '网络连接', 'format': '格式与画质', 'media': '转换与校验', 'other': '其他错误',
}


def failure_kind(result):
    error = str(result.get('error') or '').casefold()
    for kind, words in (
            ('storage', ('no space left', 'disk full', 'errno 28', 'winerror 112', '空间不足', 'permission denied',
                         'winerror 32', 'winerror 33', 'winerror 5', 'access is denied', '被占用', '权限不足',
                         'sharing violation', 'errno 13', 'read-only file system')),
            ('format', ('requested format', 'format is not available', '画质', '格式不可用')),
            ('site', ('403', '412', '429', '404', 'unavailable', 'not available', 'private video', '已删除', '限流')),
            ('network', ('timeout', 'timed out', 'network', 'connection', 'proxyerror', 'dns', 'resolve host',
                         'unexpected_eof', '超时', '连接中断', '代理连接失败', '网络异常')),
            ('access', ('sign in', 'login', 'cookie', '验证身份', '登录', 'captcha', '401', 'not a bot')),
            ('media', ('ffmpeg', 'ffprobe', '校验', '转换', '编码', 'postprocess', 'merging'))):
        if any(word in error for word in words):
            return kind
    return 'other'


@dataclass(frozen=True)
class Candidate:
    key: str
    title: str
    url: str
    video_id: str = ''
    state: str = ''
    quality: str = ''
    history: bool = False

    def identities(self):
        url = _url_key(self.url)
        if url:
            yield ('url', *url)
        if self.video_id:
            platform = validate_host(self.url)
            part = url[2] if url and len(url) == 3 else ''
            yield ('id', platform, self.video_id, part)


def snapshot(flow, history=None):
    """Copy only primitive fields. Qt objects and mutable records stay on the GUI thread."""
    if history is not None:
        return tuple(Candidate(str(i), row.get('title', ''), row.get('url', ''), row.get('video_id', ''),
                               history=True) for i, row in enumerate(history))
    items = []
    for key, row in flow.items.items():
        preview = row.get('preview') or {}
        state = flow.downloads.get(key, {}).get('state', '')
        if row.get('duplicate_of'):
            state = 'duplicate'
        elif not preview or row.get('info_pending'):
            state = ('invalid' if row.get('state') == 'invalid' else
                     'parse_error' if row.get('error') and not row.get('info_pending') else 'pending')
        items.append(Candidate(key, preview.get('title') or row.get('url', ''),
                               preview.get('url') or row.get('url', ''), str(preview.get('id') or ''),
                               state, row.get('quality', 'best')))
    return tuple(items)


def file_state(row):
    """Missing requires evidence of a specific former MP4 on a reachable volume."""
    try:
        for path in available_files(row):
            if path.stat().st_size > 0:
                return 'available'
        root = Path(row['output'])
        if not root.is_absolute() or not stat.S_ISDIR(root.stat().st_mode):
            return 'unknown'
        paths = [Path(value) for value in row.get('files', [])]
        if not paths:
            return 'unknown'
        for path in paths:
            if path.suffix.lower() != '.mp4' or not path.is_relative_to(root):
                return 'unknown'
            try:
                path.lstat()
                return 'unknown'
            except FileNotFoundError:
                continue
        return 'missing'
    except (OSError, ValueError, KeyError):
        return 'unknown'


def check(candidates, roots, data_roots, active=()):
    """Read history once per pass. Prefer a live file over any number of missing copies."""
    rows = load_history(roots, data_roots=data_roots)
    index = defaultdict(list)
    for row in rows:
        url = _url_key(row['url'])
        if url:
            index[('url', *url)].append(row)
        if row['video_id']:
            part = url[2] if url and len(url) == 3 else ''
            index[('id', row['platform'], row['video_id'], part)].append(row)
    queued = {identity for item in active if item.state in ACTIVE | {'quality_pending'}
              for identity in item.identities()}
    seen = set()
    result = {}
    for item in candidates:
        if item.state in ('pending', 'invalid', 'duplicate', 'parse_error'):
            result[item.key] = item.state
            continue
        try:
            normalize_url(item.url)
            keys = set(item.identities()) or {('source', item.url)}
        except (TypeError, ValueError, AttributeError):
            result[item.key] = 'invalid'
            continue
        if item.state in ACTIVE | {'quality_pending'} or keys & queued:
            result[item.key] = 'queued'
        elif keys & seen:
            result[item.key] = 'duplicate'
        else:
            matches = {id(row): row for key in keys for row in index.get(key, ())}
            # A Bilibili archive stores the extractor ID without a part number. An
            # unqualified archive hit cannot prove that this specific part is present.
            if item.video_id and validate_host(item.url) == 'bilibili':
                for row in index.get(('id', 'bilibili', item.video_id, ''), ()):
                    if not row.get('url'):
                        matches[id(row)] = row
            if matches:
                states = {file_state(row) for row in matches.values()}
                status = 'available' if 'available' in states else 'unknown' if 'unknown' in states else 'missing'
            elif item.history or item.state in ('downloaded', 'skipped_archive', 'missing_file'):
                status = 'unknown'
            elif item.state in ('failed', 'cancelled', 'quality_skipped'):
                status = 'previous'
            else:
                status = 'new'
            result[item.key] = status
        seen.update(keys)
    return result
