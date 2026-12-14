"""Keep output names unique and preserve task destinations across retries."""
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from path_manager import PathManager


_WINDOWS_DEVICE = re.compile(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]', re.I)


@contextmanager
def lock_data_directory(paths):
    """Keep two processes from writing the same media or archive simultaneously."""
    state = paths.reports
    state.mkdir(parents=True, exist_ok=True)
    with (state / '.download.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise RuntimeError('该保存目录正在写入其他视频任务，请等任务结束后重试。') from exc
        yield  # Closing the handle also releases the lock after a forced stop.


def lock_output_directory(output):
    paths = output if isinstance(output, PathManager) else PathManager.legacy(output)
    return lock_data_directory(paths)


def filename_title(value):
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\ud800-\udfff]', '_', str(value or '')).strip().rstrip('. ')
    title = title or '未命名视频'
    if _WINDOWS_DEVICE.fullmatch(title.partition('.')[0].rstrip(' ')):
        title = '_' + title
    return title


def utf16_length(value):
    return len(str(value).encode('utf-16-le')) // 2


def truncate_filename(value, limit):
    stem = value.encode('utf-16-le')[:limit * 2].decode('utf-16-le', errors='ignore').rstrip('. ') or '_'
    safe = filename_title(stem)
    return truncate_filename(safe, limit) if safe != stem else stem


def filename_budget(directory):
    # Reserve space for extension, stream and temporary suffixes.
    budget = min(180, 240 - utf16_length(directory) - 1 - 32)
    if budget < 1:
        raise ValueError('保存目录路径过长，请选择更短的保存位置后重试。')
    return budget


def safe_video_id(video_id, limit=64):
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', video_id)
    if safe == video_id and 0 < len(safe) <= limit:
        return safe
    digest = hashlib.sha256(video_id.encode()).hexdigest()[:12]
    return f'{safe[:limit - 13]}-{digest}'


@dataclass(frozen=True)
class VideoTarget:
    directory: Path
    stem: str
    day: str

    @property
    def media(self):
        return self.directory / (self.stem + '.mp4')

    def metadata_path(self, paths, layout, platform, video_id):
        if paths.video_dir != paths.data_dir:
            identity = f'{platform}_{safe_video_id(video_id, 32)}'
            return paths.metadata / f'{identity}-{self.storage_key()}.json'
        if layout == 'folder':
            return self.directory / 'metadata.json'
        return paths.metadata / (self.stem + '.json')

    def storage_key(self):
        return hashlib.sha256(os.path.normcase(str(self.media)).encode('utf-8')).hexdigest()[:24]

    def staging_directory(self, paths):
        staging = paths.cache / 'transfers' / self.storage_key()
        if staging.resolve() != staging:
            raise ValueError('下载暂存目录包含指向其他位置的链接，请检查数据目录。')
        if filename_budget(staging) < len('media'):
            raise ValueError('数据目录路径过长，请选择更短的位置后重试。')
        staging.mkdir(parents=True, exist_ok=True)
        return staging


def _move_exclusive(source, destination):
    if os.name == 'nt':
        os.rename(source, destination)
    else:
        os.link(source, destination)
        source.unlink()


