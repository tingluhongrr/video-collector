"""Incremental preview contracts: independent tasks, cache and stale-result safety."""
import io
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from cover_cache import video_identity
from test_gui import destroy_root, make_test_app


URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'
OTHER = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'


def information(url=URL, title='视频甲'):
    return dict(id=url.rsplit('=', 1)[-1], url=url, title=title, platform='youtube',
                uploader='作者', duration=19, description='简介',
                thumbnail='https://example.invalid/cover.png',
                qualities=[{'height': 360, 'label': '640 × 360'},
                           {'height': 720, 'label': '1280 × 720'}])


def image_bytes(colour):
    stream = io.BytesIO()
    Image.new('RGB', (48, 27), colour).save(stream, 'PNG')
    return stream.getvalue()


class PreviewUiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = make_test_app(self.root)
        self.scheduler = Mock()
        self.scheduler.submit_info.return_value = True
        self.scheduler.submit_cover.return_value = True
        self.scheduler.idle.return_value = True
        self.scheduler.wait_idle.return_value = True
        self.scheduler.workers_alive.return_value = False
        self.scheduler.threads = ()
        self.app._preview_scheduler = self.scheduler
        save = patch('gui.save_config')
        save.start()
        self.addCleanup(save.stop)
        self.addCleanup(self.destroy_gui)

    def destroy_gui(self):
        scheduler = getattr(self.app, '_preview_scheduler', None)
        if scheduler is not None:
            scheduler.shutdown()
            scheduler.wait_idle(5)
            for thread in scheduler.threads:
                thread.join(5)
        self.app.progress.stop()
        destroy_root(self.root)

    def item(self, key='a', url=URL, data=None, cover=None):
        item = {'url': url, 'quality': '360', 'info_generation': 1, 'cover_generation': 1,
                'info_pending': data is None,
                'parse_state': '信息解析成功' if data else '等待解析',
                'cover_state': '获取成功' if cover else '等待获取',
                'cover': cover, 'cover_done': cover is not None}
        if data is not None:
            item['preview'] = data
        self.app.items[key] = item
        self.app.tree.insert('', 'end', iid=key, values=(data['title'] if data else url, item['parse_state']))
        return item

    def select(self, key):
        self.app.tree.selection_set(key)
        self.app.tree.focus(key)
        self.app.render_selection()

    def event(self, key, kind, state, value=None, *, generation=None, source=None, error=''):
        item = self.app.items.get(key, {})
        if generation is None:
            generation = item.get('info_generation' if kind == 'info' else 'cover_generation', 1)
        if source is None:
            source = item.get('url') if kind == 'info' else (item.get('preview') or {}).get('url')
        self.app.events.put(('preview_task', {'item_id': key, 'generation': generation, 'source': source,
                                             'kind': kind, 'state': state, 'value': value, 'error': error}))
        self.app.poll()

    def drain(self, timeout=5):
        scheduler = self.app.preview_scheduler()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.poll()
            if scheduler.wait_idle(.05):
                self.app.poll()
                if scheduler.idle() and self.app.events.empty():
                    return
        self.fail('Isolated preview tasks did not become idle')

    def test_out_of_order_information_and_cover_only_update_their_own_rows(self):
        self.item('a', URL)
        self.item('b', OTHER)
        self.select('b')
        self.event('b', 'info', 'succeeded', information(OTHER, '视频乙'))
        self.event('a', 'info', 'succeeded', information(URL, '视频甲'))
        self.assertEqual(self.app.title_label['text'], '视频乙')
        self.assertEqual(self.app.items['a']['preview']['url'], URL)
        self.assertEqual(self.app.items['b']['preview']['url'], OTHER)
        red, blue = image_bytes('red'), image_bytes('blue')
        self.event('b', 'cover', 'succeeded', red)
        self.event('a', 'cover', 'succeeded', blue)
        self.assertEqual(self.app._cover_bytes, red)
        self.select('a')
        self.assertEqual(self.app.title_label['text'], '视频甲')
        self.assertEqual(self.app._cover_bytes, blue)

    def test_cover_failure_keeps_metadata_and_download_action_available(self):
        data = information()
        self.item(data=data)
        self.select('a')
        self.event('a', 'cover', 'failed', error='Cover server offline')
        self.assertEqual(self.app.items['a']['preview'], data)
        self.assertNotEqual(self.app.items['a']['parse_state'], '解析失败')
        self.assertEqual(self.app.items['a']['cover_state'], '获取失败')
        self.assertEqual(str(self.app.download_button['state']), 'normal')

    def test_cover_can_retry_without_repeating_information_request(self):
        data = information()
        item = self.item(data=data)
        item.update(cover_state='获取失败', cover_done=True)
        self.select('a')
        self.scheduler.reset_mock()
        self.app.retry_cover_selected()
        self.scheduler.submit_info.assert_not_called()
        self.scheduler.submit_cover.assert_called_once()
        self.assertEqual(self.app.items['a']['preview'], data)

    def test_blocked_cover_does_not_block_starting_a_download(self):
        self.app._preview_scheduler = None
        entered, release = threading.Event(), threading.Event()

        def fetch_cover(*args, **kwargs):
            entered.set()
            release.wait(5)
            return image_bytes('blue')

        with patch('gui.preview_video', return_value=information()), \
                patch('gui.thumbnail_bytes', side_effect=fetch_cover), \
                patch.object(self.app, 'start_download_jobs') as download:
            try:
                self.app.start_preview(URL)
                scheduler = self.app.preview_scheduler()
                self.assertTrue(scheduler.wait_idle(2, kind='info'))
                self.app.poll()
                self.assertTrue(entered.wait(2))
                key = next(iter(self.app.items))
                self.select(key)
                self.assertFalse(self.app.running)
                self.assertEqual(str(self.app.download_button['state']), 'normal')
                self.app.start_download([key])
                download.assert_called_once()
                self.assertFalse(scheduler.idle(kind='cover'))
            finally:
                release.set()
                self.drain()

    def test_repeated_selection_and_readding_successful_video_make_no_network_request(self):
        self.item(data=information(), cover=image_bytes('blue'))
        with patch('gui.preview_video') as extract, patch('gui.thumbnail_bytes') as cover:
            for _ in range(4):
                self.select('a')
            self.app.start_preview('https://youtu.be/BaW_jenozKc?t=12')
        extract.assert_not_called()
        cover.assert_not_called()
        self.scheduler.submit_info.assert_not_called()
        self.scheduler.submit_cover.assert_not_called()
        self.assertEqual(len(self.app.items), 1)

    def test_selection_restores_disk_cached_cover_without_network(self):
        self.app._preview_scheduler = None
        data, expected = information(), image_bytes('green')
        self.assertTrue(self.app._cover_cache.store(video_identity(data), expected))
        self.item(data=data)
        with patch('gui.preview_video') as extract, patch('gui.thumbnail_bytes') as cover:
            self.select('a')
            self.drain()
        extract.assert_not_called()
        cover.assert_not_called()
        self.assertEqual(self.app.items['a']['cover'], expected)
        self.assertEqual(self.app._cover_bytes, expected)

    def test_metadata_retry_fills_missing_fields_and_preserves_cached_values_and_quality(self):
        data = information(title='保留的标题')
        data.update(uploader=None, duration=None)
        self.item(data=data, cover=image_bytes('blue'))
        self.select('a')
        self.app.retry_preview_selected()
        self.scheduler.submit_info.assert_called_once()
        self.event('a', 'info', 'succeeded', information(title='平台后来改的标题'))
        item = self.app.items['a']
        self.assertEqual(item['preview']['title'], '保留的标题')
        self.assertEqual(item['preview']['uploader'], '作者')
        self.assertEqual(item['preview']['duration'], 19)
        self.assertEqual(item['quality'], '360')

    def test_explicit_refresh_can_replace_cached_information_and_reject_old_generation(self):
        item = self.item(data=information(title='旧标题'), cover=image_bytes('blue'))
        self.select('a')
        old_generation = item['info_generation']
        self.app.refresh_preview_selected()
        self.scheduler.submit_info.assert_called_once()
        self.assertNotEqual(item['info_generation'], old_generation)
        self.event('a', 'info', 'succeeded', information(title='迟到旧请求'), generation=old_generation)
        self.assertEqual(item['preview']['title'], '旧标题')
        self.event('a', 'info', 'succeeded', information(title='刷新后的标题'))
        self.assertEqual(item['preview']['title'], '刷新后的标题')
        self.assertEqual(item['quality'], '360')

    def test_old_cover_generation_cannot_replace_current_cover(self):
        current, stale = image_bytes('red'), image_bytes('blue')
        item = self.item(data=information(), cover=current)
        self.select('a')
        self.event('a', 'cover', 'succeeded', stale, generation=item['cover_generation'] - 1)
        self.assertEqual(item['cover'], current)
        self.assertEqual(self.app._cover_bytes, current)

    def test_refresh_identity_change_cancels_old_cover_and_schedules_only_new_identity(self):
        short = 'https://v.douyin.com/TestAlias/'
        old = information('https://www.douyin.com/video/6961737553342991651', '旧作品')
        old.update(id='6961737553342991651', platform='douyin')
        new = information('https://www.douyin.com/video/6961737553342991652', '新作品')
        new.update(id='6961737553342991652', platform='douyin')
        item = self.item(url=short, data=old)
        item['cover_pending'] = True
        old_cover_generation = item['cover_generation']
        self.select('a')
        self.app.refresh_preview_selected()
        self.event('a', 'info', 'queued')
        self.event('a', 'info', 'running')
        self.select('a')
        self.scheduler.submit_cover.assert_not_called()
        self.event('a', 'info', 'succeeded', new)
        self.scheduler.submit_cover.assert_called_once()
        requested = self.scheduler.submit_cover.call_args.args[2]
        self.assertEqual(requested['id'], new['id'])
        self.assertEqual(requested['url'], new['url'])
        self.assertNotEqual(item['cover_generation'], old_cover_generation)
        self.event('a', 'cover', 'succeeded', image_bytes('red'),
                   generation=old_cover_generation, source=old['url'])
        self.assertIsNone(item.get('cover'))
        self.assertIsNone(self.app._cover_bytes)
        current = image_bytes('green')
        self.event('a', 'cover', 'succeeded', current, source=new['url'])
        self.assertEqual(item['cover'], current)
        self.assertEqual(self.app._cover_bytes, current)

    def test_cancelling_refresh_preserves_cached_information_and_exits_running_parse_state(self):
        item = self.item(data=information(), cover=image_bytes('blue'))
        self.select('a')
        self.app.refresh_preview_selected()
        self.event('a', 'info', 'running')
        self.assertEqual(item['parse_state'], '正在解析')
        self.app.cancel_preview_selected()
        self.assertEqual(item['preview']['title'], '视频甲')
        self.assertIn(item['parse_state'], ('信息解析成功', '部分成功'))
        self.assertFalse(item.get('info_pending'))
        self.assertEqual(str(self.app.download_button['state']), 'normal')
        self.assertNotIn('正在解析', self.app.tree.set('a', 'status'))

    def test_wrong_source_information_is_ignored_even_with_matching_item_id(self):
        item = self.item()
        self.event('a', 'info', 'succeeded', information(OTHER, '错误视频'), source=OTHER)
        self.assertNotIn('preview', item)

    def test_deleting_queue_item_cancels_its_tasks_and_ignores_late_results(self):
        item = self.item()
        generation = item['info_generation']
        self.select('a')
        self.app.remove_selected()
        self.assertNotIn('a', self.app.items)
        self.assertFalse(self.app.tree.exists('a'))
        self.assertTrue(any(call.args and call.args[0] == 'a' for call in self.scheduler.cancel.call_args_list))
        self.event('a', 'info', 'succeeded', information(), generation=generation, source=URL)
        self.event('a', 'cover', 'succeeded', image_bytes('blue'), generation=1, source=URL)
        self.assertFalse(self.app.items)

    def test_cancelled_preview_can_retry_without_accepting_late_result(self):
        item = self.item()
        self.select('a')
        generation = item['info_generation']
        self.app.cancel_preview_selected()
        self.assertTrue(self.scheduler.cancel.called)
        self.event('a', 'info', 'succeeded', information(title='取消后迟到'), generation=generation)
        self.assertNotIn('preview', item)
        self.app.retry_preview_selected()
        self.scheduler.submit_info.assert_called_once()

    def test_information_and_cover_events_do_not_overwrite_download_progress_or_pause_snapshot(self):
        item = self.item()
        self.select('a')
        self.app.running, self.app.task_kind = True, 'download'
        self.app.progress_title.set('正在下载另一条视频')
        self.app.progress_detail.set('已有下载速度和进度')
        snapshot = [('paused', {'quality': '720'})]
        self.app.paused_jobs, self.app.paused_settings = snapshot, self.app.settings()
        self.event('a', 'info', 'succeeded', information())
        self.event('a', 'cover', 'failed', error='offline')
        self.assertTrue(self.app.running)
        self.assertEqual(self.app.task_kind, 'download')
        self.assertEqual(self.app.progress_title.get(), '正在下载另一条视频')
        self.assertEqual(self.app.progress_detail.get(), '已有下载速度和进度')
        self.assertIs(self.app.paused_jobs, snapshot)
        self.assertIn('preview', item)
        self.assertIn('部分成功', self.app.tree.set('a', 'status'))

    def test_cover_events_preserve_active_download_row_status(self):
        self.item(data=information())
        self.select('a')
        self.app.running, self.app.task_kind = True, 'download'
        self.app._active_download_key = 'a'
        self.app.set_row_status('a', '下载中')
        self.event('a', 'cover', 'failed', error='offline')
        self.assertEqual(self.app.tree.set('a', 'status'), '下载中')
        self.assertEqual(self.app.items['a']['cover_state'], '获取失败')

    def test_close_cancels_scheduler_and_waits_for_workers_before_destroying_window(self):
        self.scheduler.workers_alive.return_value = True
        with patch.object(self.app, 'destroy_window') as destroy:
            self.app.close()
            self.scheduler.shutdown.assert_called_once()
            destroy.assert_not_called()
            self.scheduler.workers_alive.return_value = False
            self.app.poll()
            destroy.assert_called_once()

    def test_completed_preview_tasks_clear_busy_footer_without_changing_download_state(self):
        item = self.item(data=information(), cover=image_bytes('blue'))
        self.app._preview_activity = True
        self.app.status.set('正在后台解析')
        self.app.finish_preview_activity()
        self.assertNotIn('正在', self.app.status.get())
        self.assertEqual(str(self.app.stop_button['state']), 'disabled')
        self.app._preview_activity = True
        self.app.running, self.app.task_kind = True, 'download'
        self.app.status.set('下载仍在进行')
        self.app.finish_preview_activity()
        self.assertEqual(self.app.status.get(), '下载仍在进行')


if __name__ == '__main__':
    unittest.main()
