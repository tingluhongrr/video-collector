"""Frozen auth/settings diagnostic using synthetic cookies, never real accounts."""
from __future__ import annotations

import copy
import http.cookiejar
from pathlib import Path


def run_auth_selftest(work_dir):
    import tkinter as tk
    from yt_dlp import YoutubeDL
    from yt_dlp.cookies import YoutubeDLCookieJar
    from yt_dlp.utils import DownloadError
    import collector
    import gui
    import youtube_auth
    from app_version import APP_VERSION
    from cookie_validation import safe_cookie_jar, save_cookie_jar
    from cover_cache import CoverCache
    from settings_ui import SiteSettings
    from site_config import load_config

    directory = Path(work_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    result = {'ok': False, 'version': APP_VERSION, 'frozen': collector.FROZEN,
              'synthetic_cookies': True, 'browser_read_simulated': True,
              'personal_browser_access': False, 'network_requests': False}
    source = 'https://www.youtube.com/watch?v=ZSaPaCtZ1eo'
    info = {'id': 'ZSaPaCtZ1eo', 'title': 'Cookie refresh diagnostic', 'uploader': 'Diagnostic', 'duration': 1,
            'extractor_key': 'Youtube', 'formats': [{'format_id': 'test', 'height': 360, 'width': 640}]}
    def jar(value):
        selected = YoutubeDLCookieJar()
        selected.set_cookie(http.cookiejar.Cookie(0, 'SAPISID', value, None, False, '.youtube.com', True, True,
                                                 '/', True, True, None, True, None, None, {}, False))
        return selected
    calls = {'extract': 0, 'browser': 0, 'values': []}
    def browser(*args, **kwargs):
        calls['browser'] += 1
        if args[:2] != ('chrome', 'youtube'):
            raise RuntimeError('Unexpected browser target')
        return jar('synthetic-new')
    def extract(ydl, url, *args, **kwargs):
        if url != source:
            raise RuntimeError('Unexpected diagnostic URL')
        calls['extract'] += 1
        value = next(iter(ydl.cookiejar)).value
        calls['values'].append(value)
        if value != 'synthetic-new':
            raise DownloadError("Sign in to confirm you're not a bot")
        return copy.deepcopy(info)

    old_root, old_extract, old_browser = gui.ROOT, YoutubeDL.extract_info, youtube_auth.browser_cookie_jar
    root, app, dialog = None, None, None
    try:
        gui.ROOT = directory
        YoutubeDL.extract_info = extract
        youtube_auth.browser_cookie_jar = browser
        root = tk.Tk()
        root.withdraw()
        app = gui.App(root, cover_cache=CoverCache(directory / 'covers'))
        dialog = SiteSettings(app, directory)
        dialog.dialog.withdraw()
        values = dialog.vars['youtube']
        if values['cookie_auto_refresh'].get():
            raise RuntimeError('Legacy settings enabled browser access')
        values['cookie_auto_refresh'].set(True)
        values['cookie_browser'].set('Chrome')
        values['browser_profile'].set('Profile 2')
        dialog.save()
        config = load_config(directory / 'settings.json')
        profile = config['sites']['youtube']
        cookie_path = Path(profile['cookies'])
        cookie_path.parent.mkdir(parents=True, exist_ok=True)
        save_cookie_jar(jar('synthetic-old'), cookie_path)
        settings = collector.Settings(output=directory / 'output', site_profiles=config['sites'])
        preview = collector.preview_video(source, settings)
        if preview['title'] != info['title'] or calls['extract'] != 2 or calls['browser'] != 1:
            raise RuntimeError('Auth recovery did not complete exactly once')
        result['settings_roundtrip'] = profile['browser_profile'] == 'Profile 2'
        result['preview_refreshed_once'] = True
        before = cookie_path.read_bytes()
        report = collector.collect(source, settings, emit=lambda _: None)
        result['next_task_reused_refreshed_cookie'] = (calls['extract'] == 3 and calls['browser'] == 1
                                                       and report['counts'] == {'metadata_saved': 1})
        result['cookie_not_rewritten_by_tasks'] = cookie_path.read_bytes() == before
        result['refresh_persisted'] = next(iter(safe_cookie_jar(cookie_path))).value == 'synthetic-new'
        result['error_classes_separate'] = ('网络和代理' in collector.error_hint('HTTP Error 403')
                                             and '降低频率' in collector.error_hint('HTTP Error 429'))
        result['browser_reads'] = calls['browser']
        result['extractions'] = calls['extract']
        result['ok'] = all(result[key] for key in ('settings_roundtrip', 'preview_refreshed_once',
            'next_task_reused_refreshed_cookie', 'cookie_not_rewritten_by_tasks', 'refresh_persisted', 'error_classes_separate'))
        return result
    finally:
        gui.ROOT, YoutubeDL.extract_info, youtube_auth.browser_cookie_jar = old_root, old_extract, old_browser
        if dialog is not None and not dialog._closed:
            dialog.close()
        if app is not None:
            app._closing = True
            app.cancel_auto_parse_timer()
            if app._poll_job is not None:
                root.after_cancel(app._poll_job)
        if root is not None:
            root.destroy()
