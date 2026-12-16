import ctypes
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

import dpi_awareness


@unittest.skipUnless(sys.platform == 'win32', 'Windows DPI')
class WindowsDpiTests(unittest.TestCase):
    def test_dpi_preparation_is_idempotent_and_frozen_uses_manifest(self):
        dpi_awareness.prepare_windows_dpi.cache_clear()
        try:
            with patch.object(sys, 'frozen', True, create=True), patch.object(ctypes, 'WinDLL') as load:
                dpi_awareness.prepare_windows_dpi()
                dpi_awareness.prepare_windows_dpi()
                load.assert_not_called()
        finally:
            dpi_awareness.prepare_windows_dpi.cache_clear()

    def test_scale_is_set_at_start_and_updated_when_window_dpi_changes(self):
        native_root = tk.Tk()
        original_scale = float(native_root.tk.call('tk', 'scaling'))
        with patch.object(tk, 'Tk', return_value=native_root), patch.object(dpi_awareness, 'prepare_windows_dpi') as prepare, patch.object(
                dpi_awareness, 'window_dpi', return_value=120) as get_dpi:
            root = dpi_awareness.create_root()
            try:
                prepare.assert_called_once()
                root.update()
                self.assertAlmostEqual(float(root.tk.call('tk', 'scaling')), 120 / 72, delta=.03)
                events = []
                root.bind('<<VideoCollectorDpiChanged>>', lambda _: events.append(True))
                get_dpi.return_value = 192
                root.event_generate('<Configure>')
                root.update()
                self.assertAlmostEqual(float(root.tk.call('tk', 'scaling')), 192 / 72, delta=.03)
                self.assertEqual(events, [True])
            finally:
                root.tk.call('tk', 'scaling', original_scale)
                root.destroy()
