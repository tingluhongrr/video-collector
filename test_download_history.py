"""历史恢复与文件定位回归；所有资料均为临时目录，不联网。"""
import json
import tempfile
import unittest
from pathlib import Path

from download_history import available_files, find_download, load_history, search_history


YT = 'https://www.youtube.com/watch?v=BaW_jenozKc'
BILI = 'https://www.bilibili.com/video/BV13x41117TL?p=2'


class DownloadHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def video(self, root=None, title='中文标题', video_id='BaW_jenozKc', url=YT, platform='youtube'):
        root = root or self.root
        directory = root / '2026-10-17' / f'{title} [{platform}_{video_id}]'
        directory.mkdir(parents=True, exist_ok=True)
        file = directory / f'{title}.mp4'
        file.write_bytes(b'final-video')
        metadata = {'id': video_id, 'title': title, 'platform': platform, 'webpage_url': url,
                    'download_date': '2026-10-17'}
        self.write_json(directory / 'metadata.json', metadata)
        return file

    def report(self, file, root=None, **changes):
        root = root or self.root
        item = {'input': YT, 'url': YT, 'title': '中文标题', 'status': 'downloaded',
                'files': [str(file)], 'directory': str(file.parent),
                'metadata': str(file.parent / 'metadata.json'), 'download_date': '2026-10-17'}
        item.update(changes)
        self.write_json(root / 'reports' / f"{changes.get('status', 'downloaded')}.json",
                        {'mode': 'download', 'items': [item], 'created_at': '2026-10-17T12:00:00Z'})

    def test_old_report_and_metadata_merge_into_one_locatable_record(self):
        file = self.video()
        self.report(file)
        (self.root / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        history = load_history([self.root])
        self.assertEqual(len(history), 1, history)
        self.assertEqual(history[0]['availability'], 'available')
        self.assertEqual(history[0]['files'], [str(file)])
        self.assertEqual(history[0]['video_id'], 'BaW_jenozKc')
        self.assertEqual(find_download(self.root, 'youtube', 'BaW_jenozKc', YT), history[0])

    def test_deleted_original_remains_searchable_and_reports_missing(self):
        file = self.video()
        self.report(file)
        file.unlink()
        history = load_history(self.root)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['availability'], 'missing')
        self.assertEqual(history[0]['files'], [str(file)])
        self.assertEqual(search_history(history, '中文 2026-10-17'), history)
        self.assertEqual(search_history(history, 'baw_jenozkc'), history)

    def test_archive_only_is_unknown_and_does_not_invent_original_url(self):
        (self.root / 'archive.txt').write_text('youtube BaW_jenozKc\ndouyin 12345\ninvalid\n', encoding='utf-8')
        rows = load_history([self.root])
        self.assertEqual(len(rows), 2)
        row = find_download(self.root, 'youtube', 'BaW_jenozKc', YT)
        self.assertEqual(row['availability'], 'unknown')
        self.assertEqual(row['files'], [])
        self.assertEqual(row['url'], '')

    def test_metadata_fallback_finds_copy_in_moved_root(self):
        file = self.video(root=self.root / 'moved')
        missing = self.root / 'old' / file.parent.name / file.name
        self.report(missing, root=self.root / 'moved')
        row = find_download(self.root / 'moved', 'youtube', 'BaW_jenozKc', YT)
        self.assertEqual(row['availability'], 'available')
        self.assertEqual(row['files'], [str(file)])

    def test_metadata_without_final_video_does_not_claim_download(self):
        file = self.video()
        file.unlink()
        (file.parent / '中文标题.mp4.part').write_bytes(b'partial')
        (file.parent / '中文标题.f137.mp4').write_bytes(b'video-only')
        self.assertEqual(load_history(self.root), [])
        (self.root / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        row = load_history(self.root)[0]
        self.assertEqual(row['availability'], 'missing')
        self.assertEqual(row['files'], [])

    def test_multiple_roots_preserve_copies_and_do_not_duplicate_roots(self):
        first = self.video(root=self.root / 'first')
        second = self.video(root=self.root / 'second')
        rows = load_history([self.root / 'first', self.root / 'first', self.root / 'second'])
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['files'][0] for row in rows}, {str(first), str(second)})

    def test_malformed_json_and_non_download_reports_are_ignored(self):
        reports = self.root / 'reports'
        reports.mkdir()
        (reports / 'broken.json').write_text('{', encoding='utf-8')
        self.write_json(reports / 'bad-shape.json', {'items': 'not a list'})
        self.write_json(reports / 'array.json', [1, 2])
        for status in ('failed', 'processing', 'metadata_saved', 'paused'):
            self.report(self.root / 'missing.mp4', status=status)
        self.assertEqual(load_history(self.root), [])

    def test_missing_file_and_skip_reports_do_not_prove_file_exists(self):
        file = self.video()
        self.report(file, status='skipped_archive', platform='youtube', video_id='BaW_jenozKc')
        self.report(file, status='missing_file', platform='youtube', video_id='BaW_jenozKc')
        file.unlink()
        row = find_download(self.root, 'youtube', 'BaW_jenozKc', YT)
        self.assertEqual(row['availability'], 'missing')
        self.assertEqual(len(load_history(self.root)), 1)

    def test_bilibili_parts_are_not_interchangeable_even_with_same_old_id(self):
        file = self.video(platform='bilibili', video_id='BV13x41117TL', url=BILI)
        self.report(file, platform='bilibili', video_id='BV13x41117TL', url=BILI, input=BILI)
        self.assertIsNotNone(find_download(self.root, 'bilibili', 'BV13x41117TL', BILI))
        self.assertIsNone(find_download(self.root, 'bilibili', 'BV13x41117TL', BILI.replace('p=2', 'p=1')))

    def test_share_url_and_full_url_match_and_available_copy_wins(self):
        file = self.video()
        self.report(file)
        self.report(self.root / 'gone' / 'other.mp4', status='missing_file',
                    platform='youtube', video_id='BaW_jenozKc')
        row = find_download(self.root, 'youtube', 'BaW_jenozKc', 'https://youtu.be/BaW_jenozKc?t=19')
        self.assertEqual(row['files'], [str(file)])
        self.assertEqual(row['availability'], 'available')

    def test_directory_named_mp4_and_non_mp4_report_cannot_be_available(self):
        directory = self.root / 'not-a-file.mp4'
        directory.mkdir()
        self.report(directory, platform='youtube', video_id='BaW_jenozKc')
        row = load_history(self.root)[0]
        self.assertEqual(row['availability'], 'missing')

    def test_ffmpeg_temp_mp4_is_not_a_completed_metadata_fallback(self):
        file = self.video()
        temporary_merge = file.with_name(file.stem + '.temp.mp4')
        file.rename(temporary_merge)
        self.assertEqual(load_history(self.root), [])
        (self.root / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        row = find_download(self.root, 'youtube', 'BaW_jenozKc', YT)
        self.assertEqual(row['availability'], 'missing')
        self.assertEqual(available_files(row), [])
        self.assertEqual(available_files({'files': [str(temporary_merge)]}), [])

    def test_failed_or_paused_final_named_mp4_is_not_success_without_a_success_report(self):
        for status in ('failed', 'paused', 'cancelled', 'processing'):
            with self.subTest(status=status):
                root = self.root / status
                file = self.video(root=root)
                self.report(file, root=root, status=status)
                self.assertEqual(load_history(root), [])
                (root / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
                row = find_download(root, 'youtube', 'BaW_jenozKc', YT)
                self.assertEqual(row['availability'], 'missing')
                self.assertEqual(available_files(row), [])

    def test_cancelled_mp4_cannot_be_opened_as_a_successful_download(self):
        file = self.video()
        self.assertEqual(available_files({'status': 'cancelled', 'files': [str(file)]}), [])

    def test_explicit_success_with_real_temp_ending_title_is_preserved(self):
        file = self.video(title='标题.temp')
        self.report(file, title='标题.temp')
        (self.root / 'archive.txt').write_text('youtube BaW_jenozKc\n', encoding='utf-8')
        history = load_history(self.root)
        self.assertEqual(len(history), 1, history)
        self.assertEqual(history[0]['availability'], 'available')
        self.assertEqual(history[0]['confirmed_files'], [str(file)])
        self.assertEqual(available_files(history[0]), [file])
        self.assertEqual(available_files({'status': 'downloaded', 'files': [str(file)]}), [file])

    def test_later_skip_does_not_hide_confirmed_real_temp_ending_title(self):
        file = self.video(title='标题.temp')
        self.report(file, title='标题.temp')
        self.report(file, status='skipped_archive', title='标题.temp')
        row = load_history(self.root)[0]
        self.assertEqual(row['availability'], 'available')
        self.assertEqual(available_files(row), [file])

    def test_existing_success_report_remains_valid_if_later_attempt_failed(self):
        file = self.video()
        self.report(file)
        self.report(file, status='failed')
        row = load_history(self.root)[0]
        self.assertEqual(row['availability'], 'available')
        self.assertEqual(available_files(row), [file])

    def test_bilibili_bv_av_aliases_match_with_same_stable_id_and_part(self):
        file = self.video(platform='bilibili', video_id='stable-cid', url=BILI)
        self.report(file, platform='bilibili', video_id='stable-cid', url=BILI, input=BILI)
        alias = 'https://www.bilibili.com/video/av170001?p=2'
        self.assertIsNotNone(find_download(self.root, 'bilibili', 'stable-cid', alias))
        self.assertIsNone(find_download(self.root, 'bilibili', 'stable-cid', alias.replace('p=2', 'p=1')))

    def flat_sidecar(self, name, video_id, *, confirmed=False, metadata_only=False):
        url = f'https://www.youtube.com/watch?v={video_id}'
        data = {'id': video_id, 'platform': 'youtube', 'webpage_url': url, 'title': '同名视频',
                'output_layout': 'flat', 'media_filename': name, 'media_confirmed': confirmed,
                'metadata_only': metadata_only, 'download_date': '2026-11-27'}
        self.write_json(self.root / 'metadata' / f'{video_id}.json', data)
        return url

    def test_shared_metadata_only_recovers_validated_video_from_its_exact_name(self):
        first = self.root / '同名视频.mp4'
        first.write_bytes(b'known complete')
        incomplete = self.root / '同名视频 [youtube_partial].mp4'
        incomplete.write_bytes(b'unverified')
        (self.root / '其他视频.mp4').write_bytes(b'unrelated')
        url = self.flat_sidecar(first.name, 'completed01', confirmed=True)
        self.flat_sidecar(incomplete.name, 'unfinished1')
        self.flat_sidecar(first.name, 'metadata001', confirmed=True, metadata_only=True)
        missing = self.flat_sidecar('同名视频 [youtube_missing].mp4', 'missing0001', confirmed=True)
        rows = load_history(self.root)
        self.assertEqual({row['video_id'] for row in rows}, {'completed01', 'missing0001'})
        self.assertEqual(available_files(find_download(self.root, 'youtube', 'completed01', url)), [first])
        self.assertEqual(find_download(self.root, 'youtube', 'missing0001', missing)['availability'], 'missing')

    def test_shared_metadata_and_report_merge_after_moving_a_download_root(self):
        file = self.root / '同名视频.mp4'
        file.write_bytes(b'complete')
        url = self.flat_sidecar(file.name, 'completed01', confirmed=True)
        old = self.root / 'old' / file.name
        self.report(old, output_layout='flat', media_filename=file.name, confirmed_files=[str(old)],
                    metadata=str(old.parent / 'metadata' / 'completed01.json'),
                    platform='youtube', video_id='completed01', url=url)
        rows = load_history(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(available_files(rows[0]), [file])

    def test_flat_no_metadata_report_recovers_video_and_shared_misses_stay_separate(self):
        file = self.root / '同名视频.mp4'
        file.write_bytes(b'complete')
        self.report(file, output_layout='flat', media_filename=file.name, metadata=None)
        self.report(self.root / '未完成.mp4', status='failed', metadata=None, directory=None)
        self.write_json(self.root / 'reports' / 'misses.json', {'mode': 'download', 'items': [
            {'status': 'missing_file', 'platform': 'youtube', 'video_id': video_id,
             'directory': str(self.root), 'output_layout': 'flat'}
            for video_id in ('missing0001', 'missing0002')]})
        rows = load_history(self.root)
        self.assertEqual(len(rows), 3)
        self.assertEqual(available_files(find_download(self.root, 'youtube', 'BaW_jenozKc', YT)), [file])
        self.assertTrue(all(row['availability'] == 'missing' and not row['files']
                            for row in rows if row['video_id'].startswith('missing')))
        self.assertFalse((self.root / 'metadata').exists())

    def test_sidecar_cannot_point_outside_its_download_directory(self):
        folder = self.root / 'nested'
        folder.mkdir()
        file = folder / '其他视频.mp4'
        file.write_bytes(b'unrelated')
        self.flat_sidecar(str(file), 'invalid0001', confirmed=True)
        self.flat_sidecar('nested/其他视频.mp4', 'invalid0002', confirmed=True)
        self.flat_sidecar('nested\\其他视频.mp4', 'invalid0003', confirmed=True)
        self.assertEqual(load_history(self.root), [])

    def test_new_folder_metadata_with_expected_file_does_not_claim_a_sibling(self):
        file = self.video()
        file.rename(file.with_name('其他视频.mp4'))
        self.write_json(file.parent / 'metadata.json', {
            'id': 'BaW_jenozKc', 'platform': 'youtube', 'webpage_url': YT,
            'output_layout': 'folder', 'media_filename': file.name, 'media_confirmed': True,
        })
        rows = load_history(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['availability'], 'missing')
        self.assertEqual(rows[0]['files'], [str(file)])


if __name__ == '__main__':
    unittest.main()
