"""从指定保存目录的报告、视频信息和归档中恢复下载历史；不联网、不改动文件。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from path_manager import PathManager


PLATFORMS = {'youtube', 'bilibili', 'douyin'}


def _json(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _path(value, root):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        return None
    try:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (root / path).resolve()
    except (OSError, ValueError):
        return None


def _path_key(path):
    return os.path.normcase(str(path))


def final_video_name(path, *, confirmed=False):
    # 分轨和 FFmpeg 临时合并文件不能当成最终视频；明确成功报告中记录的
    # 最终文件除外，因为用户的真实标题也可能恰好以 .temp / .f137 结尾。
    return path.suffix.lower() == '.mp4' and (
        confirmed or not re.search(r'\.(?:f[\w-]+|temp|part)\.mp4$', path.name, re.I))


def _complete_file(path, *, confirmed=False):
    try:
        return final_video_name(path, confirmed=confirmed) and path.is_file()
    except (OSError, ValueError):
        return False


def available_files(row):
    """供界面复用的最终文件检查，保留明确成功报告的文件名确认。"""
    status = row.get('status') or row.get('stage')
    if row.get('availability') in ('missing', 'unknown') or status in ('failed', 'paused', 'cancelled', 'processing', 'missing_file'):
        return []
    files = row.get('files') or []
    if not isinstance(files, list):
        return []
    confirmations = row.get('confirmed_files') or []
    confirmed = {_path_key(value) for value in confirmations if isinstance(value, str)}
    if status == 'downloaded':
        confirmed.update(_path_key(value) for value in files if isinstance(value, str))
    result = []
    for value in files:
        if isinstance(value, str):
            path = Path(value)
            if _complete_file(path, confirmed=_path_key(path) in confirmed):
                result.append(path)
    return result


def _url_key(value):
    """只对受支持站点的视频链接消除分享参数，B站分 P 保留。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
        query = parse_qs(parsed.query)
        if host in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'):
            video_id = query.get('v', [''])[0] if parsed.path == '/watch' else ''
            if host == 'youtu.be':
                video_id = parsed.path.strip('/')
            elif match := re.fullmatch(r'/(?:shorts|embed)/([^/]+)/?', parsed.path):
                video_id = match[1]
            if video_id:
                return 'youtube', video_id
        if host in ('bilibili.com', 'www.bilibili.com', 'm.bilibili.com'):
            if match := re.fullmatch(r'/video/([^/]+)/?', parsed.path):
                return 'bilibili', match[1], query.get('p', ['1'])[0]
        if host in ('douyin.com', 'www.douyin.com', 'iesdouyin.com', 'www.iesdouyin.com'):
            match = re.fullmatch(r'/(?:video|share/video)/(\d+)/?', parsed.path)
            video_id = match[1] if match else query.get('modal_id', [''])[0]
            if video_id:
                return 'douyin', video_id
    except (ValueError, TypeError):
        pass
    return None


def _identity(data, directory=None):
    url = data.get('url') or data.get('webpage_url') or data.get('input') or ''
    url = url if isinstance(url, str) else ''
    key = _url_key(url)
    platform = str(data.get('platform') or '').lower()
    video_id = str(data.get('video_id') or data.get('id') or '')
    if directory and (match := re.search(r'\[(youtube|bilibili|douyin)_(.+?)\](?:\s.*)?$', directory.name)):
        platform = platform or match[1]
        video_id = video_id or match[2]
    if key:
        platform = platform or key[0]
        # B站 URL 的 BV 号不是多 P 视频的提取器 ID，优先保留元数据 ID。
        if not video_id and key[0] != 'bilibili':
            video_id = key[1]
    return platform, video_id, url


def _files_in(directory):
    try:
        return sorted((p.resolve() for p in directory.glob('*.mp4') if _complete_file(p)), key=str)
    except (OSError, ValueError):
        return []


def _media_filename(value, directory):
    if (directory is None or not isinstance(value, str) or not value
            or any(character in value for character in '/\\:\0')
            or Path(value).suffix.lower() != '.mp4'):
        return None
    path = _path(value, directory)
    return path if path and path.parent == directory else None


