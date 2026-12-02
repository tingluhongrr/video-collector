"""Bounded, cancellable information and cover work without touching Tk.

The two task kinds own separate worker queues.  A slow cover therefore cannot
consume an information worker.  Fetch callbacks receive a cancellation Event
and should check it before/after operations that cannot be interrupted safely.
``emit(kind, payload)`` must be thread-safe and non-blocking, such as Queue.put.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field

from security_logging import redact_sensitive


@dataclass(eq=False)
class _Job:
    item_id: object
    generation: object
    source: str
    kind: str
    arguments: tuple
    cancel: threading.Event = field(default_factory=threading.Event)
    state: str = 'queued'


class _Pool:
    def __init__(self, owner, kind, fetch, workers):
        self.owner, self.kind, self.fetch = owner, kind, fetch
        self.limit = workers
        self.queue = queue.Queue()
        self.jobs, self.latest = {}, {}
        self.threads = []
        self.closed = False

    def submit(self, item_id, generation, source, arguments):
        with self.owner._condition:
            if self.closed:
                return False
            identity = (item_id, generation)
            if identity in self.jobs:
                return False
            previous = self.latest.get(item_id)
            if previous is not None:
                self.cancel_job(previous)
            job = _Job(item_id, generation, source, self.kind, arguments)
            self.jobs[identity] = self.latest[item_id] = job
            self.owner._notify(job, 'queued')
            self.queue.put(job)
            # No threads are created by an unused App or by individual jobs.
            if not self.threads:
                for index in range(self.limit):
                    thread = threading.Thread(
                        target=self.work, name=f'VideoCollector-{self.kind}-{id(self):x}-{index + 1}',
                        daemon=True)
                    self.threads.append(thread)
                    thread.start()
            self.owner._condition.notify_all()
            return True

    def cancel_job(self, job):
        if job.cancel.is_set():
            return False
        job.cancel.set()
        job.state = 'cancelled'
        self.owner._notify(job, 'cancelled')
        return True

    def cancel(self, item_id=None):
        with self.owner._condition:
            cancelled = sum(self.cancel_job(job) for job in tuple(self.jobs.values())
                            if item_id is None or job.item_id == item_id)
            self.owner._condition.notify_all()
            return cancelled

    def discard(self, job):
        self.jobs.pop((job.item_id, job.generation), None)
        if self.latest.get(job.item_id) is job:
            self.latest.pop(job.item_id, None)
        self.owner._condition.notify_all()

    def work(self):
        while True:
            job = self.queue.get()
            try:
                if job is None:
                    return
                with self.owner._condition:
                    if job.cancel.is_set() or self.closed or self.latest.get(job.item_id) is not job:
                        self.discard(job)
                        continue
                    job.state = 'running'
                    self.owner._notify(job, 'running')
                try:
                    # Cancellation after the running event is cooperative; a
                    # callback must not start a new request with this flag set.
                    if job.cancel.is_set():
                        continue
                    value = self.fetch(*job.arguments, job.cancel)
                except Exception as exc:
                    with self.owner._condition:
                        if not job.cancel.is_set() and not self.closed:
                            job.state = 'failed'
                            self.owner._notify(job, 'failed', error=redact_sensitive(str(exc)))
                else:
                    with self.owner._condition:
                        if not job.cancel.is_set() and not self.closed:
                            job.state = 'succeeded'
                            self.owner._notify(job, 'succeeded', value=value)
                finally:
                    with self.owner._condition:
                        self.discard(job)
            finally:
                self.queue.task_done()

    def shutdown(self):
        with self.owner._condition:
            if self.closed:
                return
            self.closed = True
            self.cancel()
            for _ in self.threads:
                self.queue.put(None)
            self.owner._condition.notify_all()


class PreviewScheduler:
    """Keep per-item generations isolated across two bounded lazy worker pools.

    ``fetch_info(source, settings, cancel_event)`` returns the preview mapping.
    ``fetch_cover(info, settings, cancel_event)`` returns cover bytes.  No cover
    is automatically scheduled: the GUI can accept information immediately and
    independently decide whether a cached cover or a network request is needed.
    """

    def __init__(self, fetch_info, fetch_cover, emit, *, max_info_workers=2, max_cover_workers=2):
        for value in (max_info_workers, max_cover_workers):
            if type(value) is not int or not 1 <= value <= 4:
                raise ValueError('Preview worker count must be an integer from 1 to 4.')
        self._condition = threading.Condition(threading.RLock())
        self._emit = emit
        self._notification_failures = 0
        self._last_notification_error = ''
        self._pools = {
            'info': _Pool(self, 'info', fetch_info, max_info_workers),
            'cover': _Pool(self, 'cover', fetch_cover, max_cover_workers),
        }

    def _notify(self, job, state, *, value=None, error=''):
        payload = {'item_id': job.item_id, 'generation': job.generation, 'source': job.source,
                   'kind': job.kind, 'state': state, 'value': value, 'error': error}
        try:
            self._emit('preview_task', payload)
        except Exception as exc:
            # A faulty consumer must not kill a worker or leave its task active.
            self._notification_failures += 1
            self._last_notification_error = redact_sensitive(str(exc))

    def _selected_pools(self, kind):
        if kind is None:
            return tuple(self._pools.values())
        if kind not in self._pools:
            raise ValueError('Preview task kind must be info or cover.')
        return (self._pools[kind],)

    def submit_info(self, item_id, generation, source, settings):
        return self._pools['info'].submit(item_id, generation, source, (source, settings))

    def submit_cover(self, item_id, generation, info, settings):
        snapshot = dict(info)
        return self._pools['cover'].submit(item_id, generation, snapshot.get('url', ''), (snapshot, settings))

    def cancel(self, item_id, kind=None):
        with self._condition:
            return sum(pool.cancel(item_id) for pool in self._selected_pools(kind))

    def cancel_all(self, kind=None):
        with self._condition:
            return sum(pool.cancel() for pool in self._selected_pools(kind))

    def idle(self, kind=None):
        with self._condition:
            return all(not pool.jobs for pool in self._selected_pools(kind))

    def wait_idle(self, timeout=None, kind=None):
        if timeout is not None and timeout < 0:
            raise ValueError('Timeout must not be negative.')
        selected = self._selected_pools(kind)
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while any(pool.jobs for pool in selected):
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    @property
    def threads(self):
        with self._condition:
            return tuple(thread for pool in self._pools.values() for thread in pool.threads)

    def workers_alive(self):
        return any(thread.is_alive() for thread in self.threads)

    @property
    def notification_failures(self):
        with self._condition:
            return self._notification_failures

    @property
    def last_notification_error(self):
        with self._condition:
            return self._last_notification_error

    def shutdown(self, wait=False, timeout=None):
        """Cancel work and wake all idle workers; default never blocks the GUI."""
        with self._condition:
            for pool in self._pools.values():
                pool.shutdown()
        if wait:
            return self.join(timeout)
        return None

    def join(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in self.threads:
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            thread.join(remaining)
        return not self.workers_alive()
