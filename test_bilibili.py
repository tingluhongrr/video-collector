"""B站同画质 CDN 选择、断连切换和断点续传检查。"""
import copy
import hashlib
import http.server
import re
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import collector as c
from bilibili_extractor import BiliBiliIE
from media_downloader import VideoDownloader
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


class BilibiliTests(unittest.TestCase):
    def setUp(self):
        self.downloader = VideoDownloader({'quiet': True, 'no_warnings': True, 'cachedir': False, 'retries': 3})
        self.addCleanup(self.downloader.close)
        self.ie = self.downloader.get_info_extractor('BiliBili')
        self.primary = 'https://cn-node.bilivideo.com/video-30080.m4s?test=1'
        self.backup = 'https://upos-sz-node.bilivideo.com/video-30080.m4s?test=1'
        self.data = {'support_formats': [{'quality': 80, 'new_description': '1080P'}],
                     'dash': {'video': [{'id': 80, 'width': 1920, 'height': 1080,
                                         'mimeType': 'video/mp4', 'codecs': 'avc1',
                                         'baseUrl': self.primary,
                                         'backupUrl': [self.backup, self.backup,
                                                       self.backup.replace('https:', 'http:')]}]}}

    def test_formats_prefer_upos_and_keep_same_quality_backups(self):
        fmt = self.ie.extract_formats(self.data)[0]
        self.assertIs(type(self.ie), BiliBiliIE)
        self.assertEqual(fmt['url'], self.backup)
        self.assertEqual(fmt['_collector_backup_urls'], [self.primary])
        self.assertEqual((fmt['height'], fmt['quality'], fmt['format_id']), (1080, 80, '30080'))

    def test_format_without_backups_is_unchanged(self):
        del self.data['dash']['video'][0]['backupUrl']
        fmt = self.ie.extract_formats(self.data)[0]
        self.assertEqual(fmt['url'], self.primary)
        self.assertNotIn('_collector_backup_urls', fmt)

    def test_ssl_failure_switches_node_and_restores_retry_setting(self):
        attempts = []

        def download(name, info, **kwargs):
            attempts.append((info['url'], self.downloader.params['retries'], info['height']))
            if info['url'] == self.primary:
                raise DownloadError('[download] Got error: [SSL: UNEXPECTED_EOF_WHILE_READING]')
            return True, True

        info = {'url': self.primary, '_collector_backup_urls': [self.backup], 'height': 1080}
        with patch.object(YoutubeDL, 'dl', side_effect=download):
            self.assertEqual(self.downloader.dl('test.mp4', info), (True, True))
        self.assertEqual(attempts, [(self.primary, 0, 1080), (self.backup, 3, 1080)])
        self.assertEqual(self.downloader.params['retries'], 3)
        self.assertEqual(info['url'], self.primary)
        self.assertFalse(self.downloader.params.get('nocheckcertificate', False))

    def test_disk_errors_are_not_retried_on_other_nodes(self):
        info = {'url': self.primary, '_collector_backup_urls': [self.backup]}
        with patch.object(YoutubeDL, 'dl', side_effect=DownloadError('unable to write data: Permission denied')) as download:
            with self.assertRaisesRegex(DownloadError, 'Permission denied'):
                self.downloader.dl('test.mp4', info)
        self.assertEqual(download.call_count, 1)
        self.assertEqual(self.downloader.params['retries'], 3)

    def test_partial_download_resumes_on_backup_and_records_archive(self):
        with tempfile.TemporaryDirectory(prefix='bili-resume-') as temporary:
            output = Path(temporary)
            source = output / 'source.mp4'
            ffmpeg = c.find_ffmpeg()
            subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                            'color=c=blue:s=160x90:d=0.2', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=0.2', '-c:v', 'libx264', '-c:a', 'aac',
                            '-shortest', str(source)], check=True)
            # 合法 MP4 free box，确保下载中断前已经写入部分文件。
            payload = source.read_bytes() + (65544).to_bytes(4, 'big') + b'free' + bytes(65536)
            requests = []

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    match = re.match(r'bytes=(\d+)-', self.headers.get('Range', ''))
                    offset = int(match[1]) if match else 0
                    requests.append((self.path, offset))
                    self.send_response(206 if offset else 200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Content-Length', str(len(payload) - offset))
                    if offset:
                        self.send_header('Content-Range', f'bytes {offset}-{len(payload) - 1}/{len(payload)}')
                    self.end_headers()
                    if self.path == '/primary.mp4':
                        self.wfile.write(payload[offset:offset + 16384])
                        self.wfile.flush()
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.close_connection = True
                    else:
                        self.wfile.write(payload[offset:])

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            info = {'id': 'fallback-test', 'title': 'B站节点切换', 'extractor_key': 'BiliBili',
                    'extractor': 'bilibili', 'formats': [{
                        'format_id': 'test', 'url': base + '/primary.mp4',
                        '_collector_backup_urls': [base + '/backup.mp4'],
                        'ext': 'mp4', 'height': 90, 'vcodec': 'avc1', 'acodec': 'aac'}]}
            logs = []
            try:
                with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)):
                    report = c.collect('https://www.bilibili.com/video/BV1RgJL6JEtd?p=1',
                                       c.Settings(output=output, download=True, interval=0), emit=logs.append)
                self.assertEqual(report['counts'], {'downloaded': 1}, report)
                downloaded = Path(report['items'][0]['files'][0]).read_bytes()
                self.assertEqual(hashlib.sha256(downloaded).digest(), hashlib.sha256(payload).digest())
                self.assertTrue(any(path == '/backup.mp4' and offset > 0 for path, offset in requests), requests)
                self.assertTrue(any('切换备用节点' in message for message in logs), logs)
                self.assertIn('bilibili fallback-test', (output / 'archive.txt').read_text())
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_ssl_error_hint_describes_connection_instead_of_cookies(self):
        hint = c.error_hint('[Douyin] [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol')
        self.assertIn('HTTPS', hint)
        self.assertNotIn('Cookie', hint)


if __name__ == '__main__':
    unittest.main()
