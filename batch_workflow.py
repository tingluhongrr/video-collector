"""Queue dispatch shared by both desktop frontends."""

from dataclasses import replace

from collector import error_hint
from security_logging import redact_sensitive
from localization import tr

STATUSES = {'downloaded': '已下载', 'metadata_saved': '信息已保存', 'failed': '失败',
            'skipped_archive': '已下载 · 跳过', 'missing_file': '原文件未找到',
            'quality_pending': '待确认画质', 'quality_skipped': '画质已跳过',
            'duplicate': '重复链接', 'cancelled': '未执行', 'paused': '已暂停'}


class BatchWorkflow:
    @staticmethod
    def batch_summary(counts):
        success = counts.get('downloaded', 0) + counts.get('metadata_saved', 0)
        skipped = counts.get('skipped_archive', 0) + counts.get('duplicate', 0)
        message = tr('成功 {0} 个 · 失败 {1} 个 · 跳过 {2} 个').format(success, counts.get('failed', 0), skipped)
        if counts.get('cancelled', 0):
            message += tr(' · 未执行 {0} 个').format(counts['cancelled'])
        if counts.get('paused', 0):
            message += tr(' · 已暂停 {0} 个').format(counts['paused'])
        if counts.get('missing_file', 0):
            message += tr(' · 原文件未找到 {0} 个').format(counts['missing_file'])
        if counts.get('quality_skipped'):
            message += tr(' · 画质不足跳过 {0} 个').format(counts['quality_skipped'])
        if counts.get('quality_pending'):
            message += tr(' · 待确认画质 {0} 个').format(counts['quality_pending'])
        return message

    def download_worker(self, jobs, settings, batch_id=None, *, download, collect_info):
        if batch_id is None:
            self._batch_counter += 1
            batch_id = self._batch_counter
        counts = {}
        remaining = []
        # A single retry batch may span several previous destinations and formats.
        outputs = tuple(dict.fromkeys(str(job.get('_retry_settings', settings).output) for _, job in jobs))
        for index, (key, item) in enumerate(jobs):
            with self._queue_lock:
                if key in self._removed_download_keys:
                    counts['cancelled'] = counts.get('cancelled', 0) + 1
                    continue
                self._active_download_key = key
            if self.stop.is_set():
                status = 'paused' if self.pause.is_set() else 'cancelled'
                pending_jobs = self.remaining_download_jobs(jobs[index:])
                counts[status] = counts.get(status, 0) + len(pending_jobs)
                removed_count = len(jobs) - index - len(pending_jobs)
                if removed_count:
                    counts['cancelled'] = counts.get('cancelled', 0) + removed_count
                if self.pause.is_set():
                    remaining = pending_jobs
                for pending, _ in pending_jobs:
                    self.events.put(('row_status', (pending, '等待继续' if self.pause.is_set() else '未执行')))
                break
            self.events.put(('row_status', (key, '处理中')))

            def progress(event):
                event.update(index=index + 1, count=len(jobs), key=key)
                self.events.put(('progress', event))

            original = item.get('_retry_settings', settings)
            try:
                request_settings = replace(original, quality=item.get('quality', 'best'))
                if request_settings.download:
                    result = download(item['preview']['url'], request_settings, pause=self.pause, stop=self.stop,
                                          emit=self.log_event, progress_emit=progress)
                else:
                    result = collect_info(item['preview']['url'], request_settings, emit=self.log_event,
                                     stop=self.stop, progress_emit=progress)
                for name, count in result['counts'].items():
                    counts[name] = counts.get(name, 0) + count
                for row in result['items']:
                    self.events.put(('download_result', (key, row)))
                    self.events.put(('row_status', (key, STATUSES.get(row['status'], row['status']))))
                if result['counts'].get('paused'):
                    remaining = self.remaining_download_jobs(jobs[index:])
                    counts['paused'] += len(remaining) - 1
                    removed_count = len(jobs) - index - len(remaining)
                    if removed_count:
                        counts['cancelled'] = counts.get('cancelled', 0) + removed_count
                    for pending, _ in remaining[1:]:
                        self.events.put(('row_status', (pending, '等待继续')))
                    break
            except Exception as exc:
                self.log_event(f'{exc}\n{error_hint(str(exc))}')
                counts['failed'] = counts.get('failed', 0) + 1
                self.events.put(('download_result', (key, {'status': 'failed', 'error': redact_sensitive(str(exc)),
                                                         'hint': redact_sensitive(error_hint(str(exc)))})))
                self.events.put(('row_status', (key, '失败')))
            if index + 1 < len(jobs):
                self.stop.wait(original.interval)
        with self._queue_lock:
            self._active_download_key = None
        self.events.put(('batch_done', {'batch_id': batch_id, 'counts': counts, 'total': len(jobs),
                                       'output': outputs[0] if len(outputs) == 1 else str(settings.output),
                                       'outputs': outputs, 'stopped': self.stop.is_set(),
                                       'mode': 'video' if settings.download else 'metadata',
                                       'paused': self.pause.is_set(), 'remaining': remaining, 'settings': settings}))

    def remaining_download_jobs(self, jobs):
        with self._queue_lock:
            return [(key, item) for key, item in jobs if key not in self._removed_download_keys]
