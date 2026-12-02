"""Exercise the frozen downloader against an isolated local HTTP server."""
from __future__ import annotations

import hashlib
import http.server
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def run_packaged_selftest(work_dir):
    """Return verification results; files and server exist only during this call."""
    from collector import find_ffmpeg
    from media_downloader import VideoDownloader
    from media_validation import validate_media

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('FFmpeg 不可用，无法运行安装版下载验证。')
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='video-collector-check-', dir=work_dir) as temporary:
        directory = Path(temporary)
        source = directory / 'source.mp4'
        subprocess.run([str(ffmpeg), '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=blue:s=160x90:r=5:d=0.5',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.5',
                        '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(source)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        # A valid MP4 free box supplies enough data for the default 2 MiB threshold.
        free_size = 3 * 1024 * 1024
        payload = source.read_bytes() + free_size.to_bytes(4, 'big') + b'free' + bytes(free_size - 8)
        expected = hashlib.sha256(payload).hexdigest()
        lock = threading.Lock()
        state = {'active': 0, 'max_active': 0, 'range_requests': 0, 'normal_requests': 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                match = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
                ranged = self.path == '/range.mp4' and bool(match)
                start = int(match[1]) if ranged else 0
                end = min(int(match[2]) if match[2] else len(payload) - 1, len(payload) - 1) if ranged else len(payload) - 1
                transfer = ranged and end > start
                with lock:
                    if transfer:
                        state['active'] += 1
                        state['max_active'] = max(state['max_active'], state['active'])
                        state['range_requests'] += 1
                    if self.path == '/ordinary.mp4' and not match:
                        state['normal_requests'] += 1
                try:
                    self.send_response(206 if ranged else 200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Content-Length', str(end - start + 1))
                    self.send_header('ETag', '"video-collector-selftest-v1"')
                    if ranged:
                        self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                    self.end_headers()
                    for offset in range(start, end + 1, 16384):
                        self.wfile.write(payload[offset:min(offset + 16384, end + 1)])
                        if transfer:
                            time.sleep(0.001)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                finally:
                    if transfer:
                        with lock:
                            state['active'] -= 1

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def download(name, url):
                target = directory / name
                events = []
                params = {'quiet': True, 'no_warnings': True, 'noprogress': True,
                          'cachedir': False, 'continuedl': True, 'retries': 2,
                          'socket_timeout': 10, 'proxy': '', 'collector_segmented': True,
                          'collector_segment_workers': 4, 'progress_hooks': [lambda e: events.append(dict(e))]}
                info = {'url': url, 'protocol': 'http', 'ext': 'mp4', 'format_id': 'selftest'}
                with VideoDownloader(params) as downloader:
                    success, _ = downloader.dl(str(target), info)
                if not success or not target.is_file():
                    raise RuntimeError('下载未生成目标文件。')
                if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                    raise RuntimeError('下载结果与本地源文件 SHA-256 不一致。')
                validate_media(target, ffmpeg)
                return events

            base = f'http://127.0.0.1:{server.server_port}'
            events = download('parallel.mp4', base + '/range.mp4')
            segment_events = [e for e in events if e.get('collector_transfer_mode') == 'segmented']
            if state['max_active'] < 2 or state['range_requests'] < 4:
                raise RuntimeError('未观察到至少两个并发的分段请求。')
            if not segment_events or not any(len(e.get('collector_segments', [])) == 4 for e in segment_events):
                raise RuntimeError('未收到四段下载进度。')
            completed = segment_events[-1].get('collector_segments', [])
            if len(completed) != 4 or any(p.get('downloaded') != p.get('total') for p in completed):
                raise RuntimeError('分段进度未显示四段全部完成。')
            fallback_events = download('ordinary.mp4', base + '/ordinary.mp4')
            if not state['normal_requests'] or not any(e.get('collector_transfer_mode') == 'ordinary' for e in fallback_events):
                raise RuntimeError('不支持 Range 时未能回退到普通下载。')
            return {'ok': True, 'parallel_segments': 4, 'max_concurrent_requests': state['max_active'],
                    'range_requests': state['range_requests'], 'bytes': len(payload),
                    'sha256': expected, 'media_decode': 'ok', 'ordinary_fallback': 'ok'}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
