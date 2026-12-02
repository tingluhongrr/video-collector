"""Exercise the managed storage contract on real directories."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from path_manager import PathLocator, PathManager
from site_config import load_config, managed_config, save_config


class PathManagerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.installation = self.root / 'Program'
        self.installation.mkdir()
        self.locator = PathLocator(default_parent=self.root / 'Downloads',
                                   location_file=self.root / 'profile' / 'directory-location.json')

    def test_default_directories_are_siblings_and_created_on_first_use(self):
        paths = self.locator.load()
        self.assertFalse(paths.video_dir.exists())
        self.assertEqual(paths.video_dir.parent, paths.data_dir.parent)
        self.assertEqual(paths.storage_parent, self.root / 'Downloads')
        self.assertEqual((paths.video_dir.name, paths.data_dir.name), ('Videos', 'VideoCollector_Data'))
        paths.ensure(install_dir=self.installation)
        self.assertEqual(list(paths.video_dir.iterdir()), [])
        self.assertTrue(all(directory.is_dir() for directory in (paths.config, paths.reports, paths.logs)))
        self.assertFalse(paths.metadata.exists())
        self.assertEqual(list(self.installation.iterdir()), [])

    def test_legacy_independent_locations_can_be_loaded(self):
        paths = PathManager(self.root / 'Films', self.root / 'Management')
        paths.ensure(install_dir=self.installation)
        save_config(paths.settings, {'output_directory': str(paths.video_dir)})
        self.locator.save(paths)
        self.assertEqual(self.locator.load(), paths)
        self.assertIsNone(paths.storage_parent)
        self.assertEqual(json.loads(self.locator.location_file.read_text(encoding='utf-8')),
                         {'data_directory': str(paths.data_dir)})
        second_video = PathManager(self.root / 'MoreFilms', paths.data_dir)
        second_video.ensure()
        save_config(second_video.settings, {'output_directory': str(second_video.video_dir)})
        self.assertEqual(self.locator.load(), second_video)
        self.assertTrue(paths.video_dir.exists())

    def test_selected_parent_survives_missing_preferences(self):
        parent = self.root / '自选保存位置'
        paths = PathManager.for_parent(parent)
        paths.ensure(install_dir=self.installation)
        self.locator.save(paths)
        self.assertEqual(self.locator.load(), paths)
        self.assertEqual(paths.storage_parent, parent)

    def test_rejects_overlapping_folders_before_any_write(self):
        for paths in (PathManager(self.root / 'Videos', self.root / 'Videos'),
                      PathManager(self.root / 'Videos', self.root / 'Videos' / 'Data'),
                      PathManager(self.root / 'Videos', self.installation / 'Data')):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                paths.ensure(install_dir=self.installation)
        self.assertFalse((self.root / 'Videos').exists())
        self.assertFalse((self.installation / 'Data').exists())

    def test_old_settings_can_be_read_without_changing_original_file(self):
        old = PathManager.legacy(self.installation)
        previous_videos = self.root / 'EarlierDownloads'
        save_config(old.settings, {'theme': 'dark', 'output_directory': str(previous_videos),
                                  'create_video_folder': True, 'save_metadata': False})
        original = old.settings.read_bytes()
        paths = self.locator.load()
        config = managed_config(paths, self.installation)
        self.assertEqual(config['theme'], 'dark')
        self.assertTrue(config['create_video_folder'])
        self.assertFalse(config['save_metadata'])
        self.assertIn(str(previous_videos), config['history_directories'])
        self.assertEqual(config['output_directory'], str(paths.video_dir))
        paths.ensure()
        save_config(paths.settings, config)
        self.assertEqual(load_config(paths.settings)['history_directories'], config['history_directories'])
        self.assertEqual(old.settings.read_bytes(), original)

    def test_invalid_directory_gives_an_actionable_error(self):
        file = self.root / 'file'
        file.write_text('existing', encoding='utf-8')
        paths = PathManager(file, self.root / 'Data')
        with self.assertRaisesRegex(OSError, '无法写入目录'):
            paths.ensure()
        self.assertEqual(file.read_text(encoding='utf-8'), 'existing')


if __name__ == '__main__':
    unittest.main()