def _row(data, root, *, metadata=None, directory=None, date='', data_root=None):
    metadata = metadata or {}
    directory = directory or _path(data.get('directory'), root)
    layout = data.get('output_layout') or metadata.get('output_layout')
    if layout == 'flat':
        directory = root
    if directory is None and (meta_path := _path(data.get('metadata'), root)):
        directory = meta_path.parent
    if data_root is not None and (
        directory is None or not directory.is_relative_to(root) or directory.is_relative_to(data_root)
    ):
        directory = None
    platform, video_id, url = _identity({**metadata, **data}, directory)
    expected = _media_filename(data.get('media_filename') or metadata.get('media_filename'), directory)
    paths = []
    for value in data.get('files', []) if isinstance(data.get('files'), list) else []:
        if (path := _path(value, root)) and path.suffix.lower() == '.mp4':
            if data_root is not None and (
                not path.is_relative_to(root) or path.is_relative_to(data_root)
                or directory is not None and path.parent != directory
            ):
                continue
            if _path_key(path) not in {_path_key(p) for p in paths}:
                paths.append(path)
    if directory is None and paths:
        directory = paths[0].parent
    if not layout and directory == root and not (root / 'metadata.json').is_file():
        layout = 'flat'
    if expected and (not paths or layout == 'flat' and expected not in paths):
        paths = [expected]
    if not paths and directory and not layout and data_root is None:
        paths = _files_in(directory)
    confirmations = []
    for value in data.get('confirmed_files', []) if isinstance(data.get('confirmed_files'), list) else []:
        if (path := _path(value, root)) and path in paths:
            confirmations.append(str(path))
    if data.get('status') == 'downloaded' or data.get('media_confirmed') is True:
        confirmations = [str(path) for path in paths]
    confirmed = {_path_key(path) for path in confirmations}
    existing = [path for path in paths if _complete_file(path, confirmed=_path_key(path) in confirmed)]
    availability = 'available' if existing else 'missing' if paths or directory else 'unknown'
    title = data.get('title') or metadata.get('title') or video_id or '未命名视频'
    return {'title': str(title), 'url': url, 'input': str(data.get('input') or url),
            'platform': platform, 'video_id': video_id,
            'download_date': str(data.get('download_date') or metadata.get('download_date') or date),
            'files': [str(path) for path in paths], 'confirmed_files': confirmations,
            'directory': str(directory or ''),
            'availability': availability, 'output': str(root), 'output_layout': layout or '',
            'media_filename': expected.name if expected else ''}


def _linked(path):
    return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()


def _metadata_paths(root, *, skip=()):
    # 不跟随目录链接，也不遍历缓存、依赖或报告目录。
    try:
        for directory, subdirs, filenames in os.walk(root, followlinks=False):
            subdirs[:] = [name for name in subdirs if not name.startswith('.')
                          and name not in ('reports', 'node_modules', '__pycache__')
                          and (Path(directory) != root or name != 'metadata')
                          and (Path(directory) / name) not in skip
                          and not _linked(Path(directory) / name)]
            legacy_metadata = Path(directory) / 'metadata.json'
            if 'metadata.json' in filenames and not _linked(legacy_metadata):
                yield legacy_metadata
        shared = root / 'metadata'
        if not _linked(shared):
            yield from (path for path in shared.glob('*.json') if not _linked(path))
    except OSError:
        return


def _archive(path):
    entries = set()
    try:
        if _linked(path):
            return entries
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) == 2 and parts[0].lower() in PLATFORMS and parts[1].strip():
                entries.add((parts[0].lower(), parts[1].strip()))
    except (OSError, UnicodeError):
        pass
    return entries


def _record_key(row):
    if row['files']:
        return 'files', tuple(sorted(_path_key(path) for path in row['files']))
    if row['directory'] and row['output_layout'] != 'flat':
        return 'directory', _path_key(row['directory'])
    return 'identity', _path_key(row['output']), row['platform'], row['video_id'], _url_key(row['url'])


def _roots(roots):
    if isinstance(roots, (str, Path)):
        roots = [roots]
    seen = set()
    for value in roots:
        root = _path(str(value), Path.cwd()) if value is not None else None
        if root is not None and _path_key(root) not in seen:
            seen.add(_path_key(root))
            yield root


