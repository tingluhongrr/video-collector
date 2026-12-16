"""Inventory user-owned app data. Only exact, reviewed cache/log entries are removable."""
from dataclasses import dataclass
from datetime import date
import os
from pathlib import Path
import re
import stat


@dataclass(frozen=True)
class Entry:
    path: Path
    size: int
    mtime: int
    device: int
    inode: int


def _plain(path, directory=False):
    details = path.lstat()
    if getattr(details, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    if directory:
        return details if stat.S_ISDIR(details.st_mode) else None
    if stat.S_ISREG(details.st_mode) and details.st_nlink == 1:
        return details
    return None


def _inside(folder, root):
    if not folder.is_absolute() or not folder.is_relative_to(root) or '..' in folder.parts:
        return False
    return bool(_plain(folder, True)) and folder.resolve(strict=True) == folder


def _entry(path):
    details = _plain(path)
    if details:
        return Entry(path, details.st_size, details.st_mtime_ns, details.st_dev, details.st_ino)


def locations(paths):
    return {'covers': paths.cache / 'covers', 'logs': paths.logs, 'cookies': paths.cookies}


def can_remove(kind, name):
    if kind == 'covers':
        return bool(re.fullmatch(r'[0-9a-f]{64}\.cover', name))
    if kind == 'logs' and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}\.log', name):
        try:
            return date.fromisoformat(name[:-4]) < date.today()
        except ValueError:
            pass
    return False


def inspect_data(paths):
    totals = {key: [0, 0] for key in (*locations(paths), 'parts')}
    removable = {'covers': [], 'logs': []}
    incomplete = set()

    def files(folder, root, kind):
        try:
            if not _inside(folder, root):
                incomplete.add(kind)
                return
            with os.scandir(folder) as entries:
                for item in entries:
                    yield Path(item.path)
        except FileNotFoundError:
            return
        except (RuntimeError, OSError):
            incomplete.add(kind)

    def include(kind, path):
        try:
            item = _entry(path)
        except OSError:
            incomplete.add(kind)
            return
        if not item:
            return
        totals[kind][0] += 1
        totals[kind][1] += item.size
        if can_remove(kind, path.name):
            removable[kind].append(item)

    for kind, directory in locations(paths).items():
        for path in files(directory, paths.data_dir, kind):
            if (kind == 'covers' and can_remove(kind, path.name)
                    or kind == 'logs' and re.fullmatch(r'\d{4}-\d{2}-\d{2}\.log', path.name)
                    or kind == 'cookies' and path.name.endswith('.cookies.txt')):
                include(kind, path)

    # Current transfers are staged under cache/transfers/<id>. Also recognize
    # older downloads beside videos. These partial files are never removable.
    def partials(directory, root, depth):
        for path in files(directory, root, 'parts'):
            try:
                if path.name.endswith('.part'):
                    include('parts', path)
                elif path.name.endswith('.vc-range') and _plain(path, True):
                    for child in files(path, root, 'parts'):
                        if re.fullmatch(r'part-\d{4}', child.name):
                            include('parts', child)
                elif depth and _plain(path, True) and path not in (paths.data_dir, paths.cache):
                    partials(path, root, depth - 1)
            except OSError:
                incomplete.add('parts')

    partials(paths.cache / 'transfers', paths.data_dir, 1)
    if paths.video_dir.parent != paths.video_dir:
        partials(paths.video_dir, paths.video_dir, 1)
    return totals, removable, incomplete


def remove_reviewed(paths, kind, items):
    """Revalidate each individual entry after the confirmation dialog. Never delete a directory."""
    if kind not in ('logs', 'covers'):
        raise ValueError('Unsupported cleanup category')
    directory = locations(paths)[kind]
    removed = freed = skipped = 0
    for item in items:
        path = item.path
        try:
            if (path.parent != directory or not can_remove(kind, path.name)
                    or not _inside(directory, paths.data_dir) or _entry(path) != item):
                skipped += 1
                continue
            path.unlink()
            removed += 1
            freed += item.size
        except (RuntimeError, OSError):
            skipped += 1
    return removed, freed, skipped
