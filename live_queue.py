"""Qt queue controller. Only the UI thread owns the pending order and task state."""
from collections import Counter
from dataclasses import dataclass, field, replace
import time

from batch_workflow import STATUSES
from collector import error_hint
from queue_store import FINISHED, QUEUE_ERRORS, QueueStore
from security_logging import redact_sensitive
from localization import format_count, tr


@dataclass
class DownloadBatch:
    number: int
    settings: object
    pending: list = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    outputs: dict = field(default_factory=dict)
    total: int = 0
    ready_at: float = 0.0

    def append(self, key, request):
        self.pending.append(key)
        self.outputs[str(request.output)] = None
        self.total += 1


class LiveQueue:
    def _open_queue(self, path):
        self._batch = None
        self._store = QueueStore(path) if path else None
        self.queue_warning = ''
        self.restored_count = 0
        if not self._store:
            return
        try:
            restored = self._store.load(self.settings())
        except QUEUE_ERRORS:
            self._store = None
            self.queue_warning = tr('队列文件无法读取。已保留原文件，本次新任务仅在当前窗口有效。')
            self.set_status(self.queue_warning)
            return
        for key, row, request in restored:
            self.downloads[key] = row
            self._download_requests[key] = request
            self.items[key] = dict(row, parse_state='已恢复', manual_quality=True, cover_state='可重新获取封面')
        self.restored_count = len(restored)
        self._set_paused([k for k, row in self.downloads.items() if row['state'] == 'paused'])
        if self._store.invalid:
            self.queue_warning = format_count('有 {0} 条队列记录无法识别，已保留，未执行。', self._store.invalid)
        if self.queue_warning:
            self.set_status(self.queue_warning)
        elif self.paused_jobs:
            self.set_status(format_count('已恢复 {0} 项未完成任务，点击“继续下载”后按原顺序执行。', len(self.paused_jobs)))
        elif self.pending_quality():
            self.set_status(format_count('上次有 {0} 项待确认画质，请在下载队列处理。', len(self.pending_quality())))
        elif self.restored_count:
            self.set_status(format_count('已恢复 {0} 条下载队列记录。', self.restored_count))

    def _save_queue(self, *, changed=None):
        if self._store is None:
            return
        try:
            self._store.save(self.downloads, self._download_requests,
                             changed=None if self.queue_warning else changed)
        except (KeyError, AttributeError, *QUEUE_ERRORS):
            self.queue_warning = tr('未能保存最新队列，请检查数据目录或其他已打开的窗口。原有记录未被覆盖。')
            self.set_status(self.queue_warning)
            return
        if not self._store.invalid:
            self.queue_warning = ''

    @property
    def queue_open(self):
        return bool(self.paused_jobs) or self.running and self.task_kind == 'download'

    @property
    def can_preview(self):
        return not (self._closing or self.directory_busy() or self.running and self.task_kind != 'download')

    @property
    def can_submit(self):
        return self.can_preview and not (self.running and self.stop.is_set())

    def waiting_keys(self):
        if self._batch:
            return list(self._batch.pending)
        return [key for key, _ in self.paused_jobs]

    def _set_paused(self, keys):
        self.paused_jobs = [(key, dict(self.downloads[key], _retry_settings=self._download_requests[key]))
                            for key in keys]
        self.paused_settings = self._download_requests[keys[0]] if keys else None

    def _drop_queued(self, keys):
        if self._batch is not None:
            batch = self._batch
            removed = set(keys).intersection(batch.pending)
            if removed:
                batch.pending[:] = [key for key in batch.pending if key not in removed]
                batch.counts['cancelled'] += len(removed)
        if self.paused_jobs:
            self._set_paused([key for key in self.waiting_keys() if key not in keys])
            if not self.paused_jobs:
                self.pause.clear()
                self.stop.clear()
                self.progress = {}
                self.set_status(tr('已移除全部暂停任务。'))
        self._save_queue()

    def _reordered(self, keys, move):
        order = self.waiting_keys()
        selected = set(keys).intersection(order)
        if not selected or (self.running and self.stop.is_set()) or self._closing:
            return []
        if move == 'first':
            updated = sorted(order, key=lambda k: k not in selected)
        elif move in ('up', 'down'):
            updated = list(reversed(order)) if move == 'down' else order.copy()
            for i in range(1, len(updated)):
                if updated[i] in selected and updated[i-1] not in selected:
                    updated[i-1], updated[i] = updated[i], updated[i-1]
            if move == 'down':
                updated.reverse()
        else:
            return []
        return updated if updated != order else []

    def move_waiting(self, keys, move):
        order = self._reordered(keys, move)
        if not order:
            return False
        if self._batch:
            self._batch.pending = order
        else:
            self._set_paused(order)
        # Only move the waiting rows. Finished records and the running item
        # never change positions relative to the waiting group.
        pending = set(order)
        iterator = iter(order)
        keys = [next(iterator) if key in pending else key for key in self.downloads]
        self.downloads = {key: self.downloads[key] for key in keys}
        self._save_queue()
        self.changed.emit()
        return True

    def completed_keys(self):
        return [key for key, row in self.downloads.items() if row['state'] in FINISHED]

    def _submit_videos(self, jobs, settings, *, select_output):
        jobs = tuple(jobs)
        appending = self.queue_open
        paused = bool(self.paused_jobs)
        if not appending:
            self.speed_samples.clear()
            self._speed_key = None
            self._begin('download', format_count('已开始处理 {0} 个视频', len(jobs)))
            self._batch_counter += 1
            self._batch = DownloadBatch(self._batch_counter, settings)
        for key, job in jobs:
            request = replace(job.get('_retry_settings', settings), quality=job.get('quality', 'best'))
            row = {'url': job['url'], 'preview': dict(job['preview']), 'quality': request.quality,
                   'target_root': str(request.output)}
            self.downloads.pop(key, None)
            self.downloads[key] = row
            self._download_requests[key] = request
            self.items[key].pop('progress', None)
            self.items[key].pop('download_result', None)
            self.items[key].pop('added_during_download', None)
            if paused:
                self._set_download_status(key, '已暂停', 'paused')
                self._set_row_status(key, '已暂停', 'paused')
                self.paused_jobs.append((key, dict(row, _retry_settings=request)))
            else:
                self._set_batch_status(key, '等待中', 'download_waiting')
                self._batch.append(key, request)
        self.remember_directory(settings.output, select=select_output)
        if appending:
            suffix = tr('，点击“继续下载”后执行。') if paused else tr('，当前下载继续进行。')
            self.set_status(tr('已追加 {0} 项到队尾').format(len(jobs)) + suffix)
            self._update_batch_size()
        self._save_queue()
        if not paused:
            self._dispatch()
        self.changed.emit()

    def _update_batch_size(self):
        if self._batch and (key := self.active_download_key):
            for row in (self.items[key], self.downloads[key]):
                if row.get('progress'):
                    row['progress']['count'] = self._batch.total

    def _dispatch(self):
        batch = self._batch
        if not batch or self._active_download_key is not None:
            return False
        if self.stop.is_set() or not batch.pending:
            self._finish_video_batch()
            return True
        if time.monotonic() < batch.ready_at:
            return False
        key = batch.pending.pop(0)
        self._active_download_key = key
        self.events.put(('row_status', (key, '处理中')))
        self._launch_worker(self._run_video, (batch.number, key, self.downloads[key]['preview']['url'],
                                             self._download_requests[key]))
        return True

    def _run_video(self, batch_id, key, url, request):
        # Never touch the live list from the worker. Late additions are seen
        # by the next dispatch, even if this result is already in the mailbox.
        def progress(event):
            self.events.put(('queue_progress', (batch_id, key, dict(event))))
        try:
            report = self._transfer_video(url, request, pause=self.pause, stop=self.stop,
                                          emit=self.log_event, progress_emit=progress)
            result = report['items'][0]
            if result.get('status') not in STATUSES or result['status'] == 'metadata_saved':
                raise ValueError('没有收到有效的下载结果。')
        except Exception as exc:
            self.log_event(f'{exc}\n{error_hint(str(exc))}')
            result = dict(status='failed', error=redact_sensitive(str(exc)), hint=redact_sensitive(error_hint(str(exc))))
        self.events.put(('queue_result', (batch_id, key, result)))

    def _video_event(self, kind, value):
        batch_id, key, data = value
        batch = self._batch
        if not batch or batch_id != batch.number or key != self._active_download_key:
            return
        if kind == 'queue_progress':
            if data.get('stage') in ('extracting', 'downloading', 'processing', 'encoding', 'verifying'):
                data.update(key=key, index=batch.total - len(batch.pending) - batch.counts['cancelled'],
                            count=batch.total)
                self._handle_progress(data)
            return
        result = self._redact_fields(data)
        status = result['status']
        if status in ('cancelled', 'failed') and self.pause.is_set():
            status = 'paused'
        self._active_download_key = None
        if status == 'paused':
            self.pause.set()
            self.stop.set()
            batch.pending.insert(0, key)
        else:
            batch.counts[status] += 1
            self._set_batch_status(key, '已取消' if status == 'cancelled' else STATUSES[status], status)
            self.progress = dict(result, key=key, stage=status)
            for row in (self.items[key], self.downloads[key]):
                row['download_result'] = result
                row['progress'] = dict(row.get('progress') or {}, stage=status)
                if status == 'downloaded':
                    row['progress'].pop('total', None)
                    row['progress'].pop('downloaded', None)
            batch.ready_at = time.monotonic() + self._download_requests[key].interval
        if batch.pending and not self.stop.is_set():
            self._save_queue(changed={key})

    def _finish_video_batch(self):
        batch, self._batch = self._batch, None
        paused = bool(batch.pending) and self.pause.is_set()
        status = 'paused' if paused else 'cancelled'
        for key in batch.pending:
            self._set_batch_status(key, '已暂停' if paused else '已取消', status)
            for row in (self.items[key], self.downloads[key]):
                row['progress'] = dict(row.get('progress') or {}, stage=status)
            batch.counts[status] += 1
        remaining = [(key, dict(self.downloads[key], _retry_settings=self._download_requests[key]))
                     for key in batch.pending] if paused else []
        outputs = tuple(batch.outputs)
        self._save_queue()
        self._handle_batch_finished(dict(batch_id=batch.number, counts=dict(batch.counts), total=batch.total,
                                         output=outputs[0] if len(outputs) == 1 else str(batch.settings.output),
                                         outputs=outputs, stopped=self.stop.is_set() and not paused,
                                         mode='video', paused=paused, remaining=remaining, settings=batch.settings))