def _legacy_history(roots, *, skip=()):
    rows = []
    for root in roots:
        paths = PathManager.legacy(root)
        archived = _archive(paths.archive)
        root_rows = []
        incomplete_directories, successful_directories = set(), set()
        confirmed_by_directory = {}
        try:
            reports = sorted(paths.reports.glob('*.json'), reverse=True) if not _linked(paths.reports) else []
        except OSError:
            reports = []
        for report_path in reports:
            if _linked(report_path):
                continue
            report = _json(report_path)
            items = report.get('items', [])
            if report.get('mode') == 'metadata' or not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                status = item.get('status')
                directory = _path(item.get('directory'), root)
                meta_path = _path(item.get('metadata'), root)
                directory = directory or (meta_path.parent if meta_path else None)
                legacy = not item.get('output_layout') and (directory != root or (root / 'metadata.json').is_file())
                if legacy and status in ('paused', 'failed', 'cancelled', 'processing'):
                    if directory:
                        incomplete_directories.add(_path_key(directory))
                    for value in item.get('files', []) if isinstance(item.get('files'), list) else []:
                        if path := _path(value, root):
                            incomplete_directories.add(_path_key(path.parent))
                if status not in ('downloaded', 'skipped_archive', 'missing_file'):
                    continue
                if not (item.get('files') or item.get('directory') or item.get('video_id')):
                    # 旧版跳过记录没有路径和 ID，归档行会补上，避免制造重复空记录。
                    continue
                metadata = _json(meta_path) if meta_path and meta_path.is_relative_to(root) else {}
                row = _row(item, root, metadata=metadata,
                           date=str(report.get('created_at') or '')[:10])
                if (row['output_layout'] == 'flat' and status != 'downloaded'
                        and not row['confirmed_files'] and row['availability'] == 'available'):
                    row['availability'] = 'missing'
                root_rows.append(row)
                if legacy and status == 'downloaded' and row['directory']:
                    key = _path_key(row['directory'])
                    successful_directories.add(key)
                    confirmed_by_directory.setdefault(key, []).extend(row['confirmed_files'])
        for row in root_rows:
            key = _path_key(row['directory'])
            if not row['output_layout'] and key in incomplete_directories and key not in successful_directories:
                row['availability'] = 'missing'
        for metadata_path in _metadata_paths(root, skip=skip):
            metadata = _json(metadata_path)
            if not metadata or metadata.get('metadata_only') is True:
                continue
            if metadata_path.parent == root / 'metadata' or metadata.get('output_layout'):
                # v1.3.2 metadata describes exactly one file. In particular an
                # unfinished sidecar cannot claim a different MP4 in the shared root.
                shared = metadata_path.parent == root / 'metadata'
                directory = root if shared else metadata_path.parent
                layout = 'flat' if shared else metadata.get('output_layout')
                if metadata.get('media_confirmed') is not True:
                    continue
                if not (filename := _media_filename(metadata.get('media_filename'), directory)):
                    continue
                data = {**metadata, 'files': [str(filename)], 'output_layout': layout}
                root_rows.append(_row(data, root, directory=directory))
                continue
            directory_key = _path_key(metadata_path.parent)
            final_files = confirmed_by_directory.get(directory_key, [])
            data = {**metadata, 'files': final_files, 'confirmed_files': final_files} if final_files else metadata
            row = _row(data, root, directory=metadata_path.parent)
            identity = row['platform'], row['video_id']
            if directory_key in incomplete_directories and directory_key not in successful_directories:
                # 暂停或失败的转换可能已留下 Title.mp4，但文件尚未完成和确认。
                # 即使扩展名看起来正常，也不能仅靠 metadata 将其推断为成功。
                row['availability'] = 'missing'
            # 仅采集信息和下载失败也会保存 metadata，不能据此声称下载成功。
            if row['availability'] == 'available' or identity in archived:
                root_rows.append(row)
        known = {(row['platform'], row['video_id']) for row in root_rows}
        for platform, video_id in sorted(archived - known):
            root_rows.append(_row({'platform': platform, 'video_id': video_id,
                                   'title': f'{platform} · {video_id}'}, root))
        rows.extend(root_rows)
    return rows


def _central_json_files(directory, *, newest=False):
    try:
        if not _linked(directory):
            for path in sorted(directory.glob('*.json'), reverse=newest):
                if path.is_file() and not _linked(path):
                    yield path
    except OSError:
        return


def _explicit_video_root(value):
    if isinstance(value, str):
        try:
            if Path(value).is_absolute():
                return _path(value, Path.cwd())
        except (OSError, ValueError):
            return None
    return None


