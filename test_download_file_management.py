"""Verify real output files for both download organization preferences."""
import copy
import errno
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from yt_dlp import YoutubeDL

from collector import Settings, collect, find_ffmpeg
from download_history import find_download, load_history
from download_targets import filename_title, lock_output_directory, publish_media, truncate_filename
from path_manager import default_paths


FIRST = 'https://www.youtube.com/watch?v=BaW_jenozKc'
SECOND = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


class FileManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.fixture = Path(temporary.name)
        cls.ffmpeg = find_ffmpeg()
        assert cls.ffmpeg, 'FFmpeg is required for download validation.'
        for color in ('blue', 'red'):
            subprocess.run([cls.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                            '-f', 'lavfi', '-i', f'color={color}:s=160x90:d=0.6',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.6',
                            '-c:v', 'libx264', '-c:a', 'aac', '-shortest',
                            str(cls.fixture / f'{color}.mp4')], check=True)
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_QuietHandler, directory=temporary.name))
        cls.addClassCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.base_url = f'http://127.0.0.1:{server.server_port}/'

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def info(self, url, title='NUL.txt'):
        color = 'blue' if url == FIRST else 'red'
        return {'id': url.split('=', 1)[1], 'title': title, 'uploader': '示例作者',
                'upload_date': '20261101', 'extractor_key': 'Youtube', 'extractor': 'youtube',
                'webpage_url': url, 'formats': [
                    {'format_id': 'local', 'ext': 'mp4', 'height': 90, 'vcodec': 'avc1',
                     'acodec': 'aac', 'url': self.base_url + color + '.mp4'}]}

    def collect(self, urls=FIRST, *, root=None, title='NUL.txt', **options):
        def extract(_ydl, url, **_kwargs):
            return copy.deepcopy(self.info(url, title))

        settings = Settings(output=root or self.root, interval=0, download=True, **options)
        with patch.object(YoutubeDL, 'extract_info', autospec=True, side_effect=extract):
            return collect(urls, settings, emit=lambda _: None)

    def test_cover_from_local_http_both_layouts_and_failure_is_independent(self):
        from PIL import Image
        Image.new('RGB', (62, 36), 'blue').save(self.fixture / 'cover.png')
        info = self.info
        for folders, image in ((False, 'cover.png'), (True, 'cover.png'), (True, 'blue.mp4')):
            paths = default_paths(self.root / (str(folders) + image))
            with patch.object(self, 'info', side_effect=lambda url, title: dict(info(url, title), thumbnail=self.base_url + image)):
                report = self.collect(root=paths.video_dir, data_directory=paths.data_dir, create_video_folder=folders,
                                      save_metadata=False, save_cover=True)
            self.assertEqual(report['counts'], {'downloaded': 1}, report)
            row, = report['items']
            video = Path(row['confirmed_files'][0])
            self.assertEqual(video.read_bytes(), (self.fixture / 'blue.mp4').read_bytes())
            cover = video.with_suffix('.jpg')
            if image.endswith('.png'):
                self.assertEqual(row['cover_status'], 'saved')
                with Image.open(cover) as opened:
                    self.assertEqual((opened.format, opened.size), ('JPEG', (62, 36)))
            else:
                self.assertEqual(row['cover_status'], 'failed')
                self.assertFalse(cover.exists())
            self.assertEqual(list(video.parent.glob('.vc-*.tmp')), [])
            self.assertEqual(row['files'], [str(video)])

    def test_name_from_selected_stream_in_both_layouts(self):
        for folders in (False, True):
            root = self.root / str(folders)
            report = self.collect(root=root, title='示例/视频', create_video_folder=folders,
                                  filename_template='[{platform}] {author} - {title} [{quality}{fps}]')
            self.assertEqual(report['counts'], {'downloaded': 1}, report)
            row = report['items'][0]
            self.assertEqual(row['title'], '示例/视频')
            self.assertEqual(Path(row['files'][0]).name, '[YouTube] 示例作者 - 示例_视频 [90p].mp4')
            self.assertTrue(Path(row['files'][0]).is_file())
            self.assertEqual(json.loads(Path(row['metadata']).read_text(encoding='utf8'))['title'], row['title'])

    def test_below_minimum_does_not_fetch_media_or_record_success(self):
        for policy in ('ask', 'skip'):
            with patch.object(YoutubeDL, 'dl', side_effect=AssertionError('unexpected media download')):
                report = self.collect(minimum_quality=720, quality_policy=policy)
            status = 'quality_pending' if policy == 'ask' else 'quality_skipped'
            self.assertEqual(report['counts'], {status: 1}, report)
            row = report['items'][0]
            self.assertIn('90p', row['hint'])
            self.assertIn('720p', row['hint'])
            self.assertNotIn('media_filename', row)
            self.assertFalse(list(self.root.rglob('*.mp4')))
            self.assertFalse((self.root / 'archive.txt').exists())
        allowed = self.collect(minimum_quality=720, quality_policy='best')
        self.assertEqual(allowed['counts'], {'downloaded': 1}, allowed)
        self.assertIn('90p', allowed['items'][0]['hint'])

    def test_strict_floor_checks_actual_media_before_publication(self):
        fake = self.info(FIRST)
        fake['formats'][0].update(width=1280, height=720)
        settings = Settings(output=self.root / 'videos', data_directory=self.root / 'data',
                            download=True, minimum_quality=720, quality_policy='ask')
        with patch.object(YoutubeDL, 'extract_info', return_value=fake):
            report = collect(FIRST, settings, emit=lambda _: None)
        self.assertEqual(report['counts'], {'quality_pending': 1}, report)
        self.assertIn('成片画质为90p', report['items'][0]['hint'])
        self.assertFalse(list(settings.output.rglob('*.mp4')))
        self.assertFalse(list(settings.data_directory.rglob('archive.txt')))

    def test_real_download_all_setting_combinations(self):
        for folders, metadata in ((False, True), (False, False), (True, True), (True, False)):
            with self.subTest(folders=folders, metadata=metadata):
                root = self.root / f'{int(folders)}{int(metadata)}'
                result = self.collect(root=root, create_video_folder=folders, save_metadata=metadata)
                self.assertEqual(result['counts'], {'downloaded': 1}, result)
                row, = result['items']
                video = Path(row['confirmed_files'][0])
                self.assertTrue(video.name.startswith('_NUL.'))
                self.assertEqual(video.read_bytes(), (self.fixture / 'blue.mp4').read_bytes())
                self.assertEqual(video.parent == root, not folders)
                self.assertEqual(row['media_filename'], video.name)
                self.assertEqual(row['output_layout'], 'folder' if folders else 'flat')
                if metadata:
                    sidecar = Path(row['metadata'])
                    self.assertEqual(sidecar, video.parent / 'metadata.json' if folders
                                     else root / 'metadata' / f'{video.stem}.json')
                    saved = json.loads(sidecar.read_text(encoding='utf-8'))
                    self.assertEqual(saved['id'], FIRST.split('=', 1)[1])
                    self.assertEqual(saved['uploader'], '示例作者')
                    self.assertTrue(saved['media_confirmed'])
                    self.assertEqual(saved['media_filename'], video.name)
                else:
                    self.assertNotIn('metadata', row)
                    self.assertFalse((root / 'metadata').exists())
                    self.assertFalse(list(root.rglob('metadata.json')))
                    self.assertEqual(list(video.parent.glob('*.mp4')), [video])
                history = load_history(root)
                self.assertEqual(len(history), 1, history)
                self.assertEqual(history[0]['files'], [str(video)])
                skipped = self.collect(root=root, create_video_folder=folders, save_metadata=metadata)
                self.assertEqual(skipped['counts'], {'skipped_archive': 1}, skipped)
                self.assertEqual(skipped['items'][0]['confirmed_files'], [str(video)])

    def test_separated_download_combinations_and_history_use_data_root(self):
        for folders, metadata in ((False, True), (False, False), (True, True), (True, False)):
            with self.subTest(folders=folders, metadata=metadata):
                paths = default_paths(self.root / f'managed{int(folders)}{int(metadata)}')
                options = {'root': paths.video_dir, 'data_directory': paths.data_dir,
                           'create_video_folder': folders, 'save_metadata': metadata}
                result = self.collect(**options)
                self.assertEqual(result['counts'], {'downloaded': 1}, result)
                row, = result['items']
                video = Path(row['confirmed_files'][0])
                self.assertEqual(video.name, '_NUL.txt.mp4')
                self.assertEqual(video.parent == paths.video_dir, not folders)
                self.assertEqual(video.read_bytes(), (self.fixture / 'blue.mp4').read_bytes())
                self.assertEqual([item for item in paths.video_dir.rglob('*') if item.is_file()], [video])
                self.assertEqual(row['video_root'], str(paths.video_dir))
                self.assertEqual(Path(result['report_path']).parent, paths.reports)
                self.assertIn(row['video_id'], paths.archive.read_text(encoding='utf-8'))
                if metadata:
                    sidecar = Path(row['metadata'])
                    self.assertEqual(sidecar.parent, paths.metadata)
                    stored = json.loads(sidecar.read_text(encoding='utf-8'))
                    self.assertEqual(stored['video_root'], str(paths.video_dir))
                    self.assertEqual(stored['directory'], str(video.parent))
                    self.assertEqual(stored['media_filename'], video.name)
                    self.assertTrue(stored['media_confirmed'])
                else:
                    self.assertNotIn('metadata', row)
                    self.assertFalse(paths.metadata.exists())
                self.assertFalse(list((paths.cache / 'transfers').glob('*')))
                history = load_history([paths.video_dir], data_roots=[paths.data_dir])
                self.assertEqual([item['files'] for item in history], [[str(video)]])
                repeated = self.collect(**options)
                self.assertEqual(repeated['counts'], {'skipped_archive': 1}, repeated)
                self.assertEqual(repeated['items'][0]['confirmed_files'], [str(video)])

    def test_separated_persisted_partial_stays_in_data_and_resumes(self):
        paths = default_paths(self.root / 'resume')
        targets = []
        options = {'root': paths.video_dir, 'data_directory': paths.data_dir, 'save_metadata': False}

        def interrupted(ydl, info, download=True):
            media = Path(ydl.prepare_filename(dict(info, ext='mp4')))
            targets.append(media)
            media.with_suffix('.mp4.part').write_bytes(b'selected partial data')
            raise RuntimeError('connection reset')

        def completed(ydl, info, download=True):
            media = Path(ydl.prepare_filename(dict(info, ext='mp4')))
            targets.append(media)
            part = media.with_suffix('.mp4.part')
            self.assertEqual(part.read_bytes(), b'selected partial data')
            media.write_bytes((self.fixture / 'blue.mp4').read_bytes())
            part.unlink()
            for hook in ydl.params['post_hooks']:
                hook(str(media))
            ydl.record_download_archive(info)

        with patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=interrupted):
            first = self.collect(title='暂停前的标题', **options)
        self.assertEqual(first['counts'], {'failed': 1}, first)
        self.assertEqual(list(paths.video_dir.iterdir()), [])
        self.assertTrue(targets[0].is_relative_to(paths.cache))
        with patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=completed):
            second = self.collect(title='重新获取后的标题', **options)
        self.assertEqual(second['counts'], {'downloaded': 1}, second)
        self.assertEqual(targets[0], targets[1])
        self.assertEqual(list(paths.video_dir.iterdir()), [paths.video_dir / '暂停前的标题.mp4'])

    def test_cross_volume_publish_keeps_existing_video_and_cleans_copy(self):
        source = self.root / 'source.mp4'
        target = self.root / 'target.mp4'
        source.write_bytes(b'validated pending bytes')
        target.write_bytes(b'user supplied bytes')
        errors = [OSError(errno.EXDEV, 'separate drives'), FileExistsError()]
        with patch('download_targets._move_exclusive', side_effect=errors), self.assertRaises(FileExistsError):
            publish_media(source, target, lambda: None)
        self.assertEqual(source.read_bytes(), b'validated pending bytes')
        self.assertEqual(target.read_bytes(), b'user supplied bytes')
        self.assertEqual(set(self.root.iterdir()), {source, target})

    def test_flat_batch_and_forced_copy_preserve_same_title_files(self):
        existing = self.root / '同名视频.mp4'
        existing.write_bytes(b'owned by user')
        batch = self.collect(FIRST + '\n' + SECOND, title='同名视频')
        self.assertEqual(batch['counts'], {'downloaded': 2}, batch)
        paths = [Path(row['files'][0]) for row in batch['items']]
        self.assertEqual(len(set(paths)), 2)
        self.assertEqual([p.read_bytes() for p in paths],
                         [(self.fixture / f'{color}.mp4').read_bytes() for color in ('blue', 'red')])
        sidecars = [Path(row['metadata']) for row in batch['items']]
        self.assertEqual({p.stem for p in paths}, {p.stem for p in sidecars})
        self.assertEqual(existing.read_bytes(), b'owned by user')
        extra = self.collect(title='同名视频', force_download=True, force_download_id='different-copy')
        self.assertEqual(extra['counts'], {'downloaded': 1}, extra)
        new_file = Path(extra['items'][0]['files'][0])
        self.assertEqual(new_file.parent, self.root)
        self.assertNotIn(new_file, paths)
        self.assertEqual(len(load_history(self.root)), 3)
        matches = find_download(self.root, 'youtube', FIRST.split('=', 1)[1], FIRST)
        self.assertEqual(matches['availability'], 'available')

    def test_flat_failure_and_retry_reuse_path_without_metadata(self):
        targets = []

        def interrupted(ydl, info, download=True):
            target = Path(ydl.prepare_filename(dict(info, ext='mp4')))
            targets.append(target)
            part = target.with_suffix('.mp4.part')
            if len(targets) == 1:
                part.write_bytes(b'first attempt')
            else:
                self.assertEqual(part.read_bytes(), b'first attempt')
            raise RuntimeError('connection reset')

        with patch.object(YoutubeDL, 'process_ie_result', autospec=True, side_effect=interrupted):
            first = self.collect(title='测试标题', save_metadata=False)
            second = self.collect(title='改过的标题', save_metadata=False)
        self.assertEqual(first['counts'], second['counts'], {'failed': 1})
        self.assertEqual(targets, [self.root / '测试标题.mp4'] * 2)
        self.assertFalse((self.root / 'metadata').exists())

    def test_metadata_switch_stops_info_only_before_network_or_disk(self):
        output = self.root / 'untouched'
        with patch.object(YoutubeDL, 'extract_info') as extract, \
                self.assertRaisesRegex(ValueError, '保存视频元数据'):
            collect(FIRST, Settings(output=output, save_metadata=False))
        extract.assert_not_called()
        self.assertFalse(output.exists())

    def test_flat_names_are_distinct_from_other_videos_temporary_paths(self):
        with patch.object(YoutubeDL, 'process_ie_result', side_effect=RuntimeError('connection reset')):
            failed = self.collect(title='先下载的视频', save_metadata=False)
        later = self.collect(SECOND, title='先下载的视频.f137', save_metadata=False)
        self.assertEqual(failed['counts'], {'failed': 1})
        self.assertEqual(later['counts'], {'downloaded': 1}, later)
        video, = [Path(name) for name in later['items'][0]['confirmed_files']]
        self.assertNotEqual(video.name, '先下载的视频.f137.mp4')
        self.assertEqual(video.read_bytes(), (self.fixture / 'red.mp4').read_bytes())

    def test_windows_device_names_remain_safe_after_truncation(self):
        for title in ('CONIN$', 'CONOUT$', 'COM1 .abc', 'NUL .txt'):
            with self.subTest(title=title):
                self.assertTrue(filename_title(title).startswith('_'))
        self.assertEqual(filename_title('标题\uD800'), '标题_')
        self.assertEqual(truncate_filename('AUXILIARY', 3), '_AU')

    def test_output_lock_releases_for_next_task(self):
        with lock_output_directory(self.root):
            with self.assertRaisesRegex(RuntimeError, '其他视频任务'):
                with lock_output_directory(self.root):
                    self.fail('A second owner entered a locked output directory')
        with lock_output_directory(self.root):
            self.assertTrue((self.root / 'reports' / '.download.lock').is_file())


if __name__ == '__main__':
    unittest.main()
