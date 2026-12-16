"""Text edits automatically enqueue complete links without button clicks."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from test_gui import destroy_root, make_test_app


URL = 'https://www.youtube.com/watch?v=ZSaPaCtZ1eo'
OTHER = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'
THIRD = 'https://www.youtube.com/watch?v=kJQP7kiw5Fk'


class AutoInputTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = make_test_app(self.root)
        # Exercise the real Tk Modified/after path with a short test interval.
        self.app.AUTO_PARSE_DELAY_MS = 30
        self.save_patch = patch('gui.save_config')
        self.save_patch.start()
        self.addCleanup(self.save_patch.stop)
        self.jobs_patch = patch.object(self.app, 'start_preview_jobs')
        self.jobs = self.jobs_patch.start()
        self.addCleanup(self.jobs_patch.stop)
        self.addCleanup(self.destroy_gui)

    def destroy_gui(self):
        scheduler = self.app._preview_scheduler
        if scheduler is not None:
            scheduler.shutdown()
            scheduler.wait_idle(5)
            for thread in scheduler.threads:
                thread.join(5)
        try:
            if self.root.winfo_exists():
                self.app.progress.stop()
                destroy_root(self.root)
        except tk.TclError:
            pass

    def pump(self, seconds=.12):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(.003)

    def wait(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            time.sleep(.003)
        self.fail('Text edit did not automatically reach the queue')

    def insert(self, text):
        self.app.links.insert('end', text)
        self.root.update()

    def submitted_urls(self):
        return [[url for _, url in call.args[0]] for call in self.jobs.call_args_list]

    def test_pasted_link_enters_queue_without_pressing_parse_button(self):
        self.insert(URL)
        self.wait(lambda: self.jobs.call_count == 1)
        self.assertEqual(self.submitted_urls(), [[URL]])
        self.assertEqual([item['url'] for item in self.app.items.values()], [URL])
        self.assertEqual(len(self.app.tree.get_children()), 1)

    def test_incomplete_youtube_link_waits_until_its_video_id_is_complete(self):
        with patch('gui.messagebox.showinfo') as info, patch('gui.messagebox.showerror') as error:
            self.insert(URL[:-1])
            self.pump()
            self.assertFalse(self.app.items)
            self.jobs.assert_not_called()
            self.insert(URL[-1])
            self.wait(lambda: self.jobs.call_count == 1)
        self.assertEqual(self.submitted_urls(), [[URL]])
        info.assert_not_called()
        error.assert_not_called()

    def test_rapid_edits_replace_the_pending_timer_instead_of_submitting_each_edit(self):
        self.app.AUTO_PARSE_DELAY_MS = 120
        self.insert(URL)
        for suffix in ('&', 't', '=', '2'):
            self.pump(.015)
            self.insert(suffix)
        self.jobs.assert_not_called()
        self.wait(lambda: self.jobs.call_count == 1)
        self.pump(.18)
        self.assertEqual(self.submitted_urls(), [[URL]])

    def test_repeated_text_edits_and_aliases_do_not_enqueue_duplicate_links(self):
        self.insert(URL)
        self.wait(lambda: self.jobs.call_count == 1)
        self.insert('\nhttps://youtu.be/ZSaPaCtZ1eo?t=8\n')
        self.pump()
        self.assertEqual(self.submitted_urls(), [[URL]])
        self.assertEqual(len(self.app.items), 1)

    def test_failed_or_removed_old_input_is_not_automatically_retried_when_new_link_is_added(self):
        self.insert(URL)
        self.wait(lambda: self.jobs.call_count == 1)
        first = next(iter(self.app.items))
        self.app.items[first].update(error='temporary failure', info_pending=False)
        self.insert('\n' + OTHER)
        self.wait(lambda: self.jobs.call_count == 2)
        self.app.tree.selection_set(first)
        self.app.remove_selected()
        self.assertNotIn(first, self.app.items)
        self.insert('\n' + THIRD)
        self.wait(lambda: self.jobs.call_count == 3)
        self.assertEqual(self.submitted_urls(), [[URL], [OTHER], [THIRD]])
        self.assertNotIn(URL, [item['url'] for item in self.app.items.values()])

    def test_download_or_pause_defers_input_until_idle_without_losing_it(self):
        for busy, source in [('download', URL), ('paused', OTHER)]:
            with self.subTest(busy=busy):
                self.app.running = busy == 'download'
                self.app.task_kind = 'download' if self.app.running else None
                self.app.paused_jobs = [('existing', {})] if busy == 'paused' else []
                calls = self.jobs.call_count
                self.insert('\n' + source)
                self.pump()
                self.assertEqual(self.jobs.call_count, calls)
                self.app.running, self.app.task_kind, self.app.paused_jobs = False, None, []
                self.app.update_buttons()
                self.wait(lambda: self.jobs.call_count == calls + 1)
        self.assertEqual(self.submitted_urls(), [[URL], [OTHER]])

    def test_clear_and_close_cancel_pending_automatic_work(self):
        self.app.AUTO_PARSE_DELAY_MS = 120
        self.insert(URL)
        self.app.clear_links()
        self.pump(.18)
        self.jobs.assert_not_called()
        self.assertFalse(self.app.links.get('1.0', 'end').strip())
        self.insert(URL)
        self.app.close()
        self.jobs.assert_not_called()
        self.assertFalse(self.root.tk.call('after', 'info'))

    def test_invalid_text_and_automatic_settings_errors_never_display_modal_dialogs(self):
        with patch('gui.messagebox.showinfo') as info, patch('gui.messagebox.showerror') as error:
            self.insert('not a link\nhttps://www.youtube.com/watch?v=short')
            self.pump()
            self.assertFalse(self.app.items)
            self.app.output.set('')
            self.insert('\n' + URL)
            self.pump()
            self.jobs.assert_not_called()
        info.assert_not_called()
        error.assert_not_called()

    def test_manual_submit_and_txt_import_do_not_repeat_when_modified_timer_fires(self):
        # Deliver Modified synchronously, then click before Tk processes the
        # debounce timer. A full update() can already run it on a busy desktop.
        self.app.links.insert('end', URL)
        self.app.links.event_generate('<<Modified>>', when='now')
        self.assertIsNotNone(self.app._auto_parse_after)
        self.jobs.assert_not_called()
        self.app.start_preview()
        self.assertEqual(self.jobs.call_count, 1)
        self.pump()
        self.assertEqual(self.jobs.call_count, 1)
        self.app.clear_links()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'links.txt'
            source.write_text(OTHER, encoding='utf-8')
            with patch('gui.filedialog.askopenfilename', return_value=str(source)):
                self.app.import_file()
        self.assertEqual(self.jobs.call_count, 2)
        self.pump()
        self.assertEqual(self.submitted_urls(), [[URL], [OTHER]])

    def test_text_input_reaches_real_async_information_result_without_a_button_click(self):
        self.jobs_patch.stop()
        def information(source, settings, emit, *, check_cancel=lambda: None):
            check_cancel()
            return {'id': 'ZSaPaCtZ1eo', 'url': source, 'platform': 'youtube',
                    'title': '自动进入队列的测试视频', 'uploader': '作者', 'duration': 19,
                    'description': '', 'thumbnail': None,
                    'qualities': [{'height': 720, 'label': '1280 × 720'}]}
        with patch('gui.preview_video', side_effect=information):
            self.insert(URL)
            self.wait(lambda: any(item.get('preview') for item in self.app.items.values()))
            key = next(iter(self.app.items))
            self.assertEqual(self.app.tree.set(key, 'title'), '自动进入队列的测试视频')
            self.assertEqual(self.app.title_label['text'], '自动进入队列的测试视频')
            self.assertFalse(self.app.running)


if __name__ == '__main__':
    unittest.main()
