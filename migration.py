"""Copy recognized VideoCollector records into a managed data directory."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import tempfile

from download_history import (_central_history, _legacy_history, _linked, _media_filename,
                              _metadata_paths, _path, available_files)
from path_manager import PathManager


@dataclass
class MigrationResult:
    copied: int = 0
    unchanged: int = 0
    archive_entries_added: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    video_roots: list[Path] = field(default_factory=list)


def _inside(path, root):
    try:
        relative = path.relative_to(root)
        if path.resolve() != path:
            return False
        current = root
        for name in relative.parts:
            current /= name
            if _linked(current):
                return False
        return True
    except (OSError, ValueError):
        return False


def _read(path, root):
    if not _inside(path, root):
        raise ValueError('检测到链接或目录外的文件，已跳过。')
    return path.read_bytes()


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def _write_bytes(path, data, *, replace=False):
    """Publish a complete file, preserving an existing destination by default."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.vc-migrate-',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        elif os.name == 'nt':
            os.rename(temporary, path)  # Windows rename fails if the destination exists.
        else:
            os.link(temporary, path)  # Atomic creation on platforms where rename replaces.
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _copy(path, data, paths, result, *, rename=True):
    digest = hashlib.sha256(data).hexdigest()[:16]
    target = path
    n = 1
    while _inside(target, paths.data_dir):
        try:
            _write_bytes(target, data)
        except FileExistsError:
            if target.is_file() and _read(target, paths.data_dir) == data:
                result.unchanged += 1
                return target
            if not rename:
                result.conflicts.append(f'已保留现有文件 {path.name}')
                return None
            suffix = digest if n == 1 else f'{digest}-{n}'
            target = path.with_name(f'{path.stem}-migrated-{suffix}{path.suffix}')
            n += 1
        else:
            result.copied += 1
            if target != path:
                result.conflicts.append(f'{path.name} 已保留，复制为 {target.name}')
            return target
    raise ValueError('目标文件位于数据目录之外，或路径包含链接。')


def _archive_entries(data):
    for line in data.decode('utf-8-sig').splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            yield (parts[0].casefold(), parts[1].strip()), line.strip()


def _merge_archive(file, source, paths, result):
    incoming = list(_archive_entries(_read(file, source)))
    prior = _read(paths.archive, paths.data_dir) if paths.archive.exists() or _linked(paths.archive) else b''
    seen = {key for key, _ in _archive_entries(prior)}
    fresh = []
    for key, line in incoming:
        if key not in seen:
            fresh.append(line)
            seen.add(key)
    if not fresh:
        result.unchanged += 1
        return
    # Preserve every old byte; publish the union atomically under the data lock.
    separator = b'\n' if prior and not prior.endswith(b'\n') else b''
    _write_bytes(paths.archive, prior + separator + ('\n'.join(fresh) + '\n').encode('utf-8'),
                 replace=paths.archive.exists())
    result.archive_entries_added += len(fresh)


def _absolute_root(value):
    if isinstance(value, str) and Path(value).is_absolute():
        return _path(value, Path.cwd())
    return None


def _media_root(value, source):
    return _absolute_root(value) or source


def _media_path(value, root, data_root):
    path = _path(value, root)
    return path if path and path.is_relative_to(root) and not path.is_relative_to(data_root) else None


def _remember_root(result, root, paths):
    if not root.is_relative_to(paths.data_dir) and root not in result.video_roots:
        result.video_roots.append(root)


def _copy_metadata(path, source, paths, known, result):
    raw = _read(path, source)
    old = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(old, dict):
        raise ValueError('元数据必须是 JSON 对象。')
    root = _media_root(old.get('video_root'), source)
    flat = old.get('output_layout') == 'flat' or path.parent == source / 'metadata' and not old.get('output_layout')
    directory = root if flat else (_media_path(old.get('directory'), root, paths.data_dir) or path.parent)
    if not directory.is_relative_to(root) or directory.is_relative_to(paths.data_dir):
        raise ValueError('元数据中的视频目录无效。')
    layout = 'flat' if directory == root else 'folder'
    metadata = {**old, 'video_root': str(root), 'directory': str(directory), 'output_layout': layout}
    detected = _media_filename(metadata.get('media_filename'), directory)
    candidate = detected.name if detected else ''
    proven = known.get((directory, str(old.get('platform') or ''), str(old.get('id') or '')), set())
    if not candidate and len(proven) == 1:
        candidate = next(iter(proven)).name
    confirmed = bool(candidate and not old.get('metadata_only')
                     and (old.get('media_confirmed') is True or (directory / candidate) in proven))
    metadata.update(media_confirmed=confirmed)
    if candidate:
        metadata['media_filename'] = candidate
    else:
        metadata.pop('media_filename', None)
    already_central = old.get('video_root') and path.parent == PathManager.legacy(source).metadata
    token = hashlib.sha256(str(path).encode('utf-8')).hexdigest()[:24]
    name = path.name if already_central else f'legacy-{token}.json'
    target = _copy(paths.metadata / name, raw if metadata == old else _json_bytes(metadata), paths, result)
    _remember_root(result, root, paths)
    return target, metadata


