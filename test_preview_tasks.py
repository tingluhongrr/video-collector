"""Deterministic worker lifecycle checks; no GUI, network or user data."""
import queue
import threading
import unittest

from preview_tasks import PreviewScheduler


class PreviewTaskTests(unittest.TestCase):
    def setUp(self):
        self.events = queue.Queue()

    def scheduler(self, fetch_info=None, fetch_cover=None, **options):
        scheduler = PreviewScheduler(
            fetch_info or (lambda source, settings, cancel: {'url': source}),
            fetch_cover or (lambda info, settings, cancel: b'cover'),
            lambda kind, value: self.events.put((kind, value)), **options)
        self.addCleanup(lambda: self.assertTrue(scheduler.shutdown(wait=True, timeout=5)))
        return scheduler

    def collected(self):
        values = []
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                return values
            self.assertEqual(kind, 'preview_task')
            values.append(payload)

    def test_unused_scheduler_creates_no_threads_and_shutdown_rejects_new_work(self):
        scheduler = self.scheduler()
        self.assertEqual(scheduler.threads, ())
        self.assertTrue(scheduler.idle())
        self.assertFalse(scheduler.workers_alive())
        scheduler.shutdown()
        self.assertFalse(scheduler.submit_info('item', 1, 'https://example.test/a', {}))
        self.assertFalse(scheduler.submit_cover('item', 1, {'url': 'https://example.test/a'}, {}))
        self.assertTrue(scheduler.join(1))

    def test_default_information_pool_is_bounded_and_workers_are_reused(self):
        release, two_started = threading.Event(), threading.Event()
        lock = threading.Lock()
        active, highest = 0, 0

        def fetch(source, settings, cancel):
            nonlocal active, highest
            with lock:
                active += 1
                highest = max(highest, active)
                if active == 2:
                    two_started.set()
            try:
                if not release.wait(3):
                    raise RuntimeError('test release was not signalled')
                return {'url': source}
            finally:
                with lock:
                    active -= 1

        scheduler = self.scheduler(fetch_info=fetch)
        try:
            for index in range(12):
                self.assertTrue(scheduler.submit_info(str(index), 1, f'url-{index}', {}))
            self.assertTrue(two_started.wait(2))
            self.assertEqual(highest, 2)
            self.assertEqual(len(scheduler.threads), 2)
            self.assertFalse(scheduler.wait_idle(0))
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        completed = [value for value in self.collected() if value['state'] == 'succeeded']
        self.assertEqual({value['item_id'] for value in completed}, {str(index) for index in range(12)})
        self.assertTrue(all(value['value']['url'] == value['source'] for value in completed))
        self.assertEqual(highest, 2)
        self.assertEqual(len(scheduler.threads), 2)

    def test_slow_cover_does_not_delay_information_result(self):
        started, release = threading.Event(), threading.Event()

        def cover(info, settings, cancel):
            started.set()
            release.wait(3)
            return b'cover'

        scheduler = self.scheduler(fetch_cover=cover)
        try:
            scheduler.submit_cover('slow-cover', 1, {'url': 'cover-source'}, {})
            self.assertTrue(started.wait(2))
            scheduler.submit_info('ready-info', 1, 'info-source', {})
            self.assertTrue(scheduler.wait_idle(2, kind='info'))
            self.assertFalse(scheduler.idle('cover'))
            events = self.collected()
            self.assertTrue(any(value['kind'] == 'info' and value['state'] == 'succeeded' for value in events))
            self.assertFalse(any(value['kind'] == 'cover' and value['state'] == 'succeeded' for value in events))
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(2))

    def test_cover_pool_is_separately_bounded(self):
        release, two_started = threading.Event(), threading.Event()
        lock = threading.Lock()
        active, highest = 0, 0

        def cover(info, settings, cancel):
            nonlocal active, highest
            with lock:
                active += 1
                highest = max(highest, active)
                if active == 2:
                    two_started.set()
            try:
                release.wait(3)
                return info['url'].encode()
            finally:
                with lock:
                    active -= 1

        scheduler = self.scheduler(fetch_cover=cover)
        try:
            for index in range(8):
                scheduler.submit_cover(str(index), 3, {'url': f'url-{index}'}, {})
            self.assertTrue(two_started.wait(2))
            self.assertEqual(highest, 2)
            self.assertEqual(len(scheduler.threads), 2)
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        completed = [value for value in self.collected() if value['state'] == 'succeeded']
        self.assertEqual(len(completed), 8)
        self.assertTrue(all(value['value'] == value['source'].encode() for value in completed))
        self.assertEqual(highest, 2)

    def test_queued_cancelled_task_never_calls_fetch(self):
        started, release = threading.Event(), threading.Event()
        calls = []

        def fetch(source, settings, cancel):
            calls.append(source)
            started.set()
            release.wait(3)
            return {'url': source}

        scheduler = self.scheduler(fetch_info=fetch, max_info_workers=1)
        try:
            scheduler.submit_info('active', 1, 'active-source', {})
            self.assertTrue(started.wait(2))
            scheduler.submit_info('deleted', 1, 'deleted-source', {})
            self.assertEqual(scheduler.cancel('deleted', kind='info'), 1)
            self.assertEqual(scheduler.cancel('deleted', kind='info'), 0)
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        self.assertEqual(calls, ['active-source'])
        states = [value['state'] for value in self.collected() if value['item_id'] == 'deleted']
        self.assertEqual(states, ['queued', 'cancelled'])

    def test_running_cancel_suppresses_late_result_and_still_tracks_real_work(self):
        started, release = threading.Event(), threading.Event()

        def fetch(source, settings, cancel):
            started.set()
            release.wait(3)  # Represents a request that cannot be interrupted yet.
            return {'url': source, 'title': 'late result'}

        scheduler = self.scheduler(fetch_info=fetch, max_info_workers=1)
        try:
            scheduler.submit_info('item', 5, 'original', {})
            self.assertTrue(started.wait(2))
            self.assertEqual(scheduler.cancel('item', kind='info'), 1)
            self.assertFalse(scheduler.idle('info'))
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(2))
        states = [value['state'] for value in self.collected()]
        self.assertEqual(states, ['queued', 'running', 'cancelled'])

    def test_duplicate_active_submission_is_ignored_and_new_generation_replaces_old(self):
        started, release = threading.Event(), threading.Event()

        def fetch(source, settings, cancel):
            if source == 'old-source':
                started.set()
                release.wait(3)
            return {'url': source}

        scheduler = self.scheduler(fetch_info=fetch, max_info_workers=1)
        try:
            self.assertTrue(scheduler.submit_info('same-item', 1, 'old-source', {}))
            self.assertTrue(started.wait(2))
            self.assertFalse(scheduler.submit_info('same-item', 1, 'old-source', {}))
            self.assertTrue(scheduler.submit_info('same-item', 2, 'new-source', {}))
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        events = self.collected()
        success = [value for value in events if value['state'] == 'succeeded']
        self.assertEqual([(value['item_id'], value['generation'], value['source']) for value in success],
                         [('same-item', 2, 'new-source')])
        self.assertTrue(any(value['generation'] == 1 and value['state'] == 'cancelled' for value in events))

    def test_out_of_order_results_retain_item_generation_and_original_source(self):
        old_started, release_old, new_done = threading.Event(), threading.Event(), threading.Event()

        def fetch(source, settings, cancel):
            if source == 'first-source':
                old_started.set()
                release_old.wait(3)
            else:
                new_done.set()
            return {'title': source, 'url': source}

        scheduler = self.scheduler(fetch_info=fetch)
        try:
            scheduler.submit_info('first-item', 7, 'first-source', {})
            self.assertTrue(old_started.wait(2))
            scheduler.submit_info('second-item', 11, 'second-source', {})
            self.assertTrue(new_done.wait(2))
            self.assertFalse(scheduler.idle())
        finally:
            release_old.set()
        self.assertTrue(scheduler.wait_idle(3))
        success = [value for value in self.collected() if value['state'] == 'succeeded']
        by_id = {value['item_id']: value for value in success}
        self.assertEqual(by_id['first-item']['generation'], 7)
        self.assertEqual(by_id['first-item']['value']['title'], 'first-source')
        self.assertEqual(by_id['second-item']['generation'], 11)
        self.assertEqual(by_id['second-item']['source'], 'second-source')

    def test_cover_failure_does_not_change_information_success(self):
        def failed_cover(info, settings, cancel):
            raise OSError('cover request failed')

        scheduler = self.scheduler(fetch_cover=failed_cover)
        scheduler.submit_info('same-item', 1, 'video-source', {})
        scheduler.submit_cover('same-item', 1, {'url': 'video-source'}, {})
        self.assertTrue(scheduler.wait_idle(3))
        events = self.collected()
        self.assertTrue(any(value['kind'] == 'info' and value['state'] == 'succeeded' for value in events))
        self.assertTrue(any(value['kind'] == 'cover' and value['state'] == 'failed' for value in events))

    def test_one_failed_job_is_redacted_and_other_jobs_continue(self):
        def fetch(source, settings, cancel):
            if source == 'bad':
                raise RuntimeError('http://user:PROXY_SECRET@localhost Cookie: COOKIE_SECRET')
            return {'url': source}

        scheduler = self.scheduler(fetch_info=fetch, max_info_workers=1)
        scheduler.submit_info('bad-item', 1, 'bad', {})
        scheduler.submit_info('good-item', 1, 'good', {})
        self.assertTrue(scheduler.wait_idle(3))
        events = self.collected()
        failed = next(value for value in events if value['state'] == 'failed')
        self.assertNotIn('PROXY_SECRET', failed['error'])
        self.assertNotIn('COOKIE_SECRET', failed['error'])
        self.assertTrue(any(value['item_id'] == 'good-item' and value['state'] == 'succeeded' for value in events))

    def test_cover_refresh_does_not_cancel_information_for_same_item(self):
        info_started, cover_started, release = threading.Event(), threading.Event(), threading.Event()

        def fetch(source, settings, cancel):
            info_started.set()
            release.wait(3)
            return {'url': source}

        def cover(info, settings, cancel):
            if info['url'] == 'old-cover':
                cover_started.set()
                release.wait(3)
            return info['url'].encode()

        scheduler = self.scheduler(fetch_info=fetch, fetch_cover=cover, max_cover_workers=1)
        try:
            scheduler.submit_info('item', 1, 'information', {})
            scheduler.submit_cover('item', 1, {'url': 'old-cover'}, {})
            self.assertTrue(info_started.wait(2))
            self.assertTrue(cover_started.wait(2))
            scheduler.submit_cover('item', 2, {'url': 'new-cover'}, {})
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        events = self.collected()
        self.assertTrue(any(value['kind'] == 'info' and value['state'] == 'succeeded' for value in events))
        self.assertFalse(any(value['kind'] == 'info' and value['state'] == 'cancelled' for value in events))
        self.assertEqual([value['value'] for value in events if value['kind'] == 'cover' and value['state'] == 'succeeded'],
                         [b'new-cover'])

    def test_shutdown_cancels_pending_work_and_joins_cooperative_workers(self):
        started = threading.Event()
        calls = []

        def fetch(source, settings, cancel):
            calls.append(source)
            started.set()
            cancel.wait(3)
            return {'url': source}

        scheduler = self.scheduler(fetch_info=fetch, max_info_workers=1)
        scheduler.submit_info('active', 1, 'active', {})
        self.assertTrue(started.wait(2))
        scheduler.submit_info('pending', 1, 'pending', {})
        scheduler.shutdown()
        self.assertTrue(scheduler.join(3))
        self.assertTrue(scheduler.wait_idle(0))
        self.assertFalse(scheduler.workers_alive())
        self.assertEqual(calls, ['active'])
        self.assertFalse(any(value['state'] == 'succeeded' for value in self.collected()))

    def test_notification_failure_cannot_kill_worker_or_leave_active_task(self):
        calls = []

        def emit(kind, payload):
            calls.append(payload['state'])
            raise RuntimeError('Cookie: EMIT_SECRET')

        scheduler = PreviewScheduler(lambda source, settings, cancel: {'url': source},
                                     lambda info, settings, cancel: b'cover', emit, max_info_workers=1)
        self.addCleanup(lambda: self.assertTrue(scheduler.shutdown(wait=True, timeout=5)))
        scheduler.submit_info('one', 1, 'one', {})
        scheduler.submit_info('two', 1, 'two', {})
        self.assertTrue(scheduler.wait_idle(3))
        self.assertEqual(calls.count('succeeded'), 2)
        self.assertEqual(scheduler.notification_failures, 6)
        self.assertNotIn('EMIT_SECRET', scheduler.last_notification_error)

    def test_cover_submission_snapshots_its_source_and_top_level_fields(self):
        release, started = threading.Event(), threading.Event()

        def cover(info, settings, cancel):
            started.set()
            release.wait(3)
            return (info['url'] + ':' + info['thumbnail']).encode()

        scheduler = self.scheduler(fetch_cover=cover)
        info = {'url': 'original-source', 'thumbnail': 'original-cover'}
        try:
            scheduler.submit_cover('item', 2, info, {})
            self.assertTrue(started.wait(2))
            info.update(url='changed-source', thumbnail='changed-cover')
        finally:
            release.set()
        self.assertTrue(scheduler.wait_idle(3))
        success = next(value for value in self.collected() if value['state'] == 'succeeded')
        self.assertEqual(success['source'], 'original-source')
        self.assertEqual(success['value'], b'original-source:original-cover')


if __name__ == '__main__':
    unittest.main()
