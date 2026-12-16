"""Desktop workflow with no widget access from background threads."""

import copy
import math
import os
import queue
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from batch_workflow import BatchWorkflow, STATUSES
from collector import (
    DEFAULT_OUTPUT, ROOT, UPDATE_NOTICE, Settings, collect, error_hint,
    parse_inputs, preview_video, thumbnail_bytes,
)
from cover_cache import CoverCache, video_identity
from download_task import run_download
from download_plan import preferences, resolution
from live_queue import LiveQueue
from queue_store import ACTIVE
from preview_tasks import PreviewScheduler
from preview_workflow import fetch_preview_cover, fetch_preview_info, missing_preview_fields
from security_logging import redact_sensitive
from site_config import download_file_preferences
from download_checks import failure_kind
from updater import update_latest
from localization import format_count, tr


DOWNLOAD_CATEGORIES = {
    'quality_skipped': 'quality_skipped', 'quality_pending': 'quality_pending',
    'download_waiting': 'waiting', 'download_active': 'active', 'paused': 'paused',
    'failed': 'failed', 'missing_file': 'missing', 'downloaded': 'completed',
    'skipped_archive': 'completed', 'duplicate': 'completed', 'cancelled': 'cancelled',
}
PREVIEW_CANCELLED = '已取消解析和封面获取，已取得的信息保留，可单独重试。'
METADATA_DISABLED_REASON = '请在“下载文件管理”中开启“保存视频元数据”后再保存信息。'
ACTIVE_TRANSFER_STAGES = {
    'extracting': '准备下载', 'downloading': '下载中', 'processing': '正在处理文件',
    'encoding': '正在转换文件', 'verifying': '校验中',
}


class Signal:
    """Deliver controller notifications on the thread that calls poll or acts."""

    def __init__(self):
        self._callbacks = []

    def connect(self, callback):
        self._callbacks.append(callback)

    def emit(self, *args):
        for callback in tuple(self._callbacks):
            callback(*args)


