"""Behavior of the controller used by the Qt entry point."""

import threading
import time
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from cover_cache import CoverCache, video_identity
from qt_workflow import Workflow
from site_config import default_config


YOUTUBE = 'https://www.youtube.com/watch?v=BaW_jenozKc'
ALIAS = 'https://youtu.be/BaW_jenozKc'
OTHER = 'https://www.bilibili.com/video/BV1nx411u79K'


def preview(url):
    return {'id': 'BaW_jenozKc', 'title': 'Video title', 'uploader': 'Author',
            'platform': 'youtube', 'duration': 40, 'url': url, 'thumbnail': 'https://example.com/cover',
            'description': '', 'qualities': [{'height': 1080, 'label': '1080p'}]}


class QtWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        config = default_config()
        config['output_directory'] = str(directory / 'download')
        self.cache = CoverCache(directory / 'cover-cache')
        self.workflow = Workflow(config, cover_cache=self.cache)
        self.addCleanup(self.finish)

    def finish(self):
        self.workflow.close()
        self.wait_for(lambda: self.workflow.can_close)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.workflow.poll()
            if predicate():
                return
            time.sleep(0.01)
        self.fail(f'Timed out waiting for controller: {self.workflow.status}')

    def load_download_rows(self):
        for key, url in (('active', YOUTUBE), ('waiting', OTHER)):
            self.workflow.items[key] = {'url': url, 'preview': preview(url), 'quality': '1080'}

    def test_minimum_quality_promotes_auto_but_respects_explicit_cap(self):
        flow = self.workflow
        self.load_download_rows()
        for item in flow.items.values():
            item['preview']['qualities'].append({'width': 2160, 'height': 3840, 'label': '2160 × 3840'})
        flow.set_quality(['waiting'], '1080')
        flow.config['minimum_quality'] = 2160
        flow.refresh_plan()
        self.assertEqual(flow.items['active']['quality'], 'best')
        self.assertEqual(flow.items['waiting']['quality'], '1080')
        flow.config['minimum_quality'] = 0
        flow.refresh_plan()
        self.assertEqual(flow.items['active']['quality'], '1080')

    def test_confirm_only_selected_items_uses_original_settings(self):
        flow = self.workflow
        flow.config.update(minimum_quality=1080, quality_policy='ask', filename_template='{author} {title}')
        self.load_download_rows()
        original = flow.settings()
        result = {'counts': {'quality_pending': 1}, 'items': [{'status': 'quality_pending'}]}
        with patch('qt_workflow.run_download', return_value=result):
            self.assertTrue(flow.start_download(list(flow.items)))
            self.wait_for(lambda: not flow.running)
        self.assertEqual(flow.pending_quality(), ['active', 'waiting'])
        flow.output = str(Path(flow.output) / 'changed')
        flow.config['filename_template'] = '{title}'
        completed = {'counts': {'downloaded': 1}, 'items': [{'status': 'downloaded'}]}
        with patch('qt_workflow.run_download', return_value=completed) as download:
            self.assertTrue(flow.resolve_quality(['active'], True))
            self.wait_for(lambda: not flow.running)
        self.assertEqual(download.call_count, 1)
        actual = download.call_args.args[1]
        self.assertEqual(actual, replace(original, quality_policy='best', quality='1080'))
        self.assertEqual(flow.pending_quality(), ['waiting'])
        self.assertEqual(flow.settings().quality_policy, 'ask')

    def test_preview_and_cover_are_background_tasks_and_local_cache_keeps_original(self):
        controller_thread = threading.get_ident()
        invoked_threads = []
        original = BytesIO()
        Image.new('RGB', (1200, 800)).save(original, 'PNG')

        def extract(*args, **kwargs):
            invoked_threads.append(threading.get_ident())
            return preview(YOUTUBE)

        def cover(*args, **kwargs):
            invoked_threads.append(threading.get_ident())
            return original.getvalue()

        with patch('qt_workflow.preview_video', side_effect=extract), patch('qt_workflow.thumbnail_bytes', side_effect=cover):
            key, = self.workflow.start_preview(YOUTUBE + '\n' + ALIAS)
            self.wait_for(lambda: not self.workflow.preview_busy)
        self.assertEqual(len(invoked_threads), 2)
        self.assertNotIn(controller_thread, invoked_threads)
        self.assertEqual(self.workflow.items[key]['quality'], '1080')
        with Image.open(BytesIO(self.workflow.items[key]['cover'])) as thumbnail:
            self.assertEqual(thumbnail.size, (759, 506))
        self.assertEqual(self.cache.load(video_identity(preview(YOUTUBE))), original.getvalue())
        self.assertEqual(self.workflow.start_preview(ALIAS), [])

    def test_cancel_removal_and_pending_snapshot_keep_active_worker_safe(self):
        self.load_download_rows()
        applied = []
        delivered = []
        active = threading.Event()
        self.workflow.batch_finished.connect(delivered.append)

        def transfer(source, settings, *, pause, stop, emit, progress_emit):
            applied.append(source)
            progress_emit({'stage': 'downloading', 'downloaded': 15, 'total': 50, 'speed': 12})
            active.set()
            self.assertTrue(stop.wait(3))
            self.assertTrue(pause.is_set())
            return {'counts': {'paused': 1}, 'items': [{'status': 'paused'}]}

        with patch('qt_workflow.run_download', side_effect=transfer):
            self.assertTrue(self.workflow.start_download(['active', 'waiting']))
            self.assertTrue(active.wait(3))
            self.workflow.poll()
            self.assertEqual(self.workflow.items['waiting']['status'], '等待中')
            self.assertEqual(self.workflow.items['active']['progress']['downloaded'], 15)
            self.assertEqual(self.workflow.remove(['active', 'waiting']), ['waiting'])
            self.assertTrue(self.workflow.request_pause())
            self.wait_for(lambda: not self.workflow.running)
        self.assertEqual(applied, [YOUTUBE])
        self.assertEqual(delivered[0]['counts'], {'paused': 1, 'cancelled': 1})
        self.assertEqual([key for key, _ in self.workflow.paused_jobs], ['active'])
        self.assertTrue(self.workflow.request_stop())
        self.assertEqual(self.workflow.items['active']['state'], 'cancelled')

    def test_download_list_excludes_metadata_and_retry_reuses_original_request(self):
        self.load_download_rows()
        submitted = []
        metadata_result = {'counts': {'metadata_saved': 1}, 'items': [{'status': 'metadata_saved'}]}
        failure = {'counts': {'failed': 1}, 'items': [{'status': 'failed', 'error': 'transfer stopped'}]}
        success = {'counts': {'downloaded': 1}, 'items': [{'status': 'downloaded'}]}

        def run(url, settings, **_kwargs):
            submitted.append(settings)
            return failure if len(submitted) == 1 else success

        with patch('qt_workflow.collect', return_value=metadata_result), patch('qt_workflow.run_download', side_effect=run):
            self.workflow.download_mode = False
            self.assertTrue(self.workflow.start_download(['active']))
            self.wait_for(lambda: not self.workflow.running)
            self.assertEqual(self.workflow.downloads, {})

            self.assertTrue(self.workflow.start_download(['active'], force=True))
            self.assertEqual(self.workflow.download_counts()['waiting'], 1)
            self.assertEqual(self.workflow.current_download['state'], 'download_waiting')
            self.wait_for(lambda: not self.workflow.running)
            self.assertEqual(self.workflow.download_counts()['failed'], 1)
            expected = dict(self.workflow.downloads['active'])
            self.assertTrue(self.workflow.start_download(['active']))
            self.wait_for(lambda: not self.workflow.running)
            self.assertEqual(self.workflow.downloads['active'], expected)

            self.workflow.output = Path(self.workflow.output) / 'new-default'
            self.workflow.set_quality(['active'], '720')
            self.assertTrue(self.workflow.retry_download('active'))
            self.wait_for(lambda: not self.workflow.running)
            self.assertEqual(self.workflow.download_counts()['completed'], 1)
        self.assertEqual(submitted[0].force_download_id, submitted[1].force_download_id)
        self.assertEqual(submitted[0].output, submitted[1].output)
        self.assertEqual(submitted[0].quality, submitted[1].quality)
        self.assertEqual(self.workflow.remove_downloads(['active']), ['active'])
        self.assertIn('active', self.workflow.items)

    def test_retry_all_preserves_requests_through_pause_and_reports_one_batch(self):
        workflow = self.workflow
        self.load_download_rows()
        base = workflow.settings()
        base.interval = 0
        original = replace(base, output=base.output / 'old', force_download=True, force_download_id='v1',
                           output_profile='original', data_directory=base.output / 'old-data')
        other = replace(base, output=base.output / 'other', hardware_encoding='cpu', save_metadata=False)
        workflow.items['waiting']['quality'] = '720'
        failed = {'counts': {'failed': 1}, 'items': [{'status': 'failed'}]}
        with patch('qt_workflow.run_download', return_value=failed):
            for key, request in (('active', original), ('waiting', other)):
                workflow._start_download_jobs([(key, dict(workflow.items[key]))], request, select_output=False)
                self.wait_for(lambda: not workflow.running)
        for state in ('cancelled', 'downloaded', 'missing_file', 'skipped_archive'):
            workflow.downloads[state] = dict(workflow.downloads['active'], state=state)
            workflow._download_requests[state] = base
        self.assertEqual(workflow.failed_downloads(), ['active', 'waiting'])
        self.assertEqual(workflow.download_counts()['failed'], 2)
        self.assertEqual(workflow.download_counts()['missing'], 1)
        before = workflow.output
        workflow.download_mode = False
        workflow.set_quality(['waiting'], '360')
        delivered = []
        workflow.batch_finished.connect(delivered.append)
        started = threading.Event()
        received = []

        def transfer(url, settings, *, pause, stop, **_):
            received.append((url, settings))
            if len(received) == 1:
                started.set()
                if not stop.wait(3) or not pause.is_set():
                    return failed
                return {'counts': {'paused': 1}, 'items': [{'status': 'paused'}]}
            return {'counts': {'downloaded': 1}, 'items': [{'status': 'downloaded'}]}

        with patch('qt_workflow.run_download', side_effect=transfer):
            self.assertTrue(workflow.retry_all_failed())
            self.assertTrue(started.wait(3))
            self.assertFalse(workflow.retry_all_failed())
            self.assertTrue(workflow.request_pause())
            self.wait_for(lambda: not workflow.running)
            self.assertEqual(len(workflow.paused_jobs), 2)
            self.assertFalse(workflow.retry_all_failed())
            self.assertTrue(workflow.request_pause())
            self.wait_for(lambda: not workflow.running)
        self.assertEqual(received, [(YOUTUBE, replace(original, quality='1080'))] * 2
                         + [(OTHER, replace(other, quality='720'))])
        self.assertEqual([batch['counts'] for batch in delivered], [{'paused': 2}, {'downloaded': 2}])
        self.assertEqual(delivered[-1]['outputs'], (str(original.output), str(other.output)))
        self.assertEqual(workflow.output, before)
        self.assertFalse(workflow.download_mode)
        self.assertFalse(workflow.retry_all_failed())
        self.assertEqual(workflow.downloads['cancelled']['state'], 'cancelled')

    def test_speed_samples_are_measured_bounded_and_reset_for_next_task(self):
        self.load_download_rows()
        w = self.workflow
        w.task_kind = 'download'
        for n, speed in enumerate((None, -1, float('nan'), float('inf'), 0, 1024, 2048)):
            with patch('qt_workflow.time.monotonic', return_value=n):
                w._handle_progress({'key': 'active', 'stage': 'downloading', 'speed': speed})
        self.assertEqual(list(w.speed_samples), [(4, 0), (5, 1024), (6, 2048)])
        with patch('qt_workflow.time.monotonic', return_value=65.01):
            w._handle_progress({'key': 'active', 'stage': 'downloading', 'speed': 555})
        self.assertEqual(list(w.speed_samples), [(6, 2048), (65.01, 555)])
        w._handle_progress({'key': 'waiting', 'stage': 'extracting'})
        self.assertFalse(w.speed_samples)

    def test_close_waits_for_cover_worker_and_discards_late_result(self):
        started = threading.Event()
        cancelled = threading.Event()
        released = threading.Event()
        self.addCleanup(released.set)

        def cover(url, proxy, *, cancel):
            started.set()
            if cancel.wait(3):
                cancelled.set()
            released.wait(3)
            return b''

        with patch('qt_workflow.preview_video', return_value=preview(YOUTUBE)), \
                patch('qt_workflow.thumbnail_bytes', side_effect=cover):
            key, = self.workflow.start_preview(YOUTUBE)
            self.wait_for(started.is_set)
            self.workflow.close()
            self.assertTrue(cancelled.wait(3))
            self.assertFalse(self.workflow.can_close)
            released.set()
            self.wait_for(lambda: self.workflow.can_close)
        self.assertNotIn('cover', self.workflow.items[key])
        self.assertNotIn('cover_error', self.workflow.items[key])
