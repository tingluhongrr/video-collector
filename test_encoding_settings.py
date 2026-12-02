"""Editing profile preferences use the existing isolated settings file workflow."""
import copy
import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from settings_ui import SiteSettings, OUTPUT_PROFILE_LABELS, HARDWARE_ENCODING_LABELS
from site_config import default_config, load_config, save_config
from test_gui import destroy_root, make_test_app, assert_fully_visible
from ui_theme import apply_theme, get_palette


class EncodingConfigTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'settings.json'

    def test_missing_legacy_and_invalid_profiles_use_editing_auto_without_changing_sites(self):
        expected = default_config()
        self.assertEqual((expected['output_profile'], expected['hardware_encoding']), ('editing', 'auto'))
        expected['sites']['youtube']['cookies'] = 'cookies/youtube.cookies.txt'
        expected['sites']['youtube']['proxy'] = 'http://127.0.0.1:7890'
        for values in ({}, {'output_profile': 'av1', 'hardware_encoding': 'cuda'},
                       {'output_profile': None, 'hardware_encoding': False},
                       {'output_profile': [], 'hardware_encoding': {}}):
            with self.subTest(values=values):
                saved = {'sites': expected['sites'], 'theme': 'dark', 'segment_workers': 8, **values}
                self.path.write_text(json.dumps(saved), encoding='utf-8')
                before = self.path.read_bytes()
                actual = load_config(self.path)
                self.assertEqual((actual['output_profile'], actual['hardware_encoding']), ('editing', 'auto'))
                self.assertEqual(actual['sites'], expected['sites'])
                self.assertEqual(actual['theme'], 'dark')
                self.assertEqual(actual['segment_workers'], 8)
                self.assertEqual(self.path.read_bytes(), before)

    def test_explicit_original_cpu_survives_save_load(self):
        config = default_config()
        config.update(output_profile='original', hardware_encoding='cpu')
        save_config(self.path, config)
        self.assertEqual(load_config(self.path), config)


class EncodingSettingsWindowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.root = tk.Tk()
        self.root.attributes('-alpha', 0)
        self.addCleanup(lambda: destroy_root(self.root))
        apply_theme(self.root, 'dark')
        config = default_config()
        config.update(theme='dark', completion_notifications=False,
                      output_directory=str(self.directory / 'downloads'),
                      history_directories=[str(self.directory / 'old')],
                      update_proxy='http://127.0.0.1:7891', segment_workers=12)
        config['sites']['youtube'].update(cookies='cookies/youtube.cookies.txt', proxy='http://127.0.0.1:7890')
        self.app = SimpleNamespace(root=self.root, palette=get_palette('dark'), theme_mode='dark',
                                   config=config, status=tk.StringVar(master=self.root))
        self.root.update()
        self.dialog = SiteSettings(self.app, self.directory)
        self.dialog.dialog.attributes('-alpha', 0)
        self.addCleanup(lambda: self.dialog.close() if not self.dialog._closed else None)

    def test_saved_codes_preserve_all_existing_preferences_and_cookie_files(self):
        cookie = self.directory / 'cookies/youtube.cookies.txt'
        cookie.parent.mkdir()
        cookie.write_bytes(b'private-cookie-fixture')
        before = copy.deepcopy(self.app.config)
        self.dialog.output_profile.set(OUTPUT_PROFILE_LABELS['original'])
        self.dialog.hardware_encoding.set(HARDWARE_ENCODING_LABELS['cpu'])
        self.assertEqual(str(self.dialog.hardware_encoding_combo['state']), 'disabled')
        self.dialog.save_button.invoke()
        saved = load_config(self.directory / 'settings.json')
        self.assertEqual(saved, {**before, 'output_profile': 'original', 'hardware_encoding': 'cpu'})
        self.assertEqual(cookie.read_bytes(), b'private-cookie-fixture')

    def test_cancel_and_navigation_keep_unsaved_choices_without_writing(self):
        dialog = self.dialog
        dialog.hardware_encoding.set(HARDWARE_ENCODING_LABELS['cpu'])
        dialog.output_profile.set(OUTPUT_PROFILE_LABELS['original'])
        for category in dialog.category_pages:
            dialog.select_category(category)
            self.root.update_idletasks()
        dialog.output_profile.set(OUTPUT_PROFILE_LABELS['editing'])
        self.assertEqual(str(dialog.hardware_encoding_combo['state']), 'readonly')
        self.assertEqual(dialog.hardware_encoding.get(), HARDWARE_ENCODING_LABELS['cpu'])
        dialog.cancel_button.invoke()
        self.assertFalse((self.directory / 'settings.json').exists())
        self.assertEqual(self.app.config['hardware_encoding'], 'auto')

    def test_invalid_programmatic_choice_does_not_write_configuration(self):
        self.dialog.output_profile.set('unsupported-profile')
        with patch('settings_ui.messagebox.showerror') as error:
            self.dialog.save_button.invoke()
        error.assert_called_once()
        self.assertFalse((self.directory / 'settings.json').exists())
        self.assertFalse(self.dialog._closed)

    def test_new_controls_are_reachable_in_scroll_area_and_footer_stays_visible(self):
        self.dialog.dialog.geometry('730x500')
        self.dialog.select_category('下载设置')
        self.root.update()
        for button in (self.dialog.save_button, self.dialog.cancel_button):
            assert_fully_visible(self, button)
        canvas, content = self.dialog._scroll_views[self.dialog.tabs.select()]
        canvas.yview_moveto(0)
        self.root.update()
        self.assertTrue(self.dialog.output_profile_combo.winfo_ismapped())
        canvas.yview_moveto(1)
        self.root.update()
        self.assertEqual(canvas.yview()[1], 1.0)


class EncodingPreferencePropagationTests(unittest.TestCase):
    def test_gui_uses_editing_auto_for_legacy_config_and_propagates_explicit_choices(self):
        root = tk.Tk()
        root.withdraw()
        try:
            app = make_test_app(root)
            app.config.pop('output_profile')
            app.config.pop('hardware_encoding')
            defaults = app.settings()
            self.assertEqual((defaults.output_profile, defaults.hardware_encoding), ('editing', 'auto'))
            app.config.update(output_profile='original', hardware_encoding='cpu')
            explicit = app.settings()
            self.assertEqual((explicit.output_profile, explicit.hardware_encoding), ('original', 'cpu'))
            explicit.site_profiles['youtube']['proxy'] = 'changed'
            self.assertEqual(app.config['sites']['youtube']['proxy'], '')
        finally:
            destroy_root(root)


if __name__ == '__main__':
    unittest.main()
