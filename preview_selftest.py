"""Exercise only the incremental preview controller in an isolated real GUI.

Metadata is deliberately synthetic. Cover requests, cache writes, background
workers and the GUI controller are real. No video download or account access
occurs, and the original application settings are never loaded by this App.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


def run_preview_selftest(work_dir):
    import tkinter as tk

    import collector
    import gui
    from app_version import APP_VERSION
    from cover_cache import CoverCache
    from PIL import Image
    from site_config import default_config

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    result = {'ok': False, 'version': APP_VERSION, 'frozen': collector.FROZEN,
              'synthetic_metadata': True, 'real_local_http': True,
              'uses_personal_settings': False, 'uses_personal_cookies': False,
              'video_download_started': False}
    urls = {letter: f'https://www.youtube.com/watch?v={letter * 11}' for letter in 'ABCD'}
    identities = {url: letter for letter, url in urls.items()}
    images = {}
    for letter, colour in [('A', '#276db3'), ('B', '#ec9b30'), ('C', '#41a76e')]:
        stream = io.BytesIO()
        Image.new('RGB', (64, 36), colour).save(stream, format='PNG')
        images[letter] = stream.getvalue()

    lock = threading.Lock()
    state = {'http': {}, 'info': {}, 'retry_available': False}
    covers_started, release_covers, release_a = threading.Event(), threading.Event(), threading.Event()
    closing_info_started, release_closing_info = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            route = urlsplit(self.path).path
            with lock:
                state['http'][route] = state['http'].get(route, 0) + 1
                if state['http'].get('/a.png') and state['http'].get('/b.png'):
                    covers_started.set()
                retry_available = state['retry_available']
            if route in ('/a.png', '/b.png'):
                if not release_covers.wait(20):
                    self.send_error(503)
                    return
                if route == '/a.png' and not release_a.wait(20):
                    self.send_error(503)
                    return
                payload = images['A' if route == '/a.png' else 'B']
            elif route == '/retry.png' and retry_available:
                payload = images['C']
            else:
                self.send_error(404)
                return
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server, server_thread, base = None, None, ''
    original_root, original_preview = gui.ROOT, gui.preview_video
    previous_proxy_bypass = {name: os.environ.get(name) for name in ('NO_PROXY', 'no_proxy')}
    root, app = None, None

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    def exists():
        if root is None:
            return False
        try:
            return bool(root.winfo_exists())
        except tk.TclError:
            return False

    def pump_until(predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if exists():
                root.update()
            if predicate():
                return
            time.sleep(0.01)
        raise RuntimeError('解析与封面诊断等待超时。')

    def counters():
        with lock:
            return {'info': dict(state['info']), 'http': dict(state['http'])}

    def key_for(source):
        return next(key for key, row in app.items.items() if row.get('url') == source)

    def select(key):
        app.tree.selection_set(key)
        app.tree.focus(key)
        app.render_selection()
        root.update()

    def synthetic_preview(source, settings, emit=lambda _message: None, **_kwargs):
        letter = identities[source]
        with lock:
            state['info'][letter] = state['info'].get(letter, 0) + 1
        if letter == 'D':
            closing_info_started.set()
            if not release_closing_info.wait(20):
                raise RuntimeError('关闭诊断的合成解析未释放。')
            # The real GUI wrapper checks the cancellation flag at this point.
            emit('合成解析请求已返回。')
        route = '/a.png' if letter == 'A' else '/b.png' if letter == 'B' else '/retry.png'
        return {'id': letter * 11, 'title': 'Synthetic ' + letter, 'uploader': 'Preview self-test',
                'duration': 19, 'platform': 'youtube', 'url': source,
                'thumbnail': base + route, 'description': 'Synthetic metadata; local cover HTTP only.',
                'qualities': [{'height': 720, 'width': 1280, 'label': '1280 × 720'}]}

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='video-collector-preview-', dir=work_dir) as temporary:
        directory = Path(temporary)
        try:
            gui.ROOT, gui.preview_video = directory, synthetic_preview
            os.environ['NO_PROXY'] = os.environ['no_proxy'] = '127.0.0.1,localhost'
            config = default_config()
            config.update(output_directory=str(directory / 'downloads'), completion_notifications=False)
            (directory / 'settings.json').write_text(json.dumps(config), encoding='utf-8')
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            server.daemon_threads = True
            server_thread = threading.Thread(target=server.serve_forever, name='PreviewSelfTestHTTP', daemon=True)
            server_thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            root = tk.Tk()
            root.withdraw()
            app = gui.App(root, cover_cache=CoverCache(directory / 'cover-cache'))
            # Exercise the user's actual flow: editing the upper text box
            # automatically populates the lower queue without a button click.
            app.links.insert('1.0', urls['A'] + '\n' + urls['B'])
            pump_until(lambda: covers_started.is_set()
                       and len(app.items) == 2 and all(row.get('preview') for row in app.items.values()))
            key_a, key_b = key_for(urls['A']), key_for(urls['B'])
            result['input_automatically_populated_queue'] = True
            result['initial_queue_used_manual_button'] = False
            require(not app.running, '封面请求错误占用了下载运行状态。')
            require(str(app.download_button['state']) == 'normal', '信息就绪后下载按钮仍被封面阻塞。')
            require(all(row.get('cover') is None for row in app.items.values()), '阻塞封面测试未建立。')
            result['metadata_ready_before_covers'] = True
            result['download_enabled_before_cover'] = True

            # B completes first while A is still pending, then A completes late.
            select(key_b)
            release_covers.set()
            pump_until(lambda: app.items[key_b].get('cover_state') == '获取成功')
            require(app._cover_bytes == images['B'], '选中视频没有显示其对应封面。')
            release_a.set()
            pump_until(lambda: app.items[key_a].get('cover_state') == '获取成功'
                       and app.preview_scheduler().idle())
            require(app.items[key_a]['cover'] == images['A'] and app.items[key_b]['cover'] == images['B'],
                    '乱序封面结果没有关联到原队列项目。')
            require(app._cover_bytes == images['B'] and app.title_label['text'] == 'Synthetic B',
                    '旧封面结果覆盖了当前选中视频。')
            result['out_of_order_item_binding'] = True
            result['selection_cover_isolation'] = True

            before_selection = counters()
            for key in (key_a, key_b, key_a, key_b):
                select(key)
            require(counters() == before_selection, '重复选择触发了额外解析或封面请求。')
            result['repeated_selection_no_requests'] = True

            # Re-add a deleted item: information comes from memory, image from disk.
            select(key_a)
            app.remove_selected()
            require(key_a not in app.items, '诊断项目未从队列移除。')
            app.start_preview(urls['A'])
            replacement = key_for(urls['A'])
            require(replacement != key_a, '重新添加没有使用独立队列项目 ID。')
            pump_until(lambda: app.items[replacement].get('cover_state') == '获取成功'
                       and app.preview_scheduler().idle())
            require(counters() == before_selection, '删除重加没有复用信息/封面缓存。')
            require(app.items[replacement]['cover'] == images['A'], '磁盘缓存封面不正确。')
            result['information_cache_readd_hit'] = True
            result['disk_cover_cache_readd_hit'] = True

            app.start_preview(urls['C'])
            key_c = key_for(urls['C'])
            pump_until(lambda: app.items[key_c].get('cover_state') == '获取失败'
                       and app.preview_scheduler().idle())
            require(app.items[key_c].get('preview') and app.items[key_c].get('parse_state') != '解析失败',
                    'HTTP 404 封面错误损坏了已成功解析的信息。')
            require(str(app.download_button['state']) == 'normal', '封面失败禁用了信息就绪视频的下载。')
            before_retry = counters()
            with lock:
                state['retry_available'] = True
            select(key_c)
            app.retry_cover_selected()
            pump_until(lambda: app.items[key_c].get('cover_state') == '获取成功'
                       and app.preview_scheduler().idle())
            require(counters()['info'] == before_retry['info'], '独立封面重试重复解析了视频信息。')
            require(counters()['http'].get('/retry.png') == 2, '独立封面重试请求次数不正确。')
            require(app.items[key_c]['cover'] == images['C'], '封面重试结果不正确。')
            result['cover_failure_kept_information'] = True
            result['cover_retry_without_information_request'] = True

            # Close during an in-flight information request; release it afterwards.
            app.start_preview(urls['D'])
            pump_until(lambda: closing_info_started.is_set())
            scheduler = app.preview_scheduler()
            app.close()
            require(exists() and scheduler.workers_alive(), '关闭窗口没有等待在途后台请求。')
            result['close_waited_for_inflight_request'] = True
            release_closing_info.set()
            pump_until(lambda: not exists())
            require(scheduler.join(5) and not scheduler.workers_alive(), '关闭后仍遗留解析/封面线程。')
            result['background_workers_released'] = True
            result['metadata_calls'] = counters()['info']
            result['cover_http_requests'] = counters()['http']
            result['cached_cover_files'] = len(list((directory / 'cover-cache').glob('*.cover')))
            result['seconds'] = round(time.monotonic() - started, 3)
            result['ok'] = True
            return result
        finally:
            release_covers.set()
            release_a.set()
            release_closing_info.set()
            try:
                try:
                    if app is not None and app._preview_scheduler is not None:
                        app._preview_scheduler.shutdown()
                        app._preview_scheduler.join(8)
                    if exists():
                        try:
                            app.close() if app is not None else root.destroy()
                            if exists() and app is not None:
                                app.destroy_window()
                        except tk.TclError:
                            pass
                finally:
                    if server is not None:
                        if server_thread is not None and server_thread.is_alive():
                            server.shutdown()
                        server.server_close()
                    if server_thread is not None and server_thread.ident is not None:
                        server_thread.join(5)
            finally:
                gui.ROOT, gui.preview_video = original_root, original_preview
                for name, old in previous_proxy_bypass.items():
                    if old is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = old
