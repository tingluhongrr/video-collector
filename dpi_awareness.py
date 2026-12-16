"""Initialize Windows DPI awareness before Tk and keep its point scale in sync."""
import ctypes
import sys
from functools import cache


@cache
def prepare_windows_dpi():
    if sys.platform != 'win32' or getattr(sys, 'frozen', False):
        return
    user = ctypes.WinDLL('user32', use_last_error=True)
    try:
        set_context = user.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_int
        for context in (-4, -3):
            ctypes.set_last_error(0)
            if set_context(context) or ctypes.get_last_error() == 5:
                return
    except AttributeError:
        pass
    try:
        if ctypes.WinDLL('shcore').SetProcessDpiAwareness(2) in (0, -2147024891):
            return
    except (AttributeError, OSError):
        pass
    user.SetProcessDPIAware()


def window_dpi(root):
    try:
        get_dpi = ctypes.windll.user32.GetDpiForWindow
    except AttributeError:
        return None
    get_dpi.argtypes = [ctypes.c_void_p]
    get_dpi.restype = ctypes.c_uint
    return get_dpi(root.winfo_id()) or None


def per_monitor_v2(root):
    try:
        user = ctypes.windll.user32
        get_context = user.GetWindowDpiAwarenessContext
        contexts_equal = user.AreDpiAwarenessContextsEqual
    except AttributeError:
        return None
    get_context.argtypes = [ctypes.c_void_p]
    get_context.restype = ctypes.c_void_p
    contexts_equal.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    contexts_equal.restype = ctypes.c_int
    return bool(contexts_equal(get_context(root.winfo_id()), -4))


def create_root():
    prepare_windows_dpi()
    import tkinter as tk

    root = tk.Tk()
    if sys.platform == 'win32':
        current_dpi = None

        def sync(event=None):
            nonlocal current_dpi
            if event is not None and event.widget is not root:
                return
            dpi = window_dpi(root)
            if dpi and dpi != current_dpi:
                root.tk.call('tk', 'scaling', dpi / 72)
                previous_dpi, current_dpi = current_dpi, dpi
                if previous_dpi is not None:
                    root.event_generate('<<VideoCollectorDpiChanged>>', when='tail')

        sync()
        root.bind('<Configure>', sync, add='+')
    return root
