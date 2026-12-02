"""日志筛选、导出和主题切换的本机界面回归，无网络。"""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from log_ui import LogWindow
from ui_theme import apply_theme, get_palette


class LogWindowTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        apply_theme(self.root, 'dark')
        self.original = ['解析视频完成', 'WARNING: 节点回退后重试', '下载失败：连接中断\n请查看网络设置']
        self.app = SimpleNamespace(root=self.root, logs=list(self.original), palette=get_palette('dark'))
        self.dialog = LogWindow(self.app)
        self.dialog.window.withdraw()

    def test_search_and_level_filter_leave_source_and_live_messages_intact(self):
        self.dialog.query.set('连接')
        self.assertEqual(self.dialog.text.get('1.0', 'end-1c'), self.original[2])
        self.dialog.level.set('警告')
        self.assertEqual(self.dialog.text.get('1.0', 'end-1c'), '')
        self.dialog.query.set('')
        self.assertEqual(self.dialog.text.get('1.0', 'end-1c'), self.original[1])
        self.assertEqual(self.app.logs, self.original)
        self.app.logs.append('WARNING: 新的任务警告')
        self.dialog.refresh()
        self.assertIn('新的任务警告', self.dialog.text.get('1.0', 'end-1c'))

    def test_export_preserves_complete_source_despite_filter_and_clear_is_explicit(self):
        self.dialog.query.set('失败')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '中文日志.txt'
            with patch('log_ui.filedialog.asksaveasfilename', return_value=str(path)), \
                    patch('log_ui.messagebox.showerror') as show_error:
                self.dialog.export_button.invoke()
            show_error.assert_not_called()
            self.assertEqual(path.read_text(encoding='utf-8-sig'), '\n'.join(self.original))
        self.dialog.clear_button.invoke()
        self.assertEqual(self.app.logs, [])
        self.assertEqual(self.dialog.text.get('1.0', 'end-1c'), '')

    def test_theme_switch_preserves_text_selection_and_error_severity(self):
        before = self.dialog.text.get('1.0', 'end-1c')
        self.dialog.text.tag_add('sel', '1.0', '1.2')
        apply_theme(self.root, 'light')
        self.app.palette = get_palette('light')
        self.dialog.apply_theme()
        self.assertEqual(self.dialog.text.get('1.0', 'end-1c'), before)
        self.assertEqual(self.dialog.text.cget('background'), self.app.palette['log_bg'])
        self.assertEqual(self.dialog.text.tag_cget('error', 'foreground'), self.app.palette['red'])
        self.assertEqual(tuple(map(str, self.dialog.text.tag_ranges('sel'))), ('1.0', '1.2'))
        self.assertTrue(self.dialog.text.tag_ranges('error'))


if __name__ == '__main__':
    unittest.main()