def _copy_report(path, source, paths, metadata_files, result):
    report = json.loads(_read(path, source).decode('utf-8-sig'))
    if not isinstance(report, dict) or not isinstance(report.get('items'), list):
        raise ValueError('无法识别任务报告。')
    rows = []
    for item in report['items']:
        if not isinstance(item, dict):
            continue
        metadata_ref = _path(item.get('metadata'), source)
        target, metadata = metadata_files.get(metadata_ref, (None, {}))
        root = _media_root(item.get('video_root') or report.get('video_root') or metadata.get('video_root'), source)
        directory = _media_path(item.get('directory') or metadata.get('directory'), root, paths.data_dir)
        if item.get('output_layout') == 'flat' and not root.is_relative_to(paths.data_dir):
            directory = root
        row = {**item, 'video_root': str(root)}
        if target is not None:
            row['metadata'] = str(target)
        else:
            row.pop('metadata', None)
        for field, key in (('platform', 'platform'), ('video_id', 'id'), ('title', 'title'), ('url', 'webpage_url')):
            if not row.get(field) and metadata.get(key):
                row[field] = metadata[key]
        for field in ('files', 'confirmed_files'):
            values = item.get(field)
            if isinstance(values, list):
                row[field] = [str(media) for value in values
                              if (media := _media_path(value, root, paths.data_dir))
                              and media.suffix.lower() == '.mp4']
        if directory is not None:
            row['directory'] = str(directory)
        else:
            row.pop('directory', None)
        if directory == root:
            row['output_layout'] = 'flat'
        elif directory is not None:
            row['output_layout'] = 'folder'
        if not row.get('media_filename') and metadata.get('media_filename'):
            row['media_filename'] = metadata['media_filename']
        _remember_root(result, root, paths)
        rows.append(row)
    _copy(paths.reports / path.name, _json_bytes({**report, 'items': rows}), paths, result)


def _files(directory, pattern):
    if not _linked(directory):
        yield from (path for path in sorted(directory.glob(pattern)) if path.is_file())


def migrate_legacy(source: Path, paths: PathManager) -> MigrationResult:
    """Copy a legacy mixed root or a former data directory; leave source files in place."""
    from download_targets import lock_data_directory

    source = Path(source).expanduser().resolve()
    if not source.is_dir() or source.is_relative_to(paths.data_dir):
        raise ValueError('请选择有效的旧下载目录或旧数据目录。')
    paths.validate()
    result = MigrationResult()

    def attempt(path, operation, *args, **kwargs):
        try:
            return operation(path, *args, **kwargs)
        except (OSError, ValueError) as exc:
            result.errors.append(f'{path.name}：{exc}')
            return None

    # An old sidecar without a confirmation can be associated using its
    # recorded final file. As with normal history, failed reports stay unproven.
    known = {}
    current_rows = _central_history(source) + _legacy_history([source], skip=(paths.data_dir,))
    for row in current_rows:
        files = available_files(row)
        if files and row['directory']:
            key = Path(row['directory']), row['platform'], row['video_id']
            known.setdefault(key, set()).update(files)

    with lock_data_directory(paths):
        metadata = {}
        for path in _metadata_paths(source, skip=(paths.data_dir,)):
            if copied := attempt(path, _copy_metadata, source, paths, known, result):
                metadata[path] = copied
        old_paths = PathManager.legacy(source)
        for path in _files(old_paths.reports, '*.json'):
            attempt(path, _copy_report, source, paths, metadata, result)
        if old_paths.archive.exists() or _linked(old_paths.archive):
            attempt(old_paths.archive, _merge_archive, source, paths, result)

        def copy_bytes(path, target, *, rename):
            _copy(target, _read(path, source), paths, result, rename=rename)

        for name, target in (('settings.json', paths.settings), ('history-hidden.json', paths.hidden)):
            for old in (source / 'config' / name, source / name):
                if old.is_file() or _linked(old):
                    attempt(old, copy_bytes, target, rename=False)
        for folder in (source / 'config' / 'cookies', source / 'cookies'):
            for path in _files(folder, '*.cookies.txt'):
                attempt(path, copy_bytes, paths.cookies / path.name, rename=False)
        for path in [*_files(source / 'logs', '*.log'), *_files(source, 'cli.log')]:
            attempt(path, copy_bytes, paths.logs / path.name, rename=True)
    return result
