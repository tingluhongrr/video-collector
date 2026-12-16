"""Queue boundary tests with a controlled worker and real on-disk snapshots."""
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from path_manager import PathManager
from qt_workflow import Workflow
from queue_store import QueueStore
from site_config import default_config


URLS = [f'https://www.youtube.com/watch?v=queue00000{i}' for i in range(6)]


def entry(i):
    url = URLS[i]
    preview = dict(url=url, title=f'海边 {i}', platform='youtube', id=url[-11:], uploader='示例作者',
                   duration=30, description='sensitive-description', thumbnail='https://example.test/private-art',
                   qualities=[{'height': 720, 'width': 1280, 'label': '720p'}],
                   plans={'editing': [{'height': 720, 'width': 1280, 'bytes': 42, 'transcode': False,
                                       'url': 'https://invalid.example/private-stream'}]})
    return dict(url=url, preview=preview, quality='720', cover=b'secret-cover')


def report(status, **extra):
    return {'counts': {status: 1}, 'items': [dict(status=status, **extra)]}


class LiveQueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = PathManager.for_parent(self.root)
        self.paths.ensure()
        self.started, self.release = threading.Event(), threading.Event()
        self.calls = []
        self.flow = self.new_flow()
        self.addCleanup(self.release.set)
        self.add(self.flow, 0, 1, 2, 3)
        self.finished = []
        self.flow.batch_finished.connect(self.finished.append)

    def new_flow(self, config=None):
        flow = Workflow(config or default_config(), paths=self.paths)
        settings = flow.settings
        flow.settings = lambda: replace(settings(), interval=0)
        self.addCleanup(self.close, flow)
        return flow

    def add(self, flow, *indices):
        flow.items.update((str(i), entry(i)) for i in indices)

    def until(self, flow, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            flow.poll()
            if condition():
                return
            time.sleep(0.008)
        self.fail((flow.status, flow.progress))

    def close(self, flow):
        self.release.set()
        flow.close()
        self.until(flow, lambda: flow.can_close)

    def blocked(self, url, settings, *, pause, stop, progress_emit, **kwargs):
        self.calls.append((url, settings))
        progress_emit({'stage': 'downloading', 'downloaded': 12, 'total': 80, 'speed': 8})
        if len(self.calls) == 1:
            self.started.set()
            limit = time.monotonic() + 4
            while not self.release.wait(.005) and not stop.is_set() and time.monotonic() < limit:
                pass
        if stop.is_set():
            return report('paused' if pause.is_set() else 'cancelled')
        return report('downloaded')

    def test_cover_option_saved_restored_and_legacy_queue_uses_active_default(self):
        from queue_store import pack, unpack
        base = self.flow.settings()
        self.assertTrue(base.save_cover)
        video = self.paths.video_dir / 'final.mp4'
        video.write_bytes(b'ok')
        row = dict(entry(0), state='downloaded', download_result={
            'cover_status': 'saved', 'confirmed_files': [str(video)]})
        payload = pack(row, replace(base, save_cover=False))
        self.assertNotIn('private-art', payload)
        self.assertNotIn('secret-cover', payload)
        record, request = unpack(payload, base)
        self.assertFalse(request.save_cover)
        self.assertEqual(record['download_result']['cover_status'], 'saved')
        legacy = json.loads(payload)
        del legacy['request']['save_cover']
        self.assertTrue(unpack(json.dumps(legacy), base)[1].save_cover)
        legacy['request']['save_cover'] = 'false'
        with self.assertRaises(ValueError):
            unpack(json.dumps(legacy), base)

    def test_retry_one_failure_category_keeps_siblings(self):
        flow = self.flow
        for key, error in [('0', 'timeout'), ('1', 'disk full'), ('2', 'connection failed')]:
            flow.downloads[key] = dict(entry(int(key)), state='failed', download_result={'error': error})
            flow._download_requests[key] = flow.settings()
        self.assertEqual(flow.failed_downloads('network'), ['0', '2'])
        with patch.object(flow, '_start_download_jobs') as start:
            self.assertTrue(flow.retry_failure_category('network'))
        self.assertEqual([key for key, _ in start.call_args.args[0]], ['0', '2'])
        self.assertEqual(flow.downloads['1']['state'], 'failed')

    def test_append_and_reorder_are_serial_and_summary_is_emitted_once(self):
        f = self.flow
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            self.assertTrue(f.start_download(['0', '1']))
            self.until(f, self.started.is_set)
            self.assertFalse(f.start_download(['0', '1']))
            f.config.update(filename_template='[{id}] {title}', minimum_quality=720)
            f.set_quality(['0', '2'], 'best')
            self.assertTrue(f.start_download(['1', '2', '3', '2']))
            self.assertEqual(f.items['0']['quality'], '720')
            self.assertEqual(f.waiting_keys(), ['1', '2', '3'])
            self.assertEqual(f.downloads['0']['progress']['count'], 4)
            self.assertFalse(f.move_waiting(['0'], 'down'))
            self.assertTrue(f.move_waiting(['2', '3'], 'first'))
            self.assertTrue(f.move_waiting(['2'], 'down'))
            self.assertTrue(f.move_waiting(['1'], 'up'))
            self.assertEqual(f.waiting_keys(), ['3', '1', '2'])
            self.assertEqual(len(self.calls), 1)
            self.release.set()
            self.until(f, lambda: not f.running)
        self.assertEqual([url for url, _ in self.calls], [URLS[i] for i in (0, 3, 1, 2)])
        self.assertEqual(self.calls[0][1].filename_template, '{title}')
        self.assertEqual(self.calls[-1][1].filename_template, '[{id}] {title}')
        self.assertEqual(self.calls[-1][1].quality, 'best')
        self.assertEqual([r['counts'] for r in self.finished], [{'downloaded': 4}])
        self.assertEqual(self.finished[0]['total'], 4)

    def test_add_after_worker_exit_before_main_thread_receives_result(self):
        f = self.flow
        with patch('qt_workflow.run_download', return_value=report('downloaded')) as transfer:
            f.start_download(['0'])
            f._workers[-1].join(2)
            self.assertTrue(f.start_download(['1']))
            self.until(f, lambda: not f.running)
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(len(self.finished), 1)
        self.assertEqual(self.finished[0]['counts'], {'downloaded': 2})

    def test_preview_and_short_alias_dedup_during_transfer(self):
        f = self.flow
        new = entry(4)['preview']
        new['thumbnail'] = None
        with patch('qt_workflow.run_download', side_effect=self.blocked), \
                patch('qt_workflow.preview_video', return_value=new):
            f.start_download(['0'])
            self.until(f, self.started.is_set)
            self.assertEqual(f.start_preview('https://youtu.be/' + URLS[0][-11:]), [])
            key, = f.start_preview(URLS[4], automatic=True)
            self.until(f, lambda: bool(f.items[key].get('preview')))
            self.assertTrue(f.start_download([key]))
            other, = f.start_preview(URLS[5])
            self.until(f, lambda: not f.items[other].get('info_pending'))
            self.assertEqual(f.items[other]['duplicate_of'], key)
            self.assertFalse(f.start_download([other]))
            self.assertEqual(f.active_download_key, '0')
            self.release.set()
            self.until(f, lambda: not f.running)
        self.assertEqual([url for url, _ in self.calls], [URLS[0], URLS[4]])

    def test_pause_append_remove_recover_and_resume_once(self):
        f = self.flow
        f.config.update(filename_template='{author} {title}', minimum_quality=720,
                        quality_policy='ask', output_profile='original', segment_workers=6)
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            f.start_download(['0', '1'])
            self.until(f, self.started.is_set)
            f.request_pause()
            self.until(f, lambda: not f.running)
            self.assertTrue(f.start_download(['1', '2', '3']))
            self.assertFalse(f.running)
            self.assertTrue(f.move_waiting(['3'], 'first'))
            self.assertEqual(f.remove_downloads(['1']), ['1'])
            self.assertIn('1', f.items)
            self.assertEqual(f.waiting_keys(), ['3', '0', '2'])
            self.close(f)
            reopened = self.new_flow()
            self.assertFalse(reopened.running)
            self.assertEqual(reopened.waiting_keys(), ['3', '0', '2'])
            self.assertEqual(reopened.downloads['0']['progress']['downloaded'], 12)
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(reopened.request_pause())
            self.until(reopened, lambda: not reopened.running)
        self.assertEqual([url for url, _ in self.calls[1:]], [URLS[i] for i in (3, 0, 2)])
        for _, request in self.calls[1:]:
            self.assertEqual((request.output, request.data_directory), (self.paths.video_dir, self.paths.data_dir))
            self.assertEqual(request.quality, '720')
            self.assertEqual(request.filename_template, '{author} {title}')
            self.assertEqual(request.output_profile, 'original')
            self.assertEqual(request.segment_workers, 6)
            self.assertEqual(request.quality_policy, 'ask')

    def test_viewing_and_closing_another_window_does_not_block_new_writes(self):
        f = self.flow
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            f.start_download(['0'])
            self.until(f, self.started.is_set)
            viewer = self.new_flow()
            self.assertEqual(viewer.waiting_keys(), ['0'])
            viewer.close()
            self.assertTrue(f.start_download(['1']))
            self.assertFalse(f.queue_warning)
            self.assertEqual(self.new_flow().waiting_keys(), ['0', '1'])
            f.request_pause()
            self.until(f, lambda: not f.running)

    def test_switching_data_roots_keeps_separate_queues_and_bulk_excludes_old_tasks(self):
        f = self.flow
        other = PathManager.for_parent(self.root / 'other')
        other.ensure()
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            f.start_download(['0', '1'])
            self.until(f, self.started.is_set)
            f.request_pause()
            self.until(f, lambda: not f.running)
        with self.assertRaises(ValueError):
            f.set_paths(other)
        f.request_stop()
        self.assertEqual(f.bulk_candidates(), ['2', '3'])
        f.set_paths(other)
        self.assertFalse(f.downloads)
        with patch('qt_workflow.run_download', return_value=report('quality_pending')):
            f.start_download(['2'])
            self.until(f, lambda: not f.running)
        f.set_paths(self.paths)
        self.assertEqual(f.download_counts()['cancelled'], 2)
        self.assertEqual(f.bulk_candidates(), ['3'])
        f.set_paths(other)
        self.assertEqual(list(f.pending_quality()), ['2'])
        f.remove_downloads(['2'])
        self.assertEqual(f.items['2']['state'], 'preview_ready')

    def test_unexpected_exit_snapshot_and_normal_close_both_restore_as_paused(self):
        f = self.flow
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            f.start_download(['0', '1'])
            self.until(f, self.started.is_set)
            f.start_download(['2'])
            live_copy = QueueStore(self.paths.download_queue).load(f.settings())
            self.assertEqual([(key, row['state']) for key, row, _ in live_copy],
                             [('0', 'paused'), ('1', 'paused'), ('2', 'paused')])
            f.close()
            self.until(f, lambda: f.can_close)
            reopened = self.new_flow()
            self.assertEqual(reopened.waiting_keys(), ['0', '1', '2'])
            self.assertTrue(reopened.request_stop())
            self.assertEqual(self.new_flow().download_counts()['cancelled'], 3)
        self.assertEqual(len(self.calls), 1)

    def test_stop_cancels_pending_and_rejects_new_work_until_settled(self):
        f = self.flow
        with patch('qt_workflow.run_download', side_effect=self.blocked):
            f.start_download(['0'])
            self.until(f, self.started.is_set)
            f.start_download(['1', '2'])
            self.assertEqual(f.remove_downloads(['0', '1']), ['1'])
            f.request_stop()
            self.assertFalse(f.start_download(['3']))
            self.until(f, lambda: not f.running)
        self.assertEqual(self.finished[0]['counts'], {'cancelled': 3})
        self.assertEqual(len(self.calls), 1)
        reopened = self.new_flow()
        self.assertEqual(list(reopened.downloads), ['0', '2'])
        self.assertFalse(reopened.paused_jobs)
        self.assertEqual(reopened.download_counts()['cancelled'], 2)

    def test_pending_quality_and_retry_keep_request_after_restart(self):
        f = self.flow
        f.config.update(minimum_quality=1080, quality_policy='ask')
        with patch('qt_workflow.run_download', side_effect=[report('quality_pending', hint='只有 720p'),
                                                          report('failed', error='timeout')]):
            f.start_download(['0', '1'], force=True)
            self.until(f, lambda: not f.running)
        ident = f._download_requests['0'].force_download_id
        self.close(f)
        reopened = self.new_flow()
        self.assertFalse(reopened.paused_jobs)
        self.assertEqual(reopened.pending_quality(), ['0'])
        self.assertEqual(reopened.failed_downloads(), ['1'])
        self.assertTrue(reopened.resolve_quality(['0'], False))
        with patch('qt_workflow.run_download', return_value=report('downloaded')) as transfer:
            self.assertTrue(reopened.retry_all_failed())
            self.until(reopened, lambda: not reopened.running)
        self.assertEqual(transfer.call_args.args[1].force_download_id, ident)
        self.assertEqual(self.new_flow().downloads['0']['state'], 'quality_skipped')

    def test_clearing_completed_keeps_file_and_history_and_missing_file_is_not_success(self):
        f = self.flow
        movie = self.paths.video_dir / 'sample.mp4'
        movie.write_bytes(b'mp4')
        self.paths.archive.write_text('youtube queue000000\n', encoding='utf8')
        with patch('qt_workflow.run_download', side_effect=[
                report('downloaded', confirmed_files=[str(movie)], files=[str(movie)]),
                report('downloaded', confirmed_files=[str(self.root/'gone.mp4')])]):
            f.start_download(['0', '1'])
            self.until(f, lambda: not f.running)
        self.close(f)
        reopened = self.new_flow()
        self.assertEqual(reopened.downloads['1']['state'], 'missing_file')
        self.assertEqual(reopened.completed_keys(), ['0'])
        reopened.remove_downloads(reopened.completed_keys())
        self.assertEqual(list(self.new_flow().downloads), ['1'])
        self.assertEqual(movie.read_bytes(), b'mp4')
        self.assertTrue(self.paths.archive.is_file())

    def test_snapshot_excludes_raw_urls_site_credentials_and_images(self):
        f = self.flow
        f.config['sites']['youtube'].update(cookies='secret-cookie-file', proxy='http://proxy:password@localhost')
        f.items['0']['url'] += '&token=private-source'
        with patch('qt_workflow.run_download', return_value=report('failed', error='https://invalid.test/secret-log')):
            f.start_download(['0'])
            self.until(f, lambda: not f.running)
        raw = self.paths.download_queue.read_bytes()
        for value in (b'private-art', b'private-stream', b'sensitive-description', b'secret-cover',
                      b'secret-cookie-file', b'proxy:password', b'private-source', b'secret-log'):
            self.assertNotIn(value, raw)
        config = default_config()
        config['sites']['youtube']['cookies'] = 'fresh'
        fresh = self.new_flow(config)
        self.assertEqual(fresh._download_requests['0'].site_profiles['youtube']['cookies'], 'fresh')
        self.assertEqual(fresh.items['0']['preview']['plans']['editing'][0]['bytes'], 42)

    def test_corrupt_or_concurrent_snapshots_are_not_overwritten(self):
        self.paths.download_queue.write_bytes(b'not a database')
        f = self.new_flow()
        self.assertTrue(f.queue_warning)
        self.add(f, 0)
        with patch('qt_workflow.run_download', return_value=report('failed')):
            f.start_download(['0'])
            self.until(f, lambda: not f.running)
        self.assertEqual(self.paths.download_queue.read_bytes(), b'not a database')

    def test_concurrent_window_detects_a_new_revision(self):
        other = self.new_flow()
        self.add(other, 1)
        with patch('qt_workflow.run_download', return_value=report('failed')):
            self.flow.start_download(['0'])
            self.until(self.flow, lambda: not self.flow.running)
            other.start_download(['1'])
            self.until(other, lambda: not other.running)
        self.assertTrue(other.queue_warning)
        self.assertEqual(list(self.new_flow().downloads), ['0'])

    def test_invalid_row_is_ignored_without_executing_or_losing_siblings(self):
        f = self.flow
        with patch('qt_workflow.run_download', return_value=report('failed')):
            f.start_download(['0', '1'])
            self.until(f, lambda: not f.running)
        self.close(f)
        db = sqlite3.connect(self.paths.download_queue)
        try:
            data = json.loads(db.execute("select payload from tasks where task='0'").fetchone()[0])
            data['request']['output'] = str(self.root / 'other')
            db.execute("update tasks set payload=? where task='0'", (json.dumps(data),))
            db.commit()
        finally:
            db.close()
        reopened = self.new_flow()
        self.assertEqual(list(reopened.downloads), ['1'])
        self.assertIn('1 条', reopened.queue_warning)
        self.assertFalse((self.root / 'other').exists())