def _central_history(data_root):
    paths = PathManager.legacy(data_root)
    rows = []
    for file in _central_json_files(paths.reports, newest=True):
        report = _json(file)
        items = report.get('items')
        if report.get('mode') == 'metadata' or not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or item.get('status') not in ('downloaded', 'skipped_archive', 'missing_file'):
                continue
            root = _explicit_video_root(item.get('video_root') or report.get('video_root'))
            if root is None or root.is_relative_to(data_root):
                continue
            row = _row(item, root, date=str(report.get('created_at') or '')[:10], data_root=data_root)
            if item.get('status') != 'downloaded' and not row['confirmed_files'] and row['availability'] == 'available':
                row['availability'] = 'missing'
            rows.append(row)
    for file in _central_json_files(paths.metadata):
        metadata = _json(file)
        if metadata.get('metadata_only') is True or metadata.get('media_confirmed') is not True:
            continue
        root = _explicit_video_root(metadata.get('video_root'))
        if root is None or root.is_relative_to(data_root):
            continue
        directory = root if metadata.get('output_layout') == 'flat' else _path(metadata.get('directory'), root)
        if not directory or not directory.is_relative_to(root) or directory.is_relative_to(data_root):
            continue
        if filename := _media_filename(metadata.get('media_filename'), directory):
            data = {**metadata, 'files': [str(filename)]}
            rows.append(_row(data, root, directory=directory, data_root=data_root))
    known = {(row['platform'], row['video_id']) for row in rows}
    for platform, video_id in sorted(_archive(paths.archive) - known):
        rows.append(_row({'platform': platform, 'video_id': video_id,
                          'title': f'{platform} · {video_id}'}, data_root))
    return rows


def load_history(roots, *, data_roots=()):
    """Read the current and former data directories and legacy mixed layouts."""
    data_roots = tuple(_roots(data_roots))
    video_roots = tuple(root for root in _roots(roots) if root not in data_roots)
    rows = [row for root in data_roots for row in _central_history(root)]
    rows.extend(_legacy_history(video_roots, skip=data_roots))
    known = {(row['platform'], row['video_id']) for row in rows
             if row['video_id'] and (row['files'] or row['directory'])}
    combined = {}
    for row in rows:
        key = _record_key(row)
        identity = row['platform'], row['video_id']
        if not row['directory'] and not row['files'] and row['video_id']:
            if identity in known:
                continue
            key = 'archive', identity
        previous = combined.get(key)
        if previous is None:
            combined[key] = row
        else:
            # 报告通常有下载日期，而 metadata 保留提取器 ID；合并互补字段。
            for field in ('title', 'url', 'input', 'platform', 'video_id', 'download_date'):
                if not previous[field] and row[field]:
                    previous[field] = row[field]
            previous['confirmed_files'] = list(dict.fromkeys(previous['confirmed_files'] + row['confirmed_files']))
            if row['availability'] == 'available':
                previous['availability'] = 'available'
    return sorted(combined.values(), key=lambda row: (row['download_date'], row['title']), reverse=True)


def find_download(output, platform, video_id, url, *, data_roots=(), legacy_video_roots=()):
    """优先返回原文件仍存在的匹配记录，其次返回已知缺失和仅归档记录。"""
    requested_url = _url_key(url)
    matches = []
    for row in load_history([output, *_roots(legacy_video_roots)], data_roots=data_roots):
        candidate_url = _url_key(row['url'])
        # 即使旧报告误用了同一个 ID，也不能把另一分 P 文件作为原文件。
        if (platform == 'bilibili' and requested_url and candidate_url
                and requested_url[0] == candidate_url[0] == 'bilibili'
                and requested_url[2] != candidate_url[2]):
            continue
        same_id = row['platform'] == platform and row['video_id'] == str(video_id)
        same_url = bool(requested_url and candidate_url == requested_url)
        if same_id or same_url:
            matches.append(row)
    return min(matches, key=lambda row: {'available': 0, 'missing': 1, 'unknown': 2}[row['availability']]) if matches else None


def search_history(rows, query):
    """标题、链接、编号、平台、下载日期和路径均可搜索（忽略大小写）。"""
    words = str(query or '').casefold().split()
    if not words:
        return list(rows)
    result = []
    for row in rows:
        haystack = ' '.join(str(row.get(field) or '') for field in (
            'title', 'url', 'input', 'platform', 'video_id', 'download_date', 'directory', 'output'))
        haystack += ' ' + ' '.join(row.get('files') or [])
        if all(word in haystack.casefold() for word in words):
            result.append(row)
    return result
