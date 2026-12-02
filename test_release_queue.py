"""Release queue workflows: additive import, recovery, cancellation and closure."""
import io
import tempfile
import threading
import time
import tkinter as tk
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from history_ui import HistoryWindow
from test_gui import destroy_root, make_test_app


URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'
OTHER = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'


def information(url=URL, title='测试视频'):
    return dict(id=url.rsplit('=', 1)[-1], url=url, title=title, platform='youtube', uploader='作者', duration=19,
                description='视频简介', thumbnail='https://example.invalid/cover.png',
                qualities=[{'height': 720, 'label': '1280 × 720'}])


class ReleaseQueueTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = make_test_app(self.root)
        save = patch('gui.save_config')
        save.start()
        self.addCleanup(save.stop)
        cover = patch('gui.thumbnail_bytes', return_value=None)
        cover.start()
        self.addCleanup(cover.stop)
        self.addCleanup(self.destroy_gui)

    def destroy_gui(self):
        scheduler = getattr(self.app, '_preview_scheduler', None)
        if scheduler is not None:
            scheduler.shutdown()
            scheduler.wait_idle(5)
            for worker in scheduler.threads:
                worker.join(5)
        self.app.progress.stop()
        destroy_root(self.root)

    def add(self, text):
        with patch.object(self.app, 'start_preview_jobs') as launch:
            self.app.start_preview(text)
        return launch

    def drain_preview(self, timeout=5):
        deadline = time.monotonic() + timeout
        scheduler = self.app.preview_scheduler()
        while time.monotonic() < deadline:
            self.app.poll()
            if scheduler.wait_idle(.05):
                self.app.poll()
                if scheduler.idle() and self.app.events.empty():
                    return
        self.fail('Preview scheduler did not finish its isolated tasks')

    def complete(self, key, url=URL):
        self.app.events.put(('preview', (key, information(url))))
        self.app.events.put(('done', '解析完成'))
        self.app.poll()

    def test_additive_import_retains_completed_row_and_deduplicates_canonical_links(self):
        app = self.app
        launch = self.add(URL)
        first = next(iter(app.items))
        self.complete(first)
        original = {'status': 'downloaded', 'files': [], 'directory': 'old-download'}
        app.items[first]['download_result'] = original
        launch = self.add('https://youtu.be/BaW_jenozKc?t=12\n' + OTHER + '\n' + OTHER)
        jobs, _ = launch.call_args.args
        self.assertEqual([url for _, url in jobs], [OTHER])
        self.assertEqual(len(app.items), 2)
        self.assertIs(app.items[first]['download_result'], original)
        self.assertTrue(app.tree.exists(first))

    def test_txt_import_automatically_parses_without_second_button_click(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'links.txt'
            source.write_text(URL + '\n' + OTHER, encoding='utf-8-sig')
            with patch('gui.filedialog.askopenfilename', return_value=str(source)), \
                    patch.object(self.app, 'start_preview_jobs') as launch:
                self.app.import_file()
        jobs, _ = launch.call_args.args
        self.assertEqual([url for _, url in jobs], [URL, OTHER])
        self.assertEqual(len(self.app.items), 2)
        self.assertFalse(self.app.running, 'Parsing must not claim the download/update foreground worker')
        self.assertNotEqual(self.app.task_kind, 'preview')

    def test_preview_and_cover_work_remain_off_gui_thread(self):
        app = self.app
        entered, release = threading.Event(), threading.Event()
        calls = []
        image = io.BytesIO()
        Image.new('RGB', (32, 18), 'blue').save(image, format='PNG')

        def extract(url, settings, emit, **kwargs):
            calls.append(threading.get_ident())
            entered.set()
            release.wait(5)
            return information(url)

        with patch('gui.preview_video', side_effect=extract), \
                patch('gui.thumbnail_bytes', return_value=image.getvalue()) as cover:
            try:
                app.start_preview(URL)
                self.assertTrue(entered.wait(2))
                self.assertFalse(app.running)
                self.root.update_idletasks()
                self.assertNotEqual(calls, [threading.get_ident()])
            finally:
                release.set()
            self.drain_preview()
        cover.assert_called_once()
        self.assertFalse(app.running)
        self.assertEqual(app.title_label.cget('text'), '测试视频')
        self.assertEqual(app.cover.cget('text'), '')

    def test_failed_parse_keeps_row_and_continues_cover_failure_uses_placeholder(self):
        app = self.app
        def extract(url, settings, emit, **kwargs):
            if url == URL:
                raise RuntimeError('Cookie: secret-value')
            return information(url)

        with patch('gui.preview_video', side_effect=extract), \
                patch('gui.thumbnail_bytes', side_effect=OSError('cover offline')):
            app.start_preview(URL + '\n' + OTHER)
            self.drain_preview()
        first, second = list(app.items)
        self.assertIn('error', app.items[first])
        self.assertEqual(app.items[first]['parse_state'], '解析失败')
        self.assertEqual(app.items[second]['preview']['url'], OTHER)
        self.assertIsNone(app.items[second].get('cover'))
        self.assertTrue(app.items[second]['cover_done'])
        app.tree.selection_set(second)
        app.render_selection()
        self.assertIn('封面获取失败', app.cover.cget('text'))
        self.assertIn('不影响下载', app.cover.cget('text'))
        self.assertNotIn('secret-value', '\n'.join(app.logs))

    def test_retry_selected_failed_row_reuses_key_and_keeps_other_rows(self):
        app = self.app
        launch = self.add(URL + '\n' + OTHER)
        jobs, _ = launch.call_args.args
        first, second = [key for key, _ in jobs]
        app.events.put(('preview_error', (first, '暂时无法连接')))
        app.events.put(('preview', (second, information(OTHER))))
        app.events.put(('done', '完成'))
        app.poll()
        app.tree.selection_set(first)
        with patch.object(app, 'start_preview_jobs') as launch:
            app.retry_preview_selected()
        retry_jobs, _ = launch.call_args.args
        self.assertEqual(retry_jobs, [(first, URL)])
        self.assertEqual(len(app.items), 2)
        self.assertIn('preview', app.items[second])

    def test_readding_unexecuted_parse_retries_original_row(self):
        self.add(URL)
        key = next(iter(self.app.items))
        self.app.events.put(('done', '已停止'))
        self.app.poll()
        launch = self.add(URL)
        self.assertEqual(launch.call_args.args[0], [(key, URL)])
        self.assertEqual(len(self.app.items), 1)

    def test_resolved_shortlink_duplicate_cannot_be_downloaded_twice(self):
        app = self.app
        launch = self.add(URL + '\nhttps://v.douyin.com/TestShort/')
        jobs, _ = launch.call_args.args
        for key, _ in jobs:
            app.events.put(('preview', (key, information(URL))))
        app.events.put(('done', '完成'))
        app.poll()
        self.assertEqual(sum(bool(item.get('preview')) for item in app.items.values()), 1)
        self.assertEqual(app.tree.set(jobs[1][0], 'status'), '重复链接')

    def test_paused_snapshot_protects_all_new_foreground_operations(self):
        app = self.app
        self.add(URL)
        key = next(iter(app.items))
        self.complete(key)
        snapshot = [(key, dict(app.items[key]))]
        app.paused_jobs, app.paused_settings = snapshot, app.settings()
        app.update_buttons()
        with patch.object(app, 'launch_worker') as launch, patch.object(app, 'start_preview_jobs') as preview, \
                patch('gui.filedialog.askopenfilename') as dialog:
            app.start_preview(OTHER)
            app.start_download([key])
            app.start_update()
            app.import_file()
            app.redownload_history({'url': OTHER})
        launch.assert_not_called()
        preview.assert_not_called()
        dialog.assert_not_called()
        self.assertIs(app.paused_jobs, snapshot)
        self.assertEqual(str(app.preview_button['state']), 'disabled')
        self.assertEqual(str(app.stop_button['state']), 'normal')

    def test_stopping_paused_queue_clears_resume_snapshot_and_allows_retry(self):
        app = self.app
        self.add(URL)
        key = next(iter(app.items))
        self.complete(key)
        app.paused_jobs, app.paused_settings = [(key, dict(app.items[key]))], app.settings()
        app.pause.set()
        app.stop.set()
        app.request_stop()
        self.assertFalse(app.paused_jobs)
        self.assertIsNone(app.paused_settings)
        self.assertFalse(app.pause.is_set())
        self.assertEqual(str(app.preview_button['state']), 'normal')
        self.assertEqual(app.tree.set(key, 'status'), '已停止')

    def test_download_worker_passes_distinct_stop_and_pause_signals(self):
        app = self.app
        item = {'url': URL, 'preview': information(), 'quality': '720'}
        with patch('gui.run_download', return_value={'counts': {'cancelled': 1}, 'items': [{'status': 'cancelled'}]}) as download:
            app.download_worker([('key', item)], replace(app.settings(), interval=0), 1)
        self.assertIs(download.call_args.kwargs['stop'], app.stop)
        self.assertIs(download.call_args.kwargs['pause'], app.pause)
        self.assertIsNot(app.stop, app.pause)

    def test_close_waits_for_foreground_thread_and_closes_after_done(self):
        app = self.app
        entered, release = threading.Event(), threading.Event()

        def extract(url, settings, emit, **kwargs):
            entered.set()
            release.wait(5)
            return information(url)

        with patch('gui.preview_video', side_effect=extract), patch('gui.thumbnail_bytes', return_value=None) as cover, \
                patch.object(app, 'destroy_window') as destroy:
            try:
                app.start_preview(URL)
                self.assertTrue(entered.wait(2))
                app.close()
                self.assertTrue(app._closing)
                destroy.assert_not_called()
            finally:
                release.set()
                scheduler = app.preview_scheduler()
                self.assertTrue(scheduler.wait_idle(5))
                for worker in scheduler.threads:
                    worker.join(5)
            app.poll()
            destroy.assert_called_once()
            cover.assert_not_called()

    def test_stale_queue_events_are_ignored_after_row_removal(self):
        app = self.app
        before = app.progress_title.get()
        for event in [('row_status', ('missing', '读取信息')), ('preview', ('missing', information())),
                      ('cover', ('missing', b'invalid')), ('preview_error', ('missing', 'error')),
                      ('download_result', ('missing', {'status': 'failed'})),
                      ('progress', {'key': 'missing', 'stage': 'downloading', 'index': 1, 'count': 1})]:
            app.events.put(event)
        app.poll()
        self.assertEqual(app.items, {})
        self.assertEqual(app.progress_title.get(), before)

    def test_error_display_and_log_consumer_redact_network_secrets(self):
        app = self.app
        self.add(URL)
        key = next(iter(app.items))
        secret = 'Cookie: secret-cookie\nproxy http://user:secret-password@127.0.0.1:7890'
        app.events.put(('preview_error', (key, secret)))
        app.events.put(('log', secret))
        app.events.put(('download_result', (key, {'status': 'failed', 'hint': secret})))
        app.poll()
        text = '\n'.join(app.logs) + app.description.cget('text') + app.items[key]['download_result']['hint']
        self.assertNotIn('secret-cookie', text)
        self.assertNotIn('secret-password', text)
        self.assertIn('[已隐藏]', text)

    def test_preview_consumer_filters_malformed_quality_entries(self):
        self.add(URL)
        key = next(iter(self.app.items))
        data = information()
        data['qualities'] = [None, {}, {'height': 'bad', 'label': 'bad'}, {'height': 720, 'label': '720P'}]
        self.app.events.put(('preview', (key, data)))
        self.app.poll()
        self.assertEqual(self.app.items[key]['preview']['qualities'], [{'height': 720, 'label': '720P'}])

    def test_history_refresh_coalesces_repeated_requests_into_one_followup(self):
        app = self.app
        with patch('history_ui.threading.Thread') as factory:
            dialog = HistoryWindow(app)
            try:
                self.assertEqual(factory.call_count, 1)
                dialog.refresh()
                dialog.refresh()
                self.assertEqual(factory.call_count, 1)
                dialog.loaded(dialog._generation, [])
                self.assertEqual(factory.call_count, 2)
                self.assertTrue(dialog._loading)
                dialog.cancel_refresh()
                dialog.loaded(dialog._generation, [])
                self.assertEqual(factory.call_count, 2)
            finally:
                dialog.window.destroy()

    def test_close_waits_for_cookie_background_worker(self):
        app = self.app
        worker = Mock()
        worker.is_alive.return_value = True
        app.site_dialog = Mock(_worker=worker)
        with patch.object(app, 'destroy_window') as destroy:
            app.close()
            destroy.assert_not_called()
            worker.is_alive.return_value = False
            app.poll()
            destroy.assert_called_once()

    def test_removing_waiting_task_never_removes_or_downloads_active_task(self):
        app = self.app
        entered, release = threading.Event(), threading.Event()
        for key, url in [('active', URL), ('waiting', OTHER)]:
            app.items[key] = {'url': url, 'preview': information(url), 'quality': '720'}
            app.tree.insert('', 'end', iid=key, values=('测试视频', '待下载'))
        jobs = [(key, dict(item)) for key, item in app.items.items()]

        def transfer(source, settings, **kwargs):
            entered.set()
            release.wait(5)
            return {'counts': {'downloaded': 1}, 'items': [{'status': 'downloaded'}]}

        app.running, app.task_kind = True, 'download'
        with patch('gui.run_download', side_effect=transfer) as download:
            worker = threading.Thread(target=app.download_worker,
                                      args=(jobs, replace(app.settings(), interval=0), 1))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                app.tree.selection_set(('active', 'waiting'))
                app.remove_selected()
                self.assertIn('active', app.items)
                self.assertNotIn('waiting', app.items)
                self.assertTrue(app.tree.exists('active'))
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(download.call_count, 1)
        app.poll()
        self.assertFalse(app.running)
        self.assertEqual(app.tree.set('active', 'status'), '已下载')

    def test_removed_waiting_task_does_not_reappear_in_paused_snapshot(self):
        app = self.app
        for key, url in [('active', URL), ('waiting', OTHER)]:
            app.items[key] = {'url': url, 'preview': information(url), 'quality': '720'}
            app.tree.insert('', 'end', iid=key, values=('测试视频', '待下载'))
        jobs = [(key, dict(item)) for key, item in app.items.items()]
        app._removed_download_keys.add('waiting')
        app.pause.set()
        app.stop.set()
        app.download_worker(jobs, replace(app.settings(), interval=0), 1)
        app.poll()
        self.assertEqual([key for key, _ in app.paused_jobs], ['active'])

    def test_close_tracks_retired_history_worker_after_window_reopened(self):
        app = self.app
        old, current = Mock(), Mock()
        old.is_alive.return_value = True
        current.is_alive.return_value = False
        app.track_worker(old)
        app.history_dialog = Mock(_worker=current)
        with patch.object(app, 'destroy_window') as destroy:
            app.close()
            app.poll()
            destroy.assert_not_called()
            old.is_alive.return_value = False
            app.poll()
            destroy.assert_called_once()

    def test_settings_navigation_reuses_existing_cookie_dialog(self):
        app = self.app
        app.site_dialog = Mock(_closed=False)
        with patch('gui.SiteSettings') as factory:
            app.connection_settings()
        factory.assert_not_called()
        app.site_dialog.dialog.lift.assert_called_once()


if __name__ == '__main__':
    unittest.main()
