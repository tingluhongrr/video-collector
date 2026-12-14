"""Resolve per-user storage without relying on the program install directory."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from persistence import atomic_json


_VIDEO_FOLDER = 'Videos'
_DATA_FOLDER = 'VideoCollector_Data'


def _known_folder(folder_id):
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    from uuid import UUID

    guid = (ctypes.c_uint32 * 4).from_buffer_copy(UUID(folder_id).bytes_le)
    shell = ctypes.WinDLL('shell32')
    ole = ctypes.WinDLL('ole32')
    query = shell.SHGetKnownFolderPath
    query.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                      ctypes.POINTER(ctypes.c_void_p))
    query.restype = ctypes.c_long
    free = ole.CoTaskMemFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = None
    result = ctypes.c_void_p()
    try:
        if query(ctypes.byref(guid), 0x4000, None, ctypes.byref(result)) == 0 and result.value:
            return Path(ctypes.wstring_at(result.value))
    finally:
        if result.value:
            free(result)
    return None


def _user_folder(folder_id, name):
    try:
        return _known_folder(folder_id) or Path.home() / name
    except (OSError, AttributeError):
        return Path.home() / name


def legacy_default_output():
    return _user_folder('18989b1d-99b5-455b-841c-ab7c74e4ddfc', 'Videos') / 'VideoCollector'


def _location_file():
    local = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else os.environ.get('XDG_CONFIG_HOME')
    base = Path(local) if local else Path.home() / ('AppData/Local' if os.name == 'nt' else '.config')
    return base / 'VideoCollector' / 'directory-location.json'


def _json_object(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _stored_directory(value):
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else None


def _overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


@dataclass(frozen=True)
class PathManager:
    video_dir: Path
    data_dir: Path
    _legacy: bool = False

    def __post_init__(self):
        for name in ('video_dir', 'data_dir'):
            path = Path(getattr(self, name)).expanduser()
            object.__setattr__(self, name, path.resolve())

    @classmethod
    def legacy(cls, output):
        """Explicit compatibility for earlier Python callers with a single root."""
        return cls(output, output, _legacy=True)

    @classmethod
    def for_parent(cls, parent):
        """Use the two standard child directories of a selected folder."""
        parent = Path(parent).expanduser().resolve()
        paths = cls(parent / _VIDEO_FOLDER, parent / _DATA_FOLDER)
        if paths.storage_parent != parent:
            raise ValueError('该文件夹中的 Videos 或 VideoCollector_Data 指向其他位置。请选择其他文件夹。')
        return paths

    @property
    def storage_parent(self):
        parent = self.data_dir.parent
        if self.data_dir == parent / _DATA_FOLDER and self.video_dir == parent / _VIDEO_FOLDER:
            return parent
        return None

    @property
    def metadata(self):
        return self.data_dir / 'metadata'

    @property
    def reports(self):
        return self.data_dir / 'reports'

    @property
    def config(self):
        return self.data_dir if self._legacy else self.data_dir / 'config'

    @property
    def settings(self):
        return self.config / 'settings.json'

    @property
    def download_queue(self):
        return self.config / 'download-queue.sqlite3'

    @property
    def hidden(self):
        return self.config / 'history-hidden.json'

    @property
    def logs(self):
        return self.data_dir / 'logs'

    @property
    def archive(self):
        return self.data_dir / 'archive.txt'

    @property
    def cache(self):
        return self.data_dir / ('.cache' if self._legacy else 'cache')

    @property
    def cookies(self):
        return self.config / 'cookies'

    @property
    def updates(self):
        return self.data_dir / 'updates'

    def validate(self, install_dir=None):
        if self._legacy:
            return
        if _overlap(self.video_dir, self.data_dir):
            raise ValueError('视频目录和程序数据目录必须不同，且不能相互包含。')
        if install_dir is not None:
            installation = Path(install_dir).resolve()
            if any(_overlap(root, installation) for root in (self.video_dir, self.data_dir)):
                raise ValueError('请选择与程序安装目录分开的位置。')
        for directory in (self.config, self.reports, self.metadata, self.logs,
                          self.cache, self.cookies, self.updates):
            if not directory.resolve().is_relative_to(self.data_dir):
                raise ValueError('程序数据子目录链接到外部位置，请选择其他数据目录。')
        for filename in (self.settings, self.archive, self.hidden):
            if filename.is_symlink():
                raise ValueError('程序数据文件指向其他位置，请选择其他数据目录。')

    def ensure(self, install_dir=None):
        self.validate(install_dir)
        for directory in (self.video_dir, self.data_dir, self.config, self.reports, self.logs):
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryFile(dir=directory):
                    pass
            except OSError as exc:
                raise OSError(f'无法写入目录 {directory}。请选择有写入权限的位置。') from exc


def default_paths(parent=None):
    parent = Path(parent) if parent is not None else _user_folder('374DE290-123F-4565-9164-39C4925E467B', 'Downloads')
    return PathManager(parent / _VIDEO_FOLDER, parent / _DATA_FOLDER)


class PathLocator:
    """Keep only the selected data root in the small per-user locator."""
    def __init__(self, *, default_parent=None, location_file=None):
        self.defaults = default_paths(default_parent)
        self.location_file = Path(location_file) if location_file is not None else _location_file()

    def load(self):
        location = _json_object(self.location_file)
        data = _stored_directory(location.get('data_directory')) or self.defaults.data_dir
        saved = _json_object(PathManager(self.defaults.video_dir, data).settings)
        video = _stored_directory(saved.get('output_directory'))
        if video is None:
            video = data.parent / _VIDEO_FOLDER if data == data.parent / _DATA_FOLDER else self.defaults.video_dir
        paths = PathManager(video, data)
        paths.validate()
        return paths

    def save(self, paths):
        paths.validate()
        atomic_json(self.location_file, {'data_directory': str(paths.data_dir)})


def load_paths():
    """Inspect the selected roots without creating or changing user files."""
    return PathLocator().load()
