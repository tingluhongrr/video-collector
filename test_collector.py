import copy
import contextlib
import functools
import http.server
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import collector as c
from yt_dlp import YoutubeDL

YT = 'https://www.youtube.com/watch?v=BaW_jenozKc'
BILI = 'https://www.bilibili.com/video/BV13x41117TL?p=2'


class InputTests(unittest.TestCase):
    def test_youtube_removes_playlist(self):
        self.assertEqual(c.normalize_url(YT + '&list=PL123&index=4'), YT)

    def test_short_and_mobile(self):
        for url in ['https://youtu.be/BaW_jenozKc?t=10',
                    'https://m.youtube.com/shorts/BaW_jenozKc']:
            self.assertEqual(c.normalize_url(url), YT)

    def test_bili_parts_are_distinct(self):
        urls, errors = c.parse_inputs(BILI + '\n' + BILI.replace('p=2', 'p=1'))
        self.assertEqual(len(urls), 2)
        self.assertFalse(errors)

    def test_bv_and_dedupe(self):
        urls, _ = c.parse_inputs('BV13x41117TL\nhttps://www.bilibili.com/video/BV13x41117TL')
        self.assertEqual(urls, [BILI.replace('p=2', 'p=1')])

    def test_share_text(self):
        urls, errors = c.parse_inputs('7.82 分享一个视频 https://v.douyin.com/AbC123/ 复制打开抖音')
        self.assertEqual(urls, ['https://v.douyin.com/AbC123/'])
        self.assertFalse(errors)

    def test_douyin_modal_and_mobile(self):
        for url in ['https://www.douyin.com/?modal_id=123456',
                    'https://www.iesdouyin.com/share/video/123456/']:
            self.assertEqual(c.normalize_url(url), 'https://www.douyin.com/video/123456')

    def test_rejects_non_video_and_wrong_hosts(self):
        for url in ['https://www.youtube.com/@someone', 'https://www.douyin.com/user/123',
                    'https://www.youtube.com/playlist?list=abc',
                    'https://www.youtube.com.evil.test/watch?v=BaW_jenozKc',
                    'https://user:password@www.youtube.com/watch?v=BaW_jenozKc',
                    'file:///video.mp4', BILI.replace('p=2', 'p=0')]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                c.normalize_url(url)

    def test_invalid_rows_reported(self):
        urls, errors = c.parse_inputs('# comment\nnot a link\n' + YT)
        self.assertEqual(len(urls), 1)
        self.assertEqual(len(errors), 1)


class OutputDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

    def test_windows_default_uses_redirected_downloads_folder(self):
        redirected = self.home / '重定向的下载目录'
        with patch('path_manager._known_folder', return_value=redirected):
            defaults = c.default_paths()
        self.assertEqual(defaults.video_dir, redirected / 'Videos')
        self.assertEqual(defaults.data_dir, redirected / 'VideoCollector_Data')
        self.assertFalse(redirected.exists())

    def test_default_falls_back_to_home_downloads(self):
        with patch.object(Path, 'home', return_value=self.home), \
                patch('path_manager._known_folder', side_effect=OSError):
            defaults = c.default_paths()
        self.assertEqual(defaults.video_dir, self.home / 'Downloads' / 'Videos')
        self.assertEqual(defaults.data_dir, self.home / 'Downloads' / 'VideoCollector_Data')

    def test_settings_default_matches_current_platform(self):
        self.assertEqual(c.Settings().output, c.default_paths().video_dir)

    def test_cli_uses_selected_video_and_data_roots_and_central_log(self):
        defaults = c.default_paths(self.home)
        video = self.home / '自定义视频目录'
        data = self.home / '自定义数据目录'
        info = {'id': 'test', 'title': '测试标题', 'extractor_key': 'Youtube', 'extractor': 'youtube', 'formats': []}
        with patch.object(c, 'load_paths', return_value=defaults), \
                patch.object(YoutubeDL, 'extract_info', return_value=info), \
                contextlib.redirect_stdout(io.StringIO()):
            cases = ((['--output', str(video), '--data-directory', str(data)], video, data),
                     ([], defaults.video_dir, defaults.data_dir))
            for args, media_root, data_root in cases:
                with self.subTest(media_root=media_root), patch.object(sys, 'argv', ['collector.py', YT, *args]):
                    self.assertFalse(media_root.exists())
                    self.assertEqual(c.main(persist_log=True), 0)
                    self.assertEqual(list(media_root.iterdir()), [])
                    self.assertEqual(len(list(data_root.glob('reports/*.json'))), 1)
                    self.assertEqual(len(list(data_root.glob('metadata/*.json'))), 1)
                    self.assertTrue((data_root / 'logs' / 'cli.log').is_file())


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name)
        self.info = {'id': 'test', 'title': '中文标题', 'extractor_key': 'Youtube',
                     'extractor': 'youtube', 'formats': [], 'http_headers': {'Cookie': 'secret'}}

    def run_collect(self, result=None, **kwargs):
        with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(result or self.info)):
            return c.collect(YT, c.Settings(output=self.output, interval=0, **kwargs), emit=lambda _: None)

    def test_metadata_does_not_download_or_leak_headers(self):
        with patch.object(YoutubeDL, 'process_ie_result') as download:
            report = self.run_collect()
        download.assert_not_called()
        meta = Path(report['items'][0]['metadata']).read_text(encoding='utf-8')
        self.assertIn('中文标题', meta)
        self.assertNotIn('secret', meta)
        self.assertFalse((self.output / 'archive.txt').exists())

    def test_playlist_rejected(self):
        report = self.run_collect({'_type': 'playlist', 'entries': []})
        self.assertEqual(report['counts'], {'failed': 1})

    def test_live_rejected(self):
        report = self.run_collect(dict(self.info, is_live=True))
        self.assertEqual(report['counts'], {'failed': 1})

    def test_preview_lists_actual_qualities_without_download(self):
        info = dict(self.info, duration=19, formats=[
            {'height': 360, 'width': 640, 'vcodec': 'avc1'},
            {'height': 720, 'width': 1280, 'vcodec': 'avc1'},
            {'height': 720, 'width': 1280, 'vcodec': 'vp9'},
            {'height': 1080, 'width': 1920, 'has_drm': True},
            {'height': None, 'vcodec': 'none'},
        ])
        with patch.object(YoutubeDL, 'extract_info', return_value=info), patch.object(YoutubeDL, 'process_ie_result') as download:
            result = c.preview_video(YT, c.Settings(output=self.output / 'not-created'))
        self.assertEqual([q['height'] for q in result['qualities']], [720, 360])
        self.assertEqual(result['duration'], 19)
        download.assert_not_called()
        self.assertFalse((self.output / 'not-created').exists())

    def test_abnormal_platform_response_is_rejected_without_crashing(self):
        for info in ([], ['video'], 'not video data', {'title': 'missing id'}, {'id': None}, {'id': []}):
            with self.subTest(info=info), self.assertRaises(ValueError):
                c.check_video(info)

    def test_preview_ignores_malformed_formats_and_unsafe_display_values(self):
        info = dict(self.info, title={'unexpected': 'object'}, uploader=['bad'],
                    description={'bad': 'data'}, thumbnail=['bad'], duration=float('nan'), formats=[
                        None, [], 'bad', {'height': float('nan')}, {'height': float('inf')},
                        {'height': -1}, {'height': 0}, {'height': True}, {'height': 'broken'},
                        {'height': 720, 'width': float('inf')},
                        {'height': '1080', 'width': '1920', 'vcodec': 'avc1'},
                    ])
        with patch.object(YoutubeDL, 'extract_info', return_value=info):
            result = c.preview_video(YT, c.Settings(output=self.output))
        self.assertEqual(result['title'], '未命名视频')
        for field in ('uploader', 'description', 'thumbnail', 'duration'):
            self.assertIsNone(result[field])
        self.assertEqual(result['qualities'], [
            {'height': 1080, 'width': 1920, 'label': '1920 × 1080'},
            {'height': 720, 'width': None, 'label': '? × 720'},
        ])

    def test_preview_invalid_duration_and_formats_are_safe(self):
        for value in (float('inf'), float('-inf'), -1, True, 'not a duration', {}, []):
            with self.subTest(value=value), patch.object(YoutubeDL, 'extract_info',
                    return_value=dict(self.info, duration=value, formats='bad formats')):
                result = c.preview_video(YT, c.Settings(output=self.output))
                self.assertIsNone(result['duration'])
                self.assertEqual(result['qualities'], [])

    def test_error_hints_identify_actionable_local_and_network_failures(self):
        for message, expected in (
            ('[Errno 28] No space left on device', '磁盘空间不足'),
            ('[WinError 112] Disk full', '磁盘空间不足'),
            ('[WinError 32] being used by another process', '被其他程序占用'),
            ('[Errno 13] Permission denied', '权限'),
            ('ProxyError: Cannot connect to proxy', '代理连接失败'),
            ('Read timed out', '网络请求超时'),
            ('FFmpeg: unable to start executable', 'FFmpeg 无法正常运行'),
        ):
            with self.subTest(message=message):
                self.assertIn(expected, c.error_hint(message))

    def test_requested_format_hint_takes_precedence_over_platform_and_unavailable(self):
        for message in (
            'ERROR: [Douyin] 123456: Requested format is not available. Use --list-formats for a list of available formats',
            'ERROR: [youtube] BaW_jenozKc: Requested format is not available',
            '抖音 Requested format is not available',
        ):
            with self.subTest(message=message):
                hint = c.error_hint(message)
                self.assertIn('画质', hint)
                self.assertIn('最高可用画质', hint)
                self.assertIn('best', hint)
                self.assertNotIn('Cookie', hint)
                self.assertNotIn('视频未删除', hint)

    def test_settings_accept_real_netscape_cookie_format(self):
        cookie = self.output / 'valid-cookies.txt'
        cookie.write_text('# Netscape HTTP Cookie File\n'
                          '.youtube.com\tTRUE\t/\tTRUE\t2147483647\tsession\tVALID_COOKIE_VALUE\n',
                          encoding='utf-8')
        original = cookie.read_bytes()
        c.validate_settings(c.Settings(cookies=str(cookie)))
        self.assertEqual(cookie.read_bytes(), original)

    def test_malformed_cookie_is_rejected_before_downloader_without_raw_diagnostics(self):
        cookie = self.output / 'malformed-cookies.txt'
        cookie.write_text('# Netscape HTTP Cookie File\n'
                          '.youtube.com\tTRUE\t/\tTRUE\tnot-a-timestamp\tsession\tCOOKIE_SECRET\n',
                          encoding='utf-8')
        original = cookie.read_bytes()
        stdout, stderr = io.StringIO(), io.StringIO()
        with warnings.catch_warnings(record=True) as recorded, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch('media_downloader.VideoDownloader') as downloader, \
                patch.object(c, 'resolve_short') as resolve, \
                self.assertRaises(ValueError) as error:
            warnings.simplefilter('always')
            c.preview_video(YT, c.Settings(cookies=str(cookie)))
        downloader.assert_not_called()
        resolve.assert_not_called()
        diagnostics = str(error.exception) + stdout.getvalue() + stderr.getvalue() + ''.join(str(w.message) for w in recorded)
        self.assertNotIn('COOKIE_SECRET', diagnostics)
        self.assertIn('Cookie', str(error.exception))
        self.assertEqual(cookie.read_bytes(), original)

    def test_malformed_site_cookie_fails_safely_in_report_without_network(self):
        cookie = self.output / 'malformed-site-cookies.txt'
        cookie.write_text('# Netscape HTTP Cookie File\n'
                          '.youtube.com\tTRUE\t/\tTRUE\tnot-a-timestamp\tsession\tCOOKIE_SECRET\n',
                          encoding='utf-8')
        logs, stderr = [], io.StringIO()
        with warnings.catch_warnings(record=True) as recorded, contextlib.redirect_stderr(stderr), \
                patch('media_downloader.VideoDownloader') as downloader:
            warnings.simplefilter('always')
            report = c.collect(YT, c.Settings(output=self.output / 'result', interval=0,
                               site_profiles={'youtube': {'cookies': str(cookie)}}), emit=logs.append)
        downloader.assert_not_called()
        self.assertEqual(report['counts'], {'failed': 1})
        saved = Path(report['report_path']).read_text(encoding='utf-8')
        diagnostics = saved + '\n'.join(logs) + stderr.getvalue() + ''.join(str(w.message) for w in recorded)
        self.assertNotIn('COOKIE_SECRET', diagnostics)
        self.assertIn('Cookie', report['items'][0]['error'])

    def test_small_resolution(self):
        report = self.run_collect(quality='360')
        self.assertEqual(report['counts'], {'metadata_saved': 1})

    def test_segment_setting_reaches_downloader(self):
        observed = []
        def extract(ydl, *args, **kwargs):
            observed.append(ydl.params['collector_segment_workers'])
            return copy.deepcopy(self.info)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract):
            report = c.collect(YT, c.Settings(output=self.output, interval=0, segment_workers=7), emit=lambda _: None)
        self.assertEqual(report['counts'], {'metadata_saved': 1})
        self.assertEqual(observed, [7])
        for invalid in (0, 17, True, 1.5, '4'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                c.validate_settings(c.Settings(segment_workers=invalid))

    def test_failed_item_does_not_abort_next(self):
        with patch.object(YoutubeDL, 'extract_info', side_effect=[RuntimeError('network'), self.info]):
            report = c.collect(YT + '\n' + BILI, c.Settings(output=self.output, interval=0), emit=lambda _: None)
        self.assertEqual(report['counts'], {'failed': 1, 'metadata_saved': 1})
        self.assertEqual(json.loads(Path(report['report_path']).read_text(encoding='utf-8'))['counts'], report['counts'])

    def test_archive_without_locatable_file_is_reported_as_missing(self):
        (self.output / 'archive.txt').write_text('youtube test\n', encoding='utf-8')
        report = self.run_collect(download=True)
        self.assertEqual(report['counts'], {'missing_file': 1})
        self.assertIn('重新下载', report['items'][0]['hint'])
        self.assertNotIn('metadata', report['items'][0])
        self.assertFalse(list(self.output.glob('????-??-??')))

    def test_real_extractor_archive_short_circuit_reports_missing_without_network(self):
        from yt_dlp.extractor.youtube import YoutubeIE
        (self.output / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        events = []
        with patch.object(YoutubeIE, '_real_extract', side_effect=AssertionError('不得重复联网提取')) as extract:
            report = c.collect(YT, c.Settings(output=self.output, download=True),
                               emit=lambda _: None, progress_emit=events.append)
        extract.assert_not_called()
        self.assertEqual(report['counts'], {'missing_file': 1}, report)
        self.assertEqual(events[-1]['stage'], 'missing_file')
        self.assertNotIn('error', report['items'][0])
        self.assertFalse(list(self.output.glob('????-??-??')))

    def test_archive_hit_returns_original_file_title_and_date_without_network(self):
        from yt_dlp.extractor.youtube import YoutubeIE
        original = self.output / '2026-10-01' / '旧视频' / '旧标题.mp4'
        original.parent.mkdir(parents=True)
        original.write_bytes(b'original video')
        (self.output / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        c.atomic_json(self.output / 'reports' / 'old.json', {'items': [{
            'status': 'downloaded', 'url': YT, 'title': '旧标题', 'platform': 'youtube',
            'video_id': 'BaW_jenozKc', 'files': [str(original)], 'directory': str(original.parent),
            'download_date': '2026-10-01'}]})
        events = []
        with patch.object(YoutubeIE, '_real_extract', side_effect=AssertionError('不得重复联网提取')) as extract:
            report = c.collect(YT, c.Settings(output=self.output, download=True),
                               emit=lambda _: None, progress_emit=events.append)
        extract.assert_not_called()
        self.assertEqual(report['counts'], {'skipped_archive': 1}, report)
        row = report['items'][0]
        self.assertEqual(row['title'], '旧标题')
        self.assertEqual(row['files'], [str(original)])
        self.assertEqual(row['directory'], str(original.parent))
        self.assertEqual(row['download_date'], '2026-10-01')
        self.assertEqual(events[-1]['files'], [str(original)])
        self.assertEqual(events[-1]['directory'], str(original.parent))
        original.unlink()
        with patch.object(YoutubeIE, '_real_extract', side_effect=AssertionError('不得重复联网提取')):
            missing = c.collect(YT, c.Settings(output=self.output, download=True), emit=lambda _: None)
        self.assertEqual(missing['counts'], {'missing_file': 1}, missing)
        self.assertEqual(missing['items'][0]['files'], [str(original)])

    def test_failed_forced_download_preserves_existing_archive_and_files(self):
        original = self.output / 'old.mp4'
        original.write_bytes(b'original video bytes')
        archive = self.output / 'archive.txt'
        archive.write_text('youtube test\nyoutube unrelated\n', encoding='utf-8')
        archive_before = archive.read_bytes()
        with patch.object(YoutubeDL, 'process_ie_result', side_effect=RuntimeError('test network failure')):
            report = self.run_collect(download=True, create_video_folder=True,
                                      force_download=True, force_download_id='retry-test')
        self.assertEqual(report['counts'], {'failed': 1}, report)
        self.assertEqual(archive.read_bytes(), archive_before)
        self.assertEqual(original.read_bytes(), b'original video bytes')
        self.assertIn('[重下-retry-test]', report['items'][0]['directory'])

    def test_forced_download_resume_keeps_partial_target_across_day_and_title_change(self):
        targets = []

        def pause_transfer(ydl, info, download=True):
            target = Path(ydl.prepare_filename(dict(info, ext='mp4')))
            targets.append(target)
            target.with_suffix('.mp4.part').write_bytes(b'previous partial bytes')
            raise c.DownloadPaused('测试暂停')

        def finish_transfer(ydl, info, download=True):
            target = Path(ydl.prepare_filename(dict(info, ext='mp4')))
            targets.append(target)
            partial = target.with_suffix('.mp4.part')
            self.assertEqual(partial.read_bytes(), b'previous partial bytes')
            target.write_bytes(partial.read_bytes() + b' resumed bytes')
            partial.unlink()
            for hook in ydl.params['post_hooks']:
                hook(str(target))
            ydl.record_download_archive(info)

        with patch.object(c, 'local_download_date', return_value='2026-10-29'), \
                patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=pause_transfer):
            paused = self.run_collect(download=True, create_video_folder=True,
                                      force_download=True, force_download_id='stable-retry', save_metadata=False)
        self.assertEqual(paused['counts'], {'paused': 1}, paused)
        new_info = dict(self.info, title='平台隔天修改了视频标题')
        with patch.object(c, 'local_download_date', return_value='2026-10-30'), \
                patch('media_validation.validate_media'), \
                patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=finish_transfer):
            resumed = self.run_collect(new_info, download=True, create_video_folder=True,
                                       force_download=True, force_download_id='stable-retry', save_metadata=False)
        self.assertEqual(resumed['counts'], {'downloaded': 1}, resumed)
        self.assertEqual(targets[0], targets[1])
        row = resumed['items'][0]
        self.assertEqual(row['directory'], paused['items'][0]['directory'])
        self.assertEqual(row['download_date'], '2026-10-29')
        self.assertEqual(row['confirmed_files'], [str(targets[0])])
        self.assertFalse((self.output / '2026-10-30').exists())
        self.assertEqual(targets[0].read_bytes(), b'previous partial bytes resumed bytes')

    def test_empty_extraction_without_archive_still_fails(self):
        with patch.object(YoutubeDL, 'extract_info', return_value=None):
            report = c.collect(YT, c.Settings(output=self.output, download=True), emit=lambda _: None)
        self.assertEqual(report['counts'], {'failed': 1})

    def test_missing_ffmpeg_cannot_claim_mp4_success(self):
        with patch.object(c, 'find_ffmpeg', return_value=None), self.assertRaisesRegex(ValueError, 'FFmpeg'):
            self.run_collect(download=True)

    def test_group_by_local_date_and_separate_same_title_videos(self):
        sources = YT + '\nhttps://youtu.be/jNQXAC9IVRw\n' + BILI
        results = [dict(self.info, id='first'), dict(self.info, id='second'), dict(self.info, id='first')]
        with patch.object(YoutubeDL, 'extract_info', side_effect=results), \
                patch.object(c, 'local_download_date', side_effect=['2026-09-22', '2026-09-22', '2026-09-23']):
            report = c.collect(sources, c.Settings(output=self.output, interval=0, create_video_folder=True),
                               emit=lambda _: None)
        self.assertEqual(report['counts'], {'metadata_saved': 3})
        directories = [Path(row['directory']) for row in report['items']]
        self.assertEqual(directories[0].parent, self.output / '2026-09-22')
        self.assertEqual(directories[1].parent, directories[0].parent)
        self.assertEqual(directories[2].parent, self.output / '2026-09-23')
        self.assertNotEqual(directories[0], directories[1])
        self.assertIn('bilibili_first', directories[2].name)

    def test_safe_titles_and_template_literals(self):
        titles = ['中文 / 日语: テスト? "标题" <test>|*\\结尾. ', 'CON', 'NUL.txt',
                  '', ' . ', '😀' * 200, '100% %(id)s %PATH% $PATH ${HOME}', '片名\n第二行']
        for title in titles:
            with self.subTest(title=title), YoutubeDL({'quiet': True, 'windowsfilenames': True}) as ydl:
                info = dict(self.info, title=title, ext='mp4')
                directory, template = c.video_output_paths(self.output, 'youtube', info, '2026-09-23')
                ydl.params['outtmpl']['default'] = template
                video = Path(ydl.prepare_filename(info))
                self.assertEqual(video.parent, directory)
                self.assertTrue(video.stem)
                self.assertLessEqual(c.utf16_length(video), 240)
                self.assertNotRegex(video.name, r'[<>:"/\\|?*\x00-\x1f]')
                if '%' in title:
                    self.assertEqual(video.stem, title)
                if title in ('CON', 'NUL.txt'):
                    self.assertTrue(video.stem.startswith('_'))

    def test_platforms_and_sanitized_ids_do_not_collide(self):
        paths = [c.video_output_paths(self.output, platform, dict(self.info, id=vid), '2026-09-23')[0]
                 for platform, vid in [('youtube', 'same'), ('bilibili', 'same'),
                                        ('youtube', 'a/b'), ('youtube', 'a_b')]]
        self.assertEqual(len(set(paths)), 4)

    def test_stop_before_start(self):
        stop = threading.Event()
        stop.set()
        report = c.collect(YT, c.Settings(output=self.output), stop=stop, emit=lambda _: None)
        self.assertEqual(report['counts'], {'cancelled': 1})

    def test_real_downloader_merges_audio_video(self):
        ffmpeg = c.find_ffmpeg()
        self.assertIsNotNone(ffmpeg, '运行 install.bat 安装 FFmpeg')
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'color=c=blue:s=160x90:d=0.5', '-c:v', 'libx264', str(self.output / 'video.mp4')], check=True)
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=0.5', '-c:a', 'aac', str(self.output / 'audio.m4a')], check=True)

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(QuietHandler, directory=str(self.output)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}/'
            info = dict(self.info, title='中文 日语テスト 100% %(id)s $PATH / 标题', formats=[
                {'format_id': 'v', 'url': base + 'video.mp4', 'ext': 'mp4', 'height': 90,
                 'vcodec': 'avc1', 'acodec': 'none'},
                {'format_id': 'a', 'url': base + 'audio.m4a', 'ext': 'm4a',
                 'vcodec': 'none', 'acodec': 'mp4a'},
            ])
            events = []
            with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)):
                report = c.collect(YT, c.Settings(output=self.output, interval=0, download=True,
                                                  create_video_folder=True),
                                   emit=lambda _: None, progress_emit=events.append)
            self.assertEqual(report['counts'], {'downloaded': 1}, report)
            self.assertTrue(any(e['stage'] == 'downloading' and e.get('downloaded', 0) > 0 for e in events))
            self.assertTrue(any(e['stage'] == 'processing' for e in events))
            self.assertEqual(events[-1]['stage'], 'downloaded')
            video = report['items'][0]['files'][0]
            self.assertEqual(Path(video).suffix, '.mp4')
            self.assertEqual(Path(video).stem, c.filename_title(info['title']))
            self.assertEqual(Path(video).parent, Path(report['items'][0]['metadata']).parent)
            self.assertEqual(Path(video).parent.parent.name, report['items'][0]['download_date'])
            self.assertEqual(Path(video).parent.parent.parent, self.output)
            for stream in ['0:v:0', '0:a:0']:
                subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', video,
                                '-map', stream, '-f', 'null', '-'], check=True)
            self.assertIn('youtube test', (self.output / 'archive.txt').read_text())
            skipped = self.run_collect(info, download=True)
            self.assertEqual(skipped['counts'], {'skipped_archive': 1}, skipped)
            self.assertEqual(skipped['items'][0]['files'], [video])
            original_bytes = Path(video).read_bytes()
            with (self.output / 'archive.txt').open('a', encoding='utf-8') as archive:
                archive.write('youtube unrelated\n')
            forced = self.run_collect(info, download=True, create_video_folder=True, force_download=True)
            self.assertEqual(forced['counts'], {'downloaded': 1}, forced)
            new_video = Path(forced['items'][0]['files'][0])
            self.assertNotEqual(new_video, Path(video))
            self.assertIn('[重下-', new_video.parent.name)
            self.assertEqual(Path(video).read_bytes(), original_bytes)
            self.assertEqual(new_video.read_bytes()[4:8], b'ftyp')
            self.assertIn('youtube unrelated', (self.output / 'archive.txt').read_text())
            for stream in ['0:v:0', '0:a:0']:
                subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', str(new_video),
                                '-map', stream, '-f', 'null', '-'], check=True)
            Path(video).unlink()
            after_force = self.run_collect(info, download=True)
            self.assertEqual(after_force['counts'], {'skipped_archive': 1}, after_force)
            self.assertEqual(after_force['items'][0]['files'], [str(new_video)])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_real_webm_remux_and_transcode_to_mp4(self):
        ffmpeg = c.find_ffmpeg()
        sources = self.output / 'sources'
        sources.mkdir()
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(sources))
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for video_id, encoder, codec in [('remux', 'libvpx-vp9', 'vp9'), ('transcode', 'libvpx', 'vp8')]:
                with self.subTest(codec=codec):
                    source = sources / f'{video_id}.webm'
                    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                                    'color=c=blue:s=160x90:d=0.5', '-f', 'lavfi', '-i',
                                    'sine=frequency=440:duration=0.5', '-c:v', encoder, '-c:a', 'libopus',
                                    '-shortest', str(source)], check=True)
                    info = dict(self.info, id=video_id, formats=[{
                        'format_id': 'webm', 'url': f'http://127.0.0.1:{server.server_port}/{source.name}',
                        'ext': 'webm', 'height': 90, 'vcodec': codec, 'acodec': 'opus'}])
                    logs = []
                    with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(info)):
                        report = c.collect(YT, c.Settings(output=self.output, download=True), emit=logs.append)
                    self.assertEqual(report['counts'], {'downloaded': 1}, report)
                    video = Path(report['items'][0]['files'][0])
                    self.assertEqual(video.suffix, '.mp4')
                    self.assertEqual(video.read_bytes()[4:8], b'ftyp')
                    self.assertFalse(list(video.parent.glob('*.webm')))
                    if codec == 'vp8':
                        self.assertTrue(any('正在转码' in log for log in logs), logs)
                    for stream in ['0:v:0', '0:a:0']:
                        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', str(video),
                                        '-map', stream, '-f', 'null', '-'], check=True)
                    self.assertIn(f'youtube {video_id}', (self.output / 'archive.txt').read_text())
            from media_downloader import EnsureMP4PP
            from yt_dlp.utils import PostProcessingError
            failed_info = dict(info, id='failed-conversion')
            with patch.object(YoutubeDL, 'extract_info', return_value=failed_info), \
                    patch.object(EnsureMP4PP, 'run', side_effect=PostProcessingError('conversion failed')):
                report = c.collect(YT, c.Settings(output=self.output, download=True), emit=lambda _: None)
            self.assertEqual(report['counts'], {'failed': 1})
            self.assertNotIn('failed-conversion', (self.output / 'archive.txt').read_text())
            self.assertTrue(list(Path(report['items'][0]['directory']).glob('*.webm')))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