def publish_media(source, destination, check_cancel):
    """Publish verified media without overwriting an existing user's file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        try:
            _move_exclusive(source, destination)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, 'winerror', None) != 17:
                raise
        # The temporary file holds only media bytes. The final name is committed
        # atomically once a transfer across drives has finished.
        with source.open('rb') as original, tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix='.vc-transfer-', suffix='.part', delete=False) as copy:
            temporary = Path(copy.name)
            while block := original.read(1024 * 1024):
                check_cancel()
                copy.write(block)
            copy.flush()
            os.fsync(copy.fileno())
        check_cancel()
        _move_exclusive(temporary, destination)
        source.unlink()
    except FileExistsError as exc:
        raise FileExistsError(f'目标视频已存在，已保留原文件：{destination.name}') from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def folder_target(output, platform, info, day, retry_id='', suffix=''):
    title = filename_title(info.get('title'))
    identity = f"[{platform}_{safe_video_id(str(info['id']))}]"
    copy = f' [重下-{retry_id}]' if retry_id else ''
    directory = output / day / f'{truncate_filename(title, 40)} {identity}{copy}{suffix}'
    stem = filename_title(info.get('_collector_stem') or title)
    return VideoTarget(directory, truncate_filename(stem, filename_budget(directory)), day)


def _read_record(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def metadata_at(path):
    if path.resolve() != path:
        raise ValueError('元数据保存路径包含指向其他位置的链接，请检查下载目录。')
    return _read_record(path)


def _reported_target(output, row):
    layout = row.get('output_layout')
    directory, stem, day = (row.get(field) for field in ('directory', 'filename_stem', 'download_date'))
    if not all(isinstance(value, str) and value for value in (directory, stem, day)):
        return None
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        return None
    directory = Path(directory)
    try:
        if (directory.resolve() != directory or not directory.is_relative_to(output)
                or filename_title(stem) != stem or utf16_length(stem) > filename_budget(directory)):
            return None
    except (OSError, ValueError):
        return None
    if layout == 'flat' and directory == output:
        return VideoTarget(directory, stem, day)
    if layout == 'folder' and directory.parent == output / day and directory != output:
        return VideoTarget(directory, stem, day)
    return None


def _report_targets(paths, layout):
    # Randomized report names are timestamp-prefixed. Oldest claims establish
    # ownership if a report is duplicated during export or migration.
    reports = set(paths.reports.glob('*.json'))
    if paths.video_dir != paths.data_dir:
        reports.update(PathManager.legacy(paths.video_dir).reports.glob('*.json'))
    for path in sorted(reports, key=lambda path: (path.name, str(path.parent))):
        items = _read_record(path).get('items')
        if not isinstance(items, list):
            continue
        for row in items:
            if not isinstance(row, dict) or row.get('output_layout') != layout:
                continue
            if target := _reported_target(paths.video_dir, row):
                yield (row.get('platform'), row.get('video_id'), row.get('force_download_id', '')), target


def _legacy_folder(output, candidate, platform, video_id, retry_id):
    """Recognize folders from v1.3.1, including a forced task resumed another day."""
    paths = [candidate.directory / 'metadata.json']
    if retry_id:
        suffix = f' [重下-{retry_id}]'
        paths.extend(path for path in output.glob('*/*/metadata.json') if path.parent.name.endswith(suffix))
    for path in paths:
        if path.resolve() != path or path.parent.parent.parent != output:
            continue
        data = _read_record(path)
        if (data.get('platform') != platform or str(data.get('id')) != video_id
                or data.get('force_download_id', retry_id) != retry_id):
            continue
        budget = filename_budget(path.parent)
        stem = data.get('filename_stem') or truncate_filename(filename_title(data.get('title')), budget)
        if isinstance(stem, str) and filename_title(stem) == stem and utf16_length(stem) <= budget:
            return VideoTarget(path.parent, stem, path.parent.parent.name)
    return None


def _stems_overlap(left, right):
    # A final path can otherwise collide with yt-dlp's .fNNN, .temp and .part paths.
    return left == right or left.startswith(right + '.') or right.startswith(left + '.')


def select_video_target(paths, platform, info, day, layout, retry_id=''):
    """Choose one target per video and retry identifier while holding the root lock."""
    if not isinstance(paths, PathManager):
        paths = PathManager.legacy(paths)
    output = paths.video_dir
    video_id = str(info['id'])
    identity = platform, video_id, retry_id
    claims = {}
    for owner, target in _report_targets(paths, layout):
        key = (target.stem if layout == 'flat' else str(target.directory)).casefold()
        claimed_by = claims.setdefault(key, owner)
        if owner == identity and claimed_by == identity:
            return target
    if layout == 'folder':
        candidate = folder_target(output, platform, info, day, retry_id)
        if previous := _legacy_folder(output, candidate, platform, video_id, retry_id):
            return previous
        attempt = 2
        while (candidate.directory.exists() or candidate.directory.is_symlink()
               or str(candidate.directory).casefold() in claims):
            candidate = folder_target(output, platform, info, day, retry_id, f' [{attempt}]')
            attempt += 1
        if candidate.directory.resolve() != candidate.directory:
            raise ValueError('视频保存路径包含指向其他位置的链接，请检查下载目录。')
        return candidate

    budget = filename_budget(output)
    title = filename_title(info.get('_collector_stem') or info.get('title'))
    copy = f' [重下-{retry_id}]' if retry_id else ''
    entries = {value.casefold() for path in output.iterdir() for value in (path.name, path.stem)}
    metadata = PathManager.legacy(output).metadata
    # Compare names even when saving is disabled so a later metadata write
    # cannot take a basename that already belongs to another record.
    if metadata.resolve() == metadata and metadata.is_dir():
        claims.update((path.stem.casefold(), None) for path in metadata.glob('*.json'))
    occupied = claims.keys() | entries
    for attempt in range(len(occupied) + 2):
        identifier = f' [{platform}_{safe_video_id(video_id, 25)}]' if attempt == 1 else ''
        ordinal = f' [{attempt}]' if attempt > 1 else ''
        suffix = identifier + ordinal + copy
        remaining = budget - utf16_length(suffix)
        if remaining < 1:
            if attempt == 1:
                continue
            raise ValueError('保存目录路径过长，请选择更短的保存位置后重试。')
        # A suffix alone cannot resolve a conflict with an earlier dotted
        # prefix, such as another video's planned .f137 stream name.
        base = title.replace('.', '_') if attempt else title
        stem = truncate_filename(base, remaining) + suffix
        key = stem.casefold()
        if not any(_stems_overlap(key, name) for name in occupied):
            return VideoTarget(output, stem, day)
    raise ValueError('找不到可用的文件名，请选择其他保存位置后重试。')
