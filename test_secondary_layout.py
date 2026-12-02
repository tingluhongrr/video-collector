"""设置侧栏导航的行为回归；使用隔离配置，不读取个人 Cookie。"""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace

from settings_ui import SiteSettings
from site_config import default_config, load_config
from test_gui import assert_fully_visible, destroy_root
from ui_theme import apply_theme, get_palette


class SettingsNavigationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.root = tk.Tk()
        self.root.attributes('-alpha', 0)
        self.addCleanup(lambda: destroy_root(self.root))
        apply_theme(self.root, 'dark')
        self.app = SimpleNamespace(root=self.root, palette=get_palette('dark'), theme_mode='dark',
                                   config=default_config(), status=tk.StringVar(master=self.root))
        self.root.update()
        self.dialog = SiteSettings(self.app, self.directory)
        self.dialog.dialog.attributes('-alpha', 0)
        self.addCleanup(lambda: self.dialog.close() if not self.dialog._closed else None)

    def test_navigation_keeps_unsaved_fields_and_cancel_does_not_write(self):
        dialog = self.dialog
        self.assertEqual(list(dialog.category_buttons), ['下载设置', '哔哩哔哩', 'YouTube', '抖音', '组件更新'])
        dialog.vars['youtube']['proxy'].set('http://127.0.0.1:7890')
        dialog.vars['douyin']['cookies'].set('cookies/douyin.cookies.txt')
        dialog.segment_workers.set('12')
        for name, button in dialog.category_buttons.items():
            button.invoke()
            self.root.update()
            self.assertEqual(dialog.tabs.select(), str(dialog.category_pages[name]))
            self.assertEqual(str(button.cget('style')), 'Settings.SelectedNav.TButton')
        self.assertFalse(dialog.select_category('不存在的分类'))
        self.assertEqual(dialog.vars['youtube']['proxy'].get(), 'http://127.0.0.1:7890')
        self.assertEqual(dialog.vars['douyin']['cookies'].get(), 'cookies/douyin.cookies.txt')
        self.assertEqual(dialog.segment_workers.get(), '12')
        dialog.close()
        self.assertFalse((self.directory / 'settings.json').exists())

    def test_direct_category_route_and_theme_keep_config_save_compatible(self):
        dialog = self.dialog
        self.assertTrue(dialog.select_category('组件更新'))
        dialog.update_proxy.set('http://127.0.0.1:7891')
        dialog.segment_workers.set('16')
        dialog.vars['bilibili']['cookies'].set('cookies/bilibili.cookies.txt')
        self.app.theme_mode = 'light'
        self.app.palette = get_palette('light')
        apply_theme(self.root, 'light')
        dialog.apply_theme()
        self.assertEqual(dialog.tabs.select(), str(dialog.category_pages['组件更新']))
        dialog.save()
        config = load_config(self.directory / 'settings.json')
        self.assertEqual(config['segment_workers'], 16)
        self.assertEqual(config['update_proxy'], 'http://127.0.0.1:7891')
        self.assertEqual(config['sites']['bilibili']['cookies'], 'cookies/bilibili.cookies.txt')

    def test_navigation_and_fixed_save_actions_fit_minimum_window(self):
        dialog = self.dialog
        dialog.dialog.geometry('730x500')
        self.root.update()
        for button in [*dialog.category_buttons.values(), dialog.save_button, dialog.cancel_button]:
            assert_fully_visible(self, button)
        for title in dialog.category_pages:
            dialog.select_category(title)
            self.root.update()
            canvas, _ = dialog._scroll_views[dialog.tabs.select()]
            self.assertGreater(canvas.winfo_height(), 30)
            self.assertGreater(canvas.winfo_width(), 100)

    def test_youtube_refresh_choice_survives_save_and_reload(self):
        dialog = self.dialog
        dialog.select_category('YouTube')
        values = dialog.vars['youtube']
        self.assertFalse(values['cookie_auto_refresh'].get())
        self.assertEqual(values['cookie_browser'].get(), 'Chrome')
        values['cookie_auto_refresh'].set(True)
        values['browser_profile'].set('Profile 2')
        dialog.save()
        cfg = load_config(self.directory / 'settings.json')
        profile = cfg['sites']['youtube']
        self.assertTrue(profile['cookie_auto_refresh'])
        self.assertEqual(profile['cookie_browser'], 'chrome')
        self.assertEqual(profile['browser_profile'], 'Profile 2')
        self.assertEqual(Path(profile['cookies']), self.directory / 'cookies/youtube.cookies.txt')
        self.assertFalse(Path(profile['cookies']).exists(), 'Saving preferences must not read the browser')

    def test_disabling_cookie_also_disables_automatic_browser_read(self):
        values = self.dialog.vars['youtube']
        values['cookie_auto_refresh'].set(True)
        values['cookies'].set('old.txt')
        self.dialog.disable_cookies('youtube')
        self.dialog.save()
        profile = load_config(self.directory / 'settings.json')['sites']['youtube']
        self.assertFalse(profile['cookie_auto_refresh'])
        self.assertEqual(profile['cookies'], '')


if __name__ == '__main__':
    unittest.main()
