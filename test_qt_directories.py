"""Qt entry points for selecting, opening and importing managed directories."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QPushButton

from path_manager import PathLocator, PathManager
from qt_app import VideoWorkbench, create_application
from qt_settings import QtSettings
from qt_shell import WorkbenchShell
from site_config import default_config, load_config, save_config


class ManagedDirectoriesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings_path = self.root / 'test-config.json'
        self.config = default_config()
        self.default_parent = self.root / 'Downloads'
        self.current = PathManager.for_parent(self.default_parent)
        self.current.ensure()
        self.busy_reason = ''
        self.changes = Mock(side_effect=self.change)
        self.import_data = Mock()
        self.import_finished = Mock()
        self.shell = WorkbenchShell(self.config, self.save)
        self.addCleanup(self.shell.deleteLater)
        self.addCleanup(self.shell.close)
        self.page = QtSettings(self.shell, root_dir=self.root, output_changed=Mock(), check_updates=Mock(),
                               update_reason=lambda: self.busy_reason, path_manager=lambda: self.current,
                               change_paths=self.changes, migrate_paths=self.import_data,
                               migration_finished=self.import_finished)
        self.shell.set_page('settings', '设置', '', self.page)
        self.page.select_category('download')

    def change(self, *, parent=None, reset=False):
        self.current = PathManager.for_parent(self.default_parent if reset else parent)
        self.current.ensure()
        return True

    def save(self):
        save_config(self.settings_path, self.config)
        return True

    def button(self, *, name):
        return next(button for button in self.page.findChildren(QPushButton)
                    if name in (button.accessibleName(), button.text()))

    def until(self, condition):
        deadline = time.monotonic() + 6
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_choose_one_parent_open_both_and_restore_defaults(self):
        parent = self.root / '新保存位置'
        self.assertEqual(self.page.output.text(), str(self.default_parent))
        self.assertTrue(self.page.output.isReadOnly())
        selectors = [control for control in self.page.findChildren(QPushButton) if control.text() == '更改目录']
        change, = selectors
        with patch('qt_settings.QFileDialog.getExistingDirectory', side_effect=['', str(parent)]) as choose:
            change.click()
            self.changes.assert_not_called()
            change.click()
        self.assertEqual(choose.call_args.args[2], str(self.default_parent))
        self.changes.assert_called_once_with(parent=parent)
        self.assertEqual(self.page.output.text(), str(parent))
        videos, data = parent / 'Videos', parent / 'VideoCollector_Data'
        self.assertIn(str(videos), self.page.output.toolTip())
        self.assertIn(str(data), self.page.output.toolTip())
        with patch('qt_settings.QDesktopServices.openUrl', return_value=True) as open_url:
            self.button(name='打开视频目录').click()
            self.button(name='打开数据目录').click()
        self.assertEqual([Path(call.args[0].toLocalFile()) for call in open_url.call_args_list], [videos, data])
        self.button(name='恢复默认路径').click()
        self.changes.assert_called_with(reset=True)
        self.assertEqual(self.page.output.text(), str(self.default_parent))

    def test_running_task_disables_changing_and_migration(self):
        self.busy_reason = '请等待当前下载完成。'
        self.page.update_actions()
        self.assertTrue(self.button(name='打开视频目录').isEnabled())
        for name in ('更改目录', '恢复默认路径', '导入旧目录管理数据'):
            button = self.button(name=name)
            self.assertFalse(button.isEnabled())
            self.assertEqual(button.toolTip(), self.busy_reason)
        with patch('qt_settings.QFileDialog.getExistingDirectory') as browse:
            self.page._choose_directory()
            self.page._choose_legacy_directory()
        browse.assert_not_called()
        self.changes.assert_not_called()
        self.import_data.assert_not_called()

    def test_migration_requires_confirmation_and_finishes_on_qt_thread(self):
        source = self.root / '旧版下载'
        source.mkdir()
        main_thread = threading.get_ident()
        worker_threads, completion_threads = [], []
        gate = threading.Event()
        self.addCleanup(gate.set)
        outcome = SimpleNamespace(copied=2, unchanged=1, archive_entries_added=4,
                                  conflicts=['同名报告.json'], errors=['旧文件不可读取'], video_roots=[source])

        def migrate(selected):
            self.assertEqual(selected, source)
            worker_threads.append(threading.get_ident())
            if not gate.wait(4):
                raise RuntimeError('Migration test did not release its worker')
            return outcome

        def finish(result):
            completion_threads.append(threading.get_ident())
            self.assertIs(result, outcome)

        self.import_data.side_effect = migrate
        self.import_finished.side_effect = finish
        with (
            patch('qt_settings.QFileDialog.getExistingDirectory', return_value=str(source)),
            patch('qt_settings.QMessageBox.question',
                  side_effect=[QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]),
        ):
            self.button(name='导入旧目录管理数据').click()
            self.import_data.assert_not_called()
            self.button(name='导入旧目录管理数据').click()
        self.assertTrue(self.page.migration_busy)
        self.assertFalse(self.button(name='更改目录').isEnabled())
        self.assertFalse(self.page.save_button.isEnabled())
        gate.set()
        self.until(lambda: not self.page.migration_busy and not self.page.workers_alive())
        self.import_data.assert_called_once_with(source)
        self.import_finished.assert_called_once_with(outcome)
        self.assertEqual(len(worker_threads), 1)
        self.assertNotEqual(worker_threads[0], main_thread)
        self.assertEqual(completion_threads, [main_thread])
        self.assertIn('已复制 2 项', self.page.migration_note.text())
        self.assertIn('同名报告.json', self.page.migration_note.text())
        self.assertIn('旧文件不可读取', self.page.migration_note.text())
        self.assertTrue(self.page.migration_note.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
        self.assertTrue(self.page.save_button.isEnabled())

    def test_subsequent_visit_reflects_path_changed_elsewhere(self):
        parent = self.root / '从采集页更改'
        self.page.select_category('appearance')
        self.current = PathManager.for_parent(parent)
        self.page.select_category('download')
        self.assertEqual(self.page.output.text(), str(parent))

    def test_collection_switch_from_legacy_paths_keeps_both_history_roots(self):
        locator = PathLocator(default_parent=self.default_parent, location_file=self.root / 'location.json')
        old = PathManager(self.root / '旧视频', self.root / '旧数据')
        old.ensure()
        save_config(old.settings, {**self.config, 'output_directory': str(old.video_dir)})
        original = old.settings.read_bytes()
        locator.save(old)
        self.enterContext(patch('qt_app.ROOT', self.root / 'Program'))
        window = VideoWorkbench(locator=locator)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.assertEqual(window.paths, old)
        self.assertFalse(window.settings_page.legacy_directory_note.isHidden())
        self.assertEqual(window.collection.output.text(), '')

        parent = self.root / '统一保存'
        parent.mkdir()
        with patch('qt_collection.QFileDialog.getExistingDirectory', return_value=str(parent)):
            window.collection.browse_output.click()
        paths = PathManager.for_parent(parent)
        self.assertEqual(window.paths, paths)
        self.assertEqual(locator.load(), paths)
        self.assertEqual(window.settings_page.output.text(), str(parent))
        self.assertEqual(window.collection.output.text(), str(parent))
        self.assertTrue(window.settings_page.legacy_directory_note.isHidden())
        self.assertEqual(window.workflow.settings().output, paths.video_dir)
        self.assertEqual(window.workflow.settings().data_directory, paths.data_dir)
        self.assertEqual(set(parent.iterdir()), {paths.video_dir, paths.data_dir})
        self.assertIn(str(old.video_dir), window.history_roots())
        self.assertIn(str(old.data_dir), window.history_data_roots())
        self.assertEqual(old.settings.read_bytes(), original)

    def test_cookie_import_and_default_refresh_path_use_data_location(self):
        old_source = self.root / 'cookie.txt'
        old_source.write_text('# Netscape HTTP Cookie File\n'
                              '.youtube.com\tTRUE\t/\tTRUE\t0\tfixture\tvalue\n', encoding='utf-8')
        with patch('qt_settings.QFileDialog.getOpenFileName', return_value=(str(old_source), '')):
            self.page._import_cookie('youtube')
        self.until(lambda: self.page.save_button.isEnabled() and not self.page.workers_alive())
        self.assertTrue(self.page.save())
        profile = load_config(self.settings_path)['sites']['youtube']
        imported = Path(profile['cookies'])
        self.assertEqual(imported.parent, self.current.cookies)
        self.assertTrue(imported.is_file())
        self.assertFalse((self.root / 'cookies').exists())

        self.page._apply_directory_changes(parent=self.root / '新位置')
        cookie = self.page._sites['youtube']
        cookie['cookies'].clear()
        cookie['cookie_auto_refresh'].setChecked(True)
        self.assertTrue(self.page.save())
        refreshed = load_config(self.settings_path)['sites']['youtube']['cookies']
        self.assertEqual(Path(refreshed), self.current.cookies / 'youtube.cookies.txt')
        self.assertTrue(imported.is_file())


if __name__ == '__main__':
    unittest.main()
