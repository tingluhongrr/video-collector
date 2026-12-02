"""下载历史与重下入口的用户行为回归，不连接外部站点。"""
import json
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from gui import App
from history_ui import HistoryWindow, locate_history_file, open_history_file
from site_config import default_config, load_config
from test_gui import destroy_root, assert_fully_visible


URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class HistoryGuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.root_dir = self.directory / 'downloads'
        self.root_dir.mkdir()
        self.path = self.directory / 'settings.json'
        for replacement in (patch('gui.ROOT', self.directory), patch('gui.DesktopNotifier')):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(lambda: destroy_root(self.root))
        self.app = App(self.root)
        self.app.output.set(str(self.root_dir))
        self.app.history_roots = lambda: [str(self.root_dir)]

    def seed(self):
        folder = self.root_dir / '2026-10-20' / '中文历史视频 [youtube_BaW_jenozKc]'
        folder.mkdir(parents=True)
        video = folder / '中文历史视频.mp4'
        video.write_bytes(b'original-video')
        missing = self.root_dir / '旧文件' / '已经删除.mp4'
        reports = self.root_dir / 'reports'
        reports.mkdir()
        (reports / 'old.json').write_text(json.dumps({'mode': 'download', 'items': [
            {'status': 'downloaded', 'title': '中文历史视频', 'url': URL, 'video_id': 'BaW_jenozKc',
             'platform': 'youtube', 'files': [str(video)], 'directory': str(folder), 'download_date': '2026-10-20'},
            {'status': 'downloaded', 'title': '已经删除的教程', 'url': 'https://www.douyin.com/video/12345',
             'platform': 'douyin', 'video_id': '12345', 'files': [str(missing)], 'directory': str(missing.parent)}
        ]}), encoding='utf-8')
        return video

    def history(self):
        self.app.show_history()
        dialog = self.app.history_dialog
        deadline = time.monotonic() + 5
        while str(dialog.refresh_button.cget('state')) == 'disabled' and time.monotonic() < deadline:
            self.app.poll()
            self.root.update()
            time.sleep(0.01)
        self.assertEqual(str(dialog.refresh_button.cget('state')), 'normal')
        return dialog

    def test_search_locate_and_missing_record_redownload_without_overwriting(self):
        video = self.seed()
        dialog = self.history()
        self.assertEqual(len(dialog.visible), 2)
        dialog.query.set('中文')
        self.assertEqual(len(dialog.visible), 1)
        dialog.tree.selection_set('0')
        dialog.update_actions()
        self.assertEqual(str(dialog.open_button.cget('state')), 'normal')
        with patch('history_ui.subprocess.Popen') as explorer:
            dialog.locate_button.invoke()
        explorer.assert_called_once_with(['explorer.exe', '/select,' + str(video.resolve())])
        dialog.query.set('已经删除')
        dialog.tree.selection_set('0')
        dialog.update_actions()
        self.assertEqual(str(dialog.open_button.cget('state')), 'disabled')
        self.assertEqual(str(dialog.redownload_button.cget('state')), 'normal')
        with patch.object(self.app, 'start_download_jobs') as start:
            dialog.redownload_button.invoke()
        jobs, settings = start.call_args.args
        self.assertEqual(jobs[0][1]['preview']['url'], 'https://www.douyin.com/video/12345')
        self.assertTrue(settings.download)
        self.assertTrue(settings.force_download)
        self.assertTrue(settings.force_download_id)
        self.assertEqual(video.read_bytes(), b'original-video')

    def test_remembers_typed_path_and_added_history_root_across_restart(self):
        self.app.remember_output()
        other = self.directory / '另一个旧目录'
        self.app.remember_directory(other)
        saved = load_config(self.path)
        self.assertEqual(saved['output_directory'], str(self.root_dir.resolve()))
        self.assertIn(str(other.resolve()), saved['history_directories'])
        destroy_root(self.root)
        with patch('gui.load_config', return_value=saved):
            self.root = tk.Tk()
            self.root.withdraw()
            reopened = App(self.root)
            self.assertEqual(reopened.output.get(), str(self.root_dir.resolve()))
            self.assertIn(str(other.resolve()), reopened.history_roots())

    def test_missing_progress_keeps_manual_redownload_enabled_and_not_counted_success(self):
        self.app.items['0'] = {'preview': {'url': URL, 'qualities': []}}
        self.app.tree.insert('', 'end', iid='0', values=('视频', '就绪'))
        self.app.tree.selection_set('0')
        self.app.show_progress({'stage': 'missing_file', 'index': 1, 'count': 1, 'key': '0',
                                'files': None, 'directory': None, 'hint': '已有下载记录，但原文件未找到'})
        self.assertEqual(self.app.percent.get(), '—')
        self.assertIn('未找到', self.app.file_location.get())
        self.assertEqual(str(self.app.redownload_button.cget('state')), 'normal')
        with patch.object(self.app, 'start_download_jobs') as start:
            self.app.redownload_button.invoke()
        self.assertTrue(start.call_args.args[1].force_download)
        self.assertIn('原文件未找到 1 个', self.app.batch_summary({'missing_file': 1}))

    def test_file_removed_after_search_is_not_opened(self):
        video = self.seed()
        row = {'files': [str(video)], 'directory': str(video.parent)}
        video.unlink()
        with patch('history_ui.os.startfile') as open_file, patch('history_ui.messagebox.showinfo') as info:
            open_history_file(row, self.root)
        open_file.assert_not_called()
        info.assert_called_once()

    def test_history_layout_and_theme_switch(self):
        self.seed()
        dialog = self.history()
        for mode in ('light', 'dark'):
            self.app.theme_mode = mode
            self.app.style()
            dialog.window.geometry('800x500')
            dialog.window.update()
            self.assertEqual(dialog.window.cget('background'), self.app.palette['bg'])
            for button in (dialog.search_entry, dialog.add_button, dialog.refresh_button, dialog.open_button,
                           dialog.locate_button, dialog.copy_button, dialog.redownload_button):
                assert_fully_visible(self, button)


if __name__ == '__main__':
    unittest.main()
