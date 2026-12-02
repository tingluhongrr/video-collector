"""Public desktop version labels must match the Windows release version."""
import tkinter as tk
from tkinter import ttk
import unittest

from app_version import APP_VERSION
from test_gui import make_test_app, destroy_root


class ReleaseVersionTests(unittest.TestCase):
    def test_title_and_about_use_same_final_version_without_prerelease_marker(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(lambda: destroy_root(root))
        app = make_test_app(root)
        self.assertIn('v' + APP_VERSION, root.title())
        app.show_about()
        app.about_window.withdraw()
        texts = []
        pending = [app.about_window]
        while pending:
            widget = pending.pop()
            if isinstance(widget, ttk.Label):
                texts.append(str(widget['text']))
            pending.extend(widget.winfo_children())
        self.assertIn('视频采集器 v' + APP_VERSION, texts)
        for marker in ('测试版', 'Beta', 'beta'):
            self.assertNotIn(marker, root.title() + '\n'.join(texts))
        app.about_window.destroy()


if __name__ == '__main__':
    unittest.main()