class Workflow(LiveQueue, BatchWorkflow):
    def __init__(self, config, cover_cache=None, *, paths=None, directory_busy=lambda: False, queue_path=None):
        self.config = config
        self.paths = paths
        self.directory_busy = directory_busy
        self.output = str(paths.video_dir) if paths else config.get('output_directory') or str(DEFAULT_OUTPUT)
        self.download_mode = True
        self.items = {}
        self.downloads = {}
        self._download_requests = {}
        self.logs = deque(maxlen=1500)
        self.progress = {}
        self.speed_samples = deque(maxlen=301)
        self._speed_key = None
        self.status = UPDATE_NOTICE or tr('准备好了，添加链接即可开始。')
        self.running, self.task_kind = False, None
        self.paused_jobs, self.paused_settings = [], None
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self._workers = []
        self._closing = False
        self._queue_lock = threading.Lock()
        self._active_download_key, self._removed_download_keys = None, set()
        self._batch_counter, self._last_completed_batch = 0, 0
        self._own_cover_cache = cover_cache is None
        self._cover_cache = cover_cache if cover_cache is not None else CoverCache(paths.cache / 'covers' if paths else None)
        self._preview_scheduler = None
        self._preview_activity = False
        self._info_cache = OrderedDict()
        self.changed = Signal()
        self.status_changed = Signal()
        self.log_added = Signal()
        self.batch_finished = Signal()
        self.update_finished = Signal()
        self.directory_changed = Signal()
        self.preview_added = Signal()
        self._open_queue(paths.download_queue if paths else queue_path)

    @property
    def can_start(self):
        return not (self.running or self.paused_jobs or self._closing or self.directory_busy())

    @property
    def can_close(self):
        return (self._closing and not self.running
                and not any(worker.is_alive() for worker in self._workers)
                and (self._preview_scheduler is None or not self._preview_scheduler.workers_alive()))

    @property
    def active_download_key(self):
        with self._queue_lock:
            return self._active_download_key

    @property
    def current_download(self):
        """Read the same state consumed by the detailed-download table."""
        for state in ('download_active', 'download_waiting', 'paused'):
            for row in self.downloads.values():
                if row['state'] == state:
                    return row
        return None

    def download_counts(self):
        counts = dict.fromkeys(DOWNLOAD_CATEGORIES.values(), 0)
        for row in self.downloads.values():
            if category := DOWNLOAD_CATEGORIES.get(row['state']):
                counts[category] += 1
        return counts

    @property
    def speed_key(self):
        return self._speed_key

    @property
    def preview_busy(self):
        return any(item.get('info_pending') or item.get('cover_pending') for item in self.items.values())

    @property
    def can_pause(self):
        return (not self._closing and not self.running and bool(self.paused_jobs)
                or not self._closing and self.running and self.task_kind == 'download'
                and not self.pause.is_set() and not self.stop.is_set())

    @property
    def can_stop(self):
        return (not self._closing and
                (self.running and self.task_kind != 'update' and not self.stop.is_set()
                 or not self.running and (bool(self.paused_jobs) or self.preview_busy)))

    @property
    def can_stop_download(self):
        return self.can_stop and (self.task_kind == 'download' or bool(self.paused_jobs))

    def set_status(self, message):
        if self.status != message:
            self.status = message
            self.status_changed.emit(message)

    def settings(self):
        output = str(self.output).strip()
        if not output:
            raise ValueError(tr('请选择保存目录。'))
        return Settings(output=Path(output), download=self.download_mode,
                        site_profiles=copy.deepcopy(self.config.get('sites', {})),
                        segment_workers=self.config.get('segment_workers', 4),
                        output_profile=self.config.get('output_profile', 'editing'),
                        hardware_encoding=self.config.get('hardware_encoding', 'auto'),
                        data_directory=self.paths.data_dir if self.paths else None,
                        legacy_video_directories=tuple(self.config.get('history_directories', ())),
                        history_data_directories=tuple(self.config.get('history_data_directories', ())),
                        **download_file_preferences(self.config), **preferences(self.config))

    def set_paths(self, paths):
        switching = self.paths is not None and self.paths.data_dir != paths.data_dir
        if switching and (self.running or self.paused_jobs):
            raise ValueError(tr('请先完成或取消当前下载队列。'))
        if self._own_cover_cache and self.paths.data_dir != paths.data_dir:
            self._cover_cache = CoverCache(paths.cache / 'covers')
        self.paths = paths
        self.output = str(paths.video_dir)
        if switching:
            for key in self.downloads:
                self._cancel_preview_item(key)
                self.items.pop(key, None)
            self.downloads.clear()
            self._download_requests.clear()
            self._open_queue(paths.download_queue)
            self.changed.emit()

    def history_roots(self):
        return list(dict.fromkeys([str(self.output).strip() or str(DEFAULT_OUTPUT),
                                   str(DEFAULT_OUTPUT), *self.config.get('history_directories', [])]))

    def remember_directory(self, path, *, select=False):
        if not str(path).strip():
            return
        try:
            value = str(Path(path).expanduser().resolve())
        except (OSError, ValueError):
            return
        roots = self.config.setdefault('history_directories', [])
        changed = os.path.normcase(value) not in {os.path.normcase(p) for p in roots}
        if changed:
            roots.append(value)
        if select and self.config.get('output_directory') != value:
            self.config['output_directory'] = value
            changed = True
        if changed:
            self.directory_changed.emit()

    missing_preview_fields = staticmethod(missing_preview_fields)

    def _set_row_status(self, key, status, state=None):
        if item := self.items.get(key):
            item['status'] = status
            if state:
                item['state'] = state

    def _set_download_status(self, key, status, state):
        if (row := self.downloads.get(key)) is not None:
            row['status'] = status
            if state:
                row['state'] = state

    def _set_batch_status(self, key, status, state=None):
        self._set_row_status(key, status, state)
        if self.task_kind == 'download':
            self._set_download_status(key, status, state)

    def start_preview(self, text, *, automatic=False):
        if not self.can_preview:
            return []
        try:
            settings = self.settings()
            urls, errors = parse_inputs(text)
            if not urls and not errors and not automatic:
                raise ValueError(tr('请先粘贴视频链接。'))
        except ValueError as exc:
            self.set_status(str(exc))
            return []
        existing = {}
        for key, item in self.items.items():
            for url in (item.get('url'), (item.get('preview') or {}).get('url')):
                if url:
                    existing[url] = key
        jobs, duplicate_count = [], 0
        for url in urls:
            key = existing.get(url)
            if key:
                item = self.items[key]
                if (key in self.downloads or item.get('info_pending')
                        or item.get('preview') and not self.missing_preview_fields(item['preview'])
                        or any(job_key == key for job_key, _ in jobs)):
                    duplicate_count += 1
                    continue
                item.pop('error', None)
                item.pop('duplicate_of', None)
                self._set_row_status(key, '等待解析', 'preview_waiting')
            else:
                key = 'queue-' + uuid.uuid4().hex
                self.items[key] = {'url': url, 'quality': 'best', 'status': '等待解析', 'state': 'preview_waiting'}
                existing[url] = key
            jobs.append((key, url))
        for error in errors if not automatic else ():
            if any(item.get('url') == error['input'] and item.get('error') == error['error'] for item in self.items.values()):
                continue
            key = 'error-' + uuid.uuid4().hex
            self.items[key] = {'url': error['input'], 'error': error['error'], 'status': '链接无效', 'state': 'invalid'}
        if jobs:
            self._start_preview_jobs(jobs, settings)
        elif duplicate_count:
            self.set_status(format_count('未添加新视频，忽略 {0} 个已有链接。', duplicate_count))
        elif errors and not automatic:
            self.set_status(tr('请检查队列中的无效链接。'))
        if jobs or errors and not automatic:
            self.changed.emit()
        if jobs and self.queue_open:
            for key, _ in jobs:
                self.items[key]['added_during_download'] = True
            self.preview_added.emit([key for key, _ in jobs])
        return [key for key, _ in jobs]

    def _scheduler(self):
        if self._preview_scheduler is None:
            self._preview_scheduler = PreviewScheduler(
                self._fetch_preview_info, self._fetch_preview_cover,
                lambda kind, value: self.events.put((kind, value)))
        return self._preview_scheduler

    def _fetch_preview_info(self, source, settings, cancelled):
        return fetch_preview_info(source, settings, cancelled, extract=preview_video, log=self.log_event)

    def _fetch_preview_cover(self, info, settings, cancelled):
        data = fetch_preview_cover(info, settings, cancelled, cache=self._cover_cache,
                                   fetch=thumbnail_bytes, log=self.log_event)
        if data is None or cancelled.is_set():
            return None
        with Image.open(BytesIO(data)) as source, BytesIO() as result:
            source.draft('RGB', (900, 506))
            image = ImageOps.exif_transpose(source).convert('RGB')
            image.thumbnail((900, 506), Image.Resampling.LANCZOS)
            image.save(result, 'JPEG', quality=90)
            return result.getvalue()

    def _cached_preview(self, source):
        entry = self._info_cache.get(source)
        if entry is None or time.monotonic() - entry[0] >= 1800:
            return None
        self._info_cache.move_to_end(source)
        return copy.deepcopy(entry[1])

    def _remember_preview(self, source, data):
        for url in dict.fromkeys((source, data.get('url'))):
            if url:
                self._info_cache[url] = (time.monotonic(), copy.deepcopy(data))
                self._info_cache.move_to_end(url)
        while len(self._info_cache) > 256:
            self._info_cache.popitem(last=False)

    def _start_preview_jobs(self, jobs, settings, *, refresh=False):
        if not jobs:
            return
        scheduler = self._scheduler()
        for key, source in jobs:
            item = self.items[key]
            if item.get('info_pending') and not refresh:
                continue
            item['preview_settings'] = settings
            if not refresh and not item.get('preview'):
                cached = self._cached_preview(source)
                if cached is not None:
                    self._apply_preview(key, cached)
                    if not self.missing_preview_fields(cached):
                        continue
            if refresh:
                scheduler.cancel(key)
                item['cover_generation'] = item.get('cover_generation', 0) + 1
                item['cover_pending'] = False
            generation = item.get('info_generation', 0) + 1
            item.update(info_generation=generation, info_pending=True, info_cancelled=False,
                        parse_state='等待解析', preview_refresh=refresh)
            item.pop('error', None)
            item.pop('duplicate_of', None)
            self._update_preview_status(key)
            if scheduler.submit_info(key, generation, source, settings):
                self._preview_activity = True
        if self.preview_busy:
            self.set_status(tr('正在后台解析视频信息。信息就绪即可下载，封面独立获取。'))

    def _retry_jobs(self, keys, *, refresh):
        for key in keys:
            item = self.items.get(key)
            if not item or self.downloads.get(key, {}).get('state') in ACTIVE:
                continue
            preview = item.get('preview')
            if not refresh and (item.get('info_pending') or preview and not self.missing_preview_fields(preview)):
                continue
            urls, _ = parse_inputs(item.get('url', ''))
            if urls and (not refresh or preview):
                yield key, urls[0]

    def can_retry_preview(self, keys, *, refresh=False):
        return self.can_preview and next(self._retry_jobs(keys, refresh=refresh), None) is not None

    def _retry_info(self, keys, *, refresh):
        if not self.can_preview:
            return
        try:
            settings = self.settings()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        jobs = list(self._retry_jobs(keys, refresh=refresh))
        self._start_preview_jobs(jobs, settings, refresh=refresh)
        if jobs:
            self.changed.emit()

    def retry_preview(self, keys):
        self._retry_info(keys, refresh=False)

    def refresh_preview(self, keys):
        self._retry_info(keys, refresh=True)

    def _can_request_cover(self, key):
        item = self.items.get(key, {})
        return bool(item.get('preview') and not item.get('duplicate_of') and not self._closing
                    and not item.get('cover_pending')
                    and not (item.get('cover') and item.get('cover_state') == '获取成功'))

    def can_retry_cover(self, keys):
        return any(self._can_request_cover(key) for key in keys)

    def _request_cover(self, key):
        if not self._can_request_cover(key):
            return False
        item = self.items[key]
        try:
            settings = item.get('preview_settings') or self.settings()
        except ValueError:
            return False
        generation = item.get('cover_generation', 0) + 1
        item.update(cover_generation=generation, cover_pending=True, cover_cancelled=False,
                    cover_state='等待获取', cover_done=False)
        if self._scheduler().submit_cover(key, generation, dict(item['preview']), settings):
            self._preview_activity = True
            return True
        item['cover_pending'] = False
        return False

    def retry_cover(self, keys):
        changed = False
        for key in keys:
            changed = self._request_cover(key) or changed
        if changed:
            self.changed.emit()

    def _cancel_preview_item(self, key):
        item = self.items.get(key)
        if not item:
            return
        if self._preview_scheduler is not None:
            self._preview_scheduler.cancel(key)
        for kind in ('info', 'cover'):
            item[kind + '_generation'] = item.get(kind + '_generation', 0) + 1
            item[kind + '_pending'] = False
            item[kind + '_cancelled'] = True
        preview = item.get('preview')
        item['parse_state'] = ('等待解析' if not preview else
                               '部分成功' if self.missing_preview_fields(preview) else '信息解析成功')
        if not item.get('cover'):
            item.update(cover_state='等待获取', cover_done=True)
        self._update_preview_status(key)

    def cancel_preview(self, keys):
        candidates = [key for key in keys if key in self.items
                      and (self.items[key].get('info_pending') or self.items[key].get('cover_pending'))]
        for key in candidates:
            self._cancel_preview_item(key)
        if candidates:
            self.changed.emit()

    def _update_preview_status(self, key):
        item = self.items[key]
        if (item.get('download_result') or item.get('state') in
                ('download_waiting', 'download_active', 'paused', 'metadata_waiting', 'metadata_active')):
            return
        text = item.get('parse_state', '等待解析')
        if item.get('duplicate_of'):
            self._set_row_status(key, '重复链接', 'duplicate')
        elif item.get('info_cancelled') and not item.get('preview'):
            self._set_row_status(key, '解析已取消', 'preview_cancelled')
        elif item.get('preview'):
            if item.get('info_cancelled'):
                text += ' · 刷新已取消'
            elif item.get('cover_state') == '获取失败':
                text = '部分成功 · 封面失败'
            self._set_row_status(key, text, 'preview_ready')
        else:
            state = {'正在解析': 'preview_running', '解析失败': 'preview_failed'}.get(text, 'preview_waiting')
            self._set_row_status(key, text, state)

    def _apply_preview(self, key, data, *, refresh=False):
        item = self.items[key]
        duplicate = next((other for other, row in self.items.items()
                          if other != key and (row.get('preview') or {}).get('url') == data.get('url')), None)
        if duplicate is not None:
            item.update(duplicate_of=duplicate, error='重复视频，队列中已有相同视频。', info_pending=False,
                        parse_state='信息解析成功')
            self._set_row_status(key, '重复链接', 'duplicate')
            return
        previous = item.get('preview')
        old_identity = video_identity(previous) if previous else None
        data = dict(data)
        if previous and not refresh:
            data = {**data, **{name: value for name, value in previous.items()
                              if value is not None and value != '' and value != []}}
        data['qualities'] = [q for q in data.get('qualities') or []
                             if isinstance(q, dict) and type(q.get('height')) is int and q['height'] > 0
                             and isinstance(q.get('label'), str)]
        if not previous or not item.get('manual_quality'):
            item['quality'] = self.default_quality(data)
        item.pop('error', None)
        item.update(preview=data, info_pending=False, info_cancelled=False,
                    parse_state='部分成功' if self.missing_preview_fields(data) else '信息解析成功')
        if old_identity and old_identity != video_identity(data):
            self._scheduler().cancel(key, 'cover')
            item.update(cover=None, cover_done=False, cover_state='等待获取', cover_pending=False,
                        cover_cancelled=False, cover_generation=item.get('cover_generation', 0) + 1)
        self._remember_preview(item['url'], data)
        self._request_cover(key)
        self._update_preview_status(key)

    def _handle_preview(self, event):
        key, kind = event.get('item_id'), event.get('kind')
        item = self.items.get(key)
        if self._closing or item is None or kind not in ('info', 'cover'):
            return
        expected_source = item['url'] if kind == 'info' else (item.get('preview') or {}).get('url')
        if event.get('generation') != item.get(kind + '_generation') or event.get('source') != expected_source:
            return
        state = event.get('state')
        state_field = 'parse_state' if kind == 'info' else 'cover_state'
        if state in ('queued', 'running'):
            waiting, running = ('等待解析', '正在解析') if kind == 'info' else ('等待获取', '正在获取')
            item[state_field] = waiting if state == 'queued' else running
        else:
            item[kind + '_pending'] = False
            if state == 'succeeded' and kind == 'info':
                self._apply_preview(key, event['value'], refresh=item.get('preview_refresh', False))
            elif state == 'succeeded':
                item.update(cover=event['value'], cover_done=True, cover_state='获取成功')
                item.pop('cover_error', None)
            elif state == 'failed':
                error = redact_sensitive(str(event.get('error') or '请求未成功'))
                if kind == 'info':
                    hint = redact_sensitive(error_hint(error))
                    item.update(error=error if error == hint else error + '\n' + hint,
                                parse_state='部分成功' if item.get('preview') else '解析失败')
                else:
                    item.update(cover_error=error, cover_done=True, cover_state='获取失败')
                self.log_event(('信息解析失败：' if kind == 'info' else '封面获取失败：') + error)
            elif state == 'cancelled':
                item[kind + '_cancelled'] = True
                item[state_field] = '等待解析' if kind == 'info' else '等待获取'
        self._update_preview_status(key)

    def default_quality(self, data):
        options = data.get('qualities') or []
        cap = self.config.get('default_quality', '1080')
        if cap == 'best':
            return 'best'
        preferred = max((q for q in options if q['height'] <= int(cap)), key=lambda q: q['height'], default={})
        minimum = preferences(self.config)['minimum_quality']
        if resolution(preferred) < minimum:
            return 'best'
        return str(preferred['height']) if preferred else 'best'

    def refresh_plan(self):
        for key, item in self.items.items():
            if (item.get('preview') and not item.get('manual_quality')
                    and self.downloads.get(key, {}).get('state') not in ACTIVE):
                item['quality'] = self.default_quality(item['preview'])
        self.changed.emit()

    def set_quality(self, keys, quality):
        changed = False
        for key in keys:
            item = self.items.get(key)
            if not item or not item.get('preview') or self.downloads.get(key, {}).get('state') in ACTIVE:
                continue
            item.update(quality=quality, manual_quality=True)
            changed = True
        if changed:
            self.changed.emit()

    def remove_disabled_reason(self, keys):
        if self._closing:
            return tr('程序正在关闭。')
        if not keys:
            return tr('请先选择任务。')
        if self.running and self.stop.is_set():
            return tr('正在暂停或取消，请稍候。')
        if self.running and self.task_kind != 'download':
            return tr('请等待当前操作结束。')
        if self.running and not any(key != self.active_download_key for key in keys):
            return tr('当前任务正在处理。可先取消下载，结束后再删除。')
        return ''

    def remove(self, keys):
        keys = list(keys)
        if self.remove_disabled_reason(keys):
            return []
        with self._queue_lock:
            removed = [key for key in keys if key in self.items
                       and (not self.running or key != self._active_download_key)]
            if self.running:
                self._removed_download_keys.update(removed)
        for key in removed:
            self._cancel_preview_item(key)
            self.items.pop(key, None)
            self.downloads.pop(key, None)
            self._download_requests.pop(key, None)
        if removed:
            self._drop_queued(removed)
            self.changed.emit()
        return removed

    def remove_downloads(self, keys):
        keys = tuple(key for key in dict.fromkeys(keys) if key in self.downloads)
        if self.remove_disabled_reason(keys):
            return []
        with self._queue_lock:
            removed = [key for key in keys if not self.running or key != self._active_download_key]
            if self.running:
                self._removed_download_keys.update(removed)
        for key in removed:
            row = self.downloads.pop(key)
            self._download_requests.pop(key, None)
            item = self.items.get(key)
            if item and item.get('state') == row['state'] and row['state'] in ACTIVE | {'quality_pending'}:
                item.pop('state')
                item.pop('progress', None)
                item.pop('download_result', None)
                self._update_preview_status(key)
        if removed:
            self._drop_queued(removed)
            self.changed.emit()
        return removed

    def _downloadable(self, key):
        item = self.items.get(key, {})
        return bool(item.get('preview') and not item.get('duplicate_of')
                    and (not self.queue_open or key not in self.downloads))

    def bulk_candidates(self):
        """A new batch must not silently retry restored, cancelled or finished tasks."""
        if not self.download_mode and not self.queue_open:
            return list(self.items)
        return [key for key in self.items if key not in self.downloads]

    def metadata_disabled_reason(self):
        return (tr(METADATA_DISABLED_REASON)
                if not self.download_mode and not download_file_preferences(self.config)['save_metadata'] else '')

    def download_disabled_reason(self, keys, *, selection=False, force=False):
        if self._closing:
            return tr('程序正在关闭。')
        if self.queue_open and force:
            return tr('请在当前队列结束后重新下载。')
        if not self.can_submit:
            return tr('请等待当前任务结束。')
        if self.directory_busy():
            return tr('正在复制旧目录数据，请等待迁移完成。')
        if not force and not self.queue_open and (reason := self.metadata_disabled_reason()):
            return reason
        if not keys:
            return tr('请先选择任务。') if selection else tr('请先添加视频链接，解析完成后即可下载。')
        if any(self._downloadable(key) for key in keys):
            return ''
        if self.queue_open and any(key in self.downloads for key in keys):
            return tr('任务已在下载队列中，请选择新解析的视频。')
        if any(self.items.get(key, {}).get('parse_state') == '解析失败' for key in keys):
            return tr('尚无解析成功的任务，可右键重试。')
        if all(self.items.get(key, {}).get('duplicate_of') for key in keys):
            return tr('选中任务与队列中的视频重复，请选择原任务。')
        return tr('解析完成后即可下载。')

    def start_download(self, keys, *, force=False):
        keys = list(dict.fromkeys(keys))
        if reason := self.download_disabled_reason(keys, selection=True, force=force):
            self.set_status(reason)
            return False
        try:
            settings = self.settings()
        except ValueError as exc:
            self.set_status(str(exc))
            return False
        if self.queue_open:
            settings = replace(settings, download=True)
        if force:
            settings = replace(settings, download=True, force_download=True,
                               force_download_id=uuid.uuid4().hex[:12])
        self._start_download_jobs([(key, dict(self.items[key])) for key in keys if self._downloadable(key)], settings)
        return True

    def retry_download_reason(self, key):
        if not self.can_start:
            return tr('请等待当前任务结束，或继续已暂停的下载。')
        if self.downloads.get(key, {}).get('state') not in ('failed', 'cancelled'):
            return tr('请选择一项失败或已取消的下载任务。')
        return ''

    def retry_download(self, key):
        if self.retry_download_reason(key):
            return False
        return self._retry_downloads([key])

    def failed_downloads(self, kind=None):
        return [key for key, row in self.downloads.items()
                if row['state'] == 'failed' and key in self._download_requests
                and (kind is None or failure_kind(row.get('download_result') or {}) == kind)]

    def retry_failure_category(self, kind):
        return self._retry_downloads(self.failed_downloads(kind))

    def retry_all_failed(self):
        return self._retry_downloads(self.failed_downloads())

    def pending_quality(self):
        return [key for key, row in self.downloads.items()
                if row['state'] == 'quality_pending' and key in self._download_requests]

    def resolve_quality(self, keys, accept):
        selected = set(keys)
        pending = [key for key in self.pending_quality() if key in selected]
        if not pending or not self.can_start:
            return False
        if accept:
            jobs = [(key, {**self.downloads[key], '_retry_settings': replace(
                self._download_requests[key], quality_policy='best')}) for key in pending]
            self._start_download_jobs(jobs, jobs[0][1]['_retry_settings'], select_output=False)
        else:
            for key in pending:
                state = 'quality_skipped'
                self._set_row_status(key, STATUSES[state], state)
                self._set_download_status(key, STATUSES[state], state)
                for item in (self.items[key], self.downloads[key]):
                    result = item.get('download_result') or {}
                    hint = result.get('hint', '').removesuffix('请在下载队列确认或跳过。')
                    item['download_result'] = dict(result, status=state, hint=hint + '已手动跳过。')
                    item['progress'] = {'key': key, 'stage': state}
            self.set_status(tr('已跳过 {0} 项，剩余 {1} 项待确认。').format(len(pending), len(self.pending_quality())))
            self._save_queue()
            self.changed.emit()
        return True

    def _retry_downloads(self, keys):
        if not keys or not self.can_start:
            return False
        jobs = [(key, {**self.downloads[key], '_retry_settings': self._download_requests[key]}) for key in keys]
        self._start_download_jobs(jobs, self._download_requests[keys[0]], select_output=False)
        return True

    def redownload_history(self, row):
        keys = self.redownload_rows([row])
        return keys[0] if keys else None

    def redownload_rows(self, rows):
        if not self.can_start or not rows or not all(row.get('url') for row in rows):
            return []
        try:
            settings = replace(self.settings(), download=True, force_download=True,
                               force_download_id=uuid.uuid4().hex[:12])
        except ValueError as exc:
            self.set_status(str(exc))
            return []
        jobs = []
        for row in rows:
            key = 'history-' + uuid.uuid4().hex[:12]
            item = {'url': row['url'], 'preview': {'url': row['url'], 'title': row.get('title'),
                    'id': row.get('video_id'), 'platform': row.get('platform'), 'qualities': []},
                    'quality': 'best', 'download_result': dict(row)}
            self.items[key] = item
            jobs.append((key, dict(item)))
        self._start_download_jobs(jobs, settings)
        return [key for key, _ in jobs]

    def _launch_worker(self, target, args=()):
        worker = threading.Thread(target=target, args=args, daemon=True)
        self._workers = [item for item in self._workers if item.is_alive()]
        self._workers.append(worker)
        worker.start()

    def _begin(self, task_kind, message):
        self.running = True
        self.task_kind = task_kind
        self.stop.clear()
        self.pause.clear()
        self.paused_jobs, self.paused_settings = [], None
        self.progress = {}
        self.set_status(message)

    def _start_download_jobs(self, jobs, settings, *, select_output=True):
        if settings.download:
            self._submit_videos(jobs, settings, select_output=select_output)
            return
        self.speed_samples.clear()
        self._speed_key = None
        with self._queue_lock:
            self._active_download_key = None
            self._removed_download_keys.clear()
        self._begin('download' if settings.download else 'metadata', format_count('已开始处理 {0} 个视频', len(jobs)))
        for key, job in jobs:
            self._set_row_status(key, '等待保存信息', 'metadata_waiting')
            self.items[key].pop('progress', None)
            self.items[key].pop('download_result', None)
        self.remember_directory(settings.output, select=select_output)
        self._batch_counter += 1
        self._launch_worker(self.download_worker, (jobs, settings, self._batch_counter))
        self.changed.emit()

    def download_worker(self, jobs, settings, batch_id=None):
        super().download_worker(jobs, settings, batch_id, download=run_download, collect_info=collect)

    @staticmethod
    def _transfer_video(url, settings, **kwargs):
        return run_download(url, settings, **kwargs)

    def request_pause(self):
        if not self.can_pause:
            return False
        if not self.running:
            jobs, settings = self.paused_jobs, self.paused_settings
            self.paused_jobs, self.paused_settings = [], None
            self._submit_videos(jobs, settings, select_output=False)
        else:
            self.pause.set()
            self.stop.set()
            if key := self.active_download_key:
                self.items[key].pop('progress', None)
            self.progress = {'stage': 'pausing'}
            self.set_status(tr('正在暂停，已下载部分会保留。'))
            self.changed.emit()
        return True

    def request_stop(self):
        if not self.can_stop:
            return False
        if self.running:
            self.stop.set()
            if key := self.active_download_key:
                self.items[key].pop('progress', None)
            self.progress = {'stage': 'stopping'}
            self.set_status(tr('正在停止网络请求与文件处理，已下载部分会保留。'))
        elif self.paused_jobs:
            for key, _ in self.paused_jobs:
                self._set_row_status(key, '已取消', 'cancelled')
                self._set_download_status(key, '已取消', 'cancelled')
            self.paused_jobs, self.paused_settings = [], None
            self.pause.clear()
            self.stop.clear()
            self._save_queue()
            self.progress = {'stage': 'cancelled'}
            self.set_status(tr('已停止，未完成文件已保留，可重新开始下载。'))
        else:
            self.cancel_preview(self.items)
            self.set_status(tr(PREVIEW_CANCELLED))
        self.changed.emit()
        return True

    def log_event(self, message):
        self.events.put(('log', redact_sensitive(str(message))))

    def start_update(self):
        if not self.can_start:
            return False
        self._begin('update', tr('正在检查采集组件更新…'))
        proxy = self.config.get('update_proxy') or None

        def worker():
            try:
                directory = self.paths.updates if self.paths else ROOT / 'updates'
                result = update_latest(directory, proxy=proxy,
                                       emit=lambda msg: self.events.put(('update_status', msg)))
                self.events.put(('updated', result))
            except Exception as exc:
                self.log_event('更新失败：' + str(exc))
                self.events.put(('updated', {'status': 'failed'}))

        self._launch_worker(worker)
        self.changed.emit()
        return True

    @staticmethod
    def _redact_fields(data):
        clean = dict(data)
        for field in ('error', 'hint', 'detail'):
            if clean.get(field):
                clean[field] = redact_sensitive(str(clean[field]))
        return clean

    def _record_speed(self, key, event):
        if self._speed_key != key:
            self.speed_samples.clear()
            self._speed_key = key
        speed = event.get('speed')
        if (event['stage'] != 'downloading' or not isinstance(speed, (int, float))
                or not math.isfinite(speed) or speed < 0):
            return
        now = time.monotonic()
        samples = self.speed_samples
        while samples and now - samples[0][0] > 60:
            samples.popleft()
        # Keep the latest measured rate in each 200 ms interval.
        if samples and int(now * 5) == int(samples[-1][0] * 5):
            samples.pop()
        samples.append((now, speed))

    def _handle_progress(self, value):
        key, stage = value.get('key'), value['stage']
        if key not in self.items:
            return
        if stage in ACTIVE_TRANSFER_STAGES:
            if self.stop.is_set():
                return
            if self.task_kind == 'download':
                self._record_speed(key, value)
                self._set_batch_status(key, ACTIVE_TRANSFER_STAGES[stage], 'download_active')
            else:
                self._set_row_status(key, '正在保存信息', 'metadata_active')
        else:
            self._set_batch_status(key, '已取消' if stage == 'cancelled' else STATUSES.get(stage, stage), stage)
        self.progress = self._redact_fields(value)
        self.items[key]['progress'] = self.progress
        if self.task_kind == 'download' and (row := self.downloads.get(key)) is not None:
            progress = dict(self.progress)
            if stage != 'downloading':
                last_transfer = row.get('progress', {})
                for field in ('downloaded', 'total'):
                    if field in last_transfer:
                        progress.setdefault(field, last_transfer[field])
            row['progress'] = progress

    def _handle_batch_finished(self, value):
        if value['batch_id'] <= self._last_completed_batch:
            return
        self._last_completed_batch = value['batch_id']
        self.running, self.task_kind = False, None
        self.paused_jobs = value.get('remaining', []) if value['paused'] else []
        self.paused_settings = value['settings'] if self.paused_jobs else None
        if self.paused_jobs:
            self.progress = {'stage': 'paused'}
        elif value['stopped']:
            self.progress = {'stage': 'cancelled'}
        self.set_status(self.batch_summary(value['counts']))
        if not self._closing:
            self.batch_finished.emit(value)

    def _handle_update_finished(self, value):
        self.running, self.task_kind = False, None
        status = value['status']
        message = (tr('更新失败，当前版本仍可使用，请检查网络或日志。') if status == 'failed'
                   else tr('已安装 {0}，关闭并重新打开程序后生效。').format(value['version']) if status == 'installed'
                   else tr('当前 {0} 已是最新正式版。').format(value['version']))
        self.set_status(message)
        if not self._closing:
            self.update_finished.emit(value)

    def poll(self):
        changed = False
        for _ in range(150):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'log':
                self.logs.append(value)
                self.log_added.emit(value)
                continue
            changed = True
            if kind == 'preview_task':
                self._handle_preview(value)
            elif kind in ('queue_result', 'queue_progress'):
                self._video_event(kind, value)
            elif kind == 'row_status':
                key, label = value
                state = {'处理中': 'download_active', '等待继续': 'paused', '未执行': 'cancelled'}.get(label)
                if self.task_kind == 'metadata' and state == 'download_active':
                    state, label = 'metadata_active', '正在保存信息'
                if state == 'download_active' and key != self._speed_key:
                    self.speed_samples.clear()
                    self._speed_key = key
                self._set_batch_status(key, '已取消' if state == 'cancelled' else label, state)
            elif kind == 'download_result':
                key, result = value
                if key in self.items:
                    result = self._redact_fields(result)
                    self.items[key]['download_result'] = result
                    if self.task_kind == 'download' and (row := self.downloads.get(key)) is not None:
                        row['download_result'] = result
                    if result.get('status'):
                        stage = result['status']
                        self._set_batch_status(key, '已取消' if stage == 'cancelled' else STATUSES.get(stage, stage), stage)
            elif kind == 'progress':
                self._handle_progress(value)
            elif kind == 'batch_done':
                self._handle_batch_finished(value)
            elif kind == 'update_status':
                self.set_status(redact_sensitive(str(value)))
            elif kind == 'updated':
                self._handle_update_finished(value)
        if self._dispatch():
            changed = True
        if self._preview_activity and not self.preview_busy and not self._closing:
            self._preview_activity = False
            if self.queue_open and not self.stop.is_set():
                ready = sum(self._downloadable(key) for key in self.items)
                if ready:
                    self.set_status(format_count('已解析 {0} 个待加入的视频，点击“加入队列”即可追加。', ready))
            elif self.can_start and self.status != tr(PREVIEW_CANCELLED):
                self.set_status(tr('信息与封面任务已处理。可下载就绪项目，失败项目可单独重试。'))
        if changed:
            self.changed.emit()

    def close(self):
        if self._closing:
            return
        self._closing = True
        if self._preview_scheduler is not None:
            self._preview_scheduler.shutdown()
        if self.running:
            if self.task_kind == 'download' and not self.stop.is_set():
                self.pause.set()
            self.stop.set()
            if self.task_kind == 'download':
                self._save_queue()
        if not self.can_close:
            self.set_status(tr('正在等待后台任务结束并关闭窗口…'))
        self.changed.emit()
