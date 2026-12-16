"""Exercise the actual Qt workbench entry, adaptive layouts and media flow."""
import copy
import ctypes
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenuBar, QSystemTrayIcon
from yt_dlp import YoutubeDL

import collector
from cover_cache import CoverCache
from qt_app import VideoWorkbench, create_application
from site_config import DEFAULT_LAYOUT, default_config, load_config
from test_segmented_integration import TestServer

URL = 'https://www.youtube.com/watch?v=BaW_jenozKc'


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_application()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='video-workbench-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = default_config()
        self.config['appearance']['motion'] = 'reduced'
        self.config['completion_notifications'] = False
        self.config['output_directory'] = str(self.directory / 'downloads')
        self.window = VideoWorkbench(root_dir=self.directory, config=self.config,
                                     cover_cache=CoverCache(self.directory / 'covers'))
        self.addCleanup(self.close_workbench)
        self.window.show()
        self.application.processEvents()

    def close_workbench(self):
        self.window.history.cancel_refresh()
        self.window.workflow.close()
        self.until(self.window.workers_done)
        self.window.close()
        self.window.deleteLater()
        self.application.processEvents()

    def until(self, condition, seconds=18):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.application.processEvents()
            if condition():
                return
            QTest.qWait(15)
        self.fail('workbench condition timed out')

    def test_live_append_filter_priority_and_paused_reopen(self):
        from test_live_queue import entry, report, URLS

        def transfer(*args, stop, **kwargs):
            stop.wait(12)
            return report('paused')

        def preview(url, *args, **kwargs):
            return dict(entry(URLS.index(url))['preview'], thumbnail=None)

        w = self.window
        flow, view, page = w.workflow, w.collection, w.transfer
        flow.items['first'] = entry(0)
        flow.changed.emit()
        with patch('qt_workflow.run_download', side_effect=transfer) as worker, \
                patch('qt_workflow.preview_video', side_effect=preview):
            view.all_button.click()
            self.until(lambda: worker.called and flow.downloads['first']['state'] == 'download_active')
            w.navigate('queue')
            page.add_task.click()
            self.assertEqual(w.active_page, 'collect')
            self.assertTrue(view.parse.isEnabled())
            view.links.setPlainText(URLS[1] + '\n' + URLS[2])
            view.parse.click()
            self.until(lambda: len(flow.items) == 3 and all(row.get('preview') for row in flow.items.values()))
            self.assertEqual(len(flow.downloads), 1)
            self.assertEqual(view.all_button.text(), '全部追加')
            view.all_button.click()
            self.assertEqual(len(flow.downloads), 3)
            self.assertFalse(view.all_button.isEnabled())
            w.navigate('queue')
            page.state_filter.setCurrentIndex(1)
            self.assertEqual(page.table.rowCount(), 2)
            page.table.selectRow(1)
            page.moves['first'].click()
            self.assertEqual([flow.downloads[k]['url'] for k in flow.waiting_keys()], [URLS[2], URLS[1]])
            page.pause.click()
            self.until(lambda: not flow.running)
            self.assertEqual(page.table.rowCount(), 3)
            flow.close()
            reopened = VideoWorkbench(root_dir=self.directory, config=self.config,
                                      cover_cache=CoverCache(self.directory / 'covers'))
            self.addCleanup(reopened.deleteLater)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.active_page, 'queue')
            self.assertEqual(reopened.transfer.pause.text(), '继续下载')
            self.assertEqual(reopened.workflow.restored_count, 3)
            self.assertFalse(reopened.workflow.running)
            self.assertEqual(worker.call_count, 1)

    def test_plan_tab_preview_persistence_and_estimate_scope(self):
        window, page = self.window, self.window.settings_page
        flow, view = window.workflow, window.collection
        window.show_settings_category('plan')
        self.assertIn('示例预览', page.name_preview.text())
        self.assertFalse(page.quality_policy.isEnabled())
        page._set_choice(page.name_preset, '')
        page.name_template.setText('../{title}')
        self.assertFalse(page.save())
        self.assertEqual(flow.settings().filename_template, '{title}')
        page.name_template.setText('{author} - {title} [{quality}{fps}]')
        self.assertIn('4K60FPS', page.name_preview.text())
        page._set_choice(page.minimum_quality, 1080)
        page._set_choice(page.quality_policy, 'ask')
        self.assertTrue(page.quality_policy.isEnabled())
        self.assertTrue(page.save())
        self.assertEqual(load_config(window.config_path)['minimum_quality'], 1080)
        self.assertEqual(flow.settings().quality_policy, 'ask')
        window.navigate('collect')
        for key, height in (('a', 1080), ('b', 720)):
            fmt = {'height': height, 'width': 1920, 'fps': 30, 'bytes': 2**20, 'transcode': True}
            flow.items[key] = {'url': URL, 'quality': 'best', 'preview': {
                'url': URL, 'title': key, 'uploader': '作者', 'plans': {'editing': [fmt]},
                'qualities': [dict(fmt, label=str(height))]}}
        flow.changed.emit()
        view.table.selectRow(0)
        self.assertIn('作者 - a [1080p30FPS].mp4', view.filename_preview.text())
        self.assertIn('约 1.0 MB', view.download.toolTip())
        self.assertIn('预计转码 1 项', view.plan_summary.toolTip())
        self.assertIn('1 项待确认', view.all_button.toolTip())
        with patch.object(window.disk_space, 'available', return_value=100):
            view.update_plan()
            self.assertIn('空间可能不足', view.plan_summary.toolTip())
        for item in flow.items.values():
            item['download_result'] = {'status': 'downloaded', 'confirmed_files': ['作者 - a [2].mp4']}
        view.update_plan()
        self.assertTrue(view.plan_summary.isHidden())
        self.assertEqual(view.filename_preview.text(), '已保存  作者 - a [2].mp4')
        view.mode.setCurrentIndex(1)
        self.assertTrue(view.plan_summary.isHidden())
        self.assertTrue(view.filename_preview.isHidden())

    def test_pending_quality_decision_keeps_window_open_and_continues_queue(self):
        window, flow = self.window, self.window.workflow
        self.config.update(minimum_quality=1080, quality_policy='ask', tray_after_download=True)
        for key in ('low', 'other'):
            flow.items[key] = {'url': URL, 'preview': {'url': URL, 'title': key}}
        def result(status):
            return {'counts': {status: 1}, 'items': [{'status': status, 'hint': '720p'}]}
        with patch('qt_workflow.run_download', side_effect=[result('quality_pending'), result('downloaded')]):
            self.assertTrue(flow.start_download(list(flow.items)))
            self.until(lambda: not flow.running)
        self.assertTrue(window.isVisible())
        self.assertEqual(window.active_page, 'queue')
        self.assertEqual(flow.downloads['other']['state'], 'downloaded')
        self.assertEqual(window.transfer.keys(), ['low'])
        self.assertEqual(flow.failed_downloads(), [])
        self.assertTrue(window.transfer.skip_quality.isEnabled())
        window.transfer.skip_quality.click()
        self.assertEqual(flow.downloads['low']['state'], 'quality_skipped')
        self.assertNotIn('待确认画质', window.download_strip.heading.toolTip())
        self.assertTrue(window.transfer.accept_quality.isHidden())

    def test_compact_layout_keeps_plan_and_download_actions_accessible(self):
        window, view = self.window, self.window.collection
        window.apply_window_preset('small')
        window.config['appearance']['scale'] = 135
        window.apply_appearance()
        self.until(view.compact_tabs.isVisible)
        for index, pane in enumerate((view.settings_view, view.preview_view, view.detail_view)):
            view.compact_tabs.setCurrentIndex(index)
            self.until(pane.isVisible)
            self.assertTrue(view.download.isVisible())
            self.assertLess(view.footer.geometry().bottom(), view.right_pane.height())
        window.config['appearance']['scale'] = 100
        window.apply_appearance()
        window.apply_window_preset('standard')
        self.until(view.compact_tabs.isHidden)
        self.assertTrue(view.preview_view.isVisible() and view.detail_view.isVisible() and view.settings_view.isVisible())

    def test_pages_appearance_geometry_and_preferences(self):
        original = self.window.size()
        for theme, density, scale in [('dark', 'spacious', 150), ('light', 'compact', 80),
                                      ('system', 'standard', 115)]:
            self.config['theme'] = theme
            self.config['appearance'].update(density=density, scale=scale)
            self.window.apply_appearance()
            self.assertEqual(self.window.size(), original)
            self.assertEqual(self.window.metrics.scale, scale)
            self.assertEqual(self.window.metrics.density, density)
            if theme == 'system':
                self.assertEqual(self.window.metrics.dark, self.application.styleHints().colorScheme() == Qt.ColorScheme.Dark)
            else:
                self.assertEqual(self.window.metrics.dark, theme == 'dark')
            for key in ('collect', 'queue', 'history', 'settings', 'about'):
                self.window.nav_buttons[key].click()
                self.application.processEvents()
                self.assertEqual(self.window.active_page, key)
                self.assertGreater(self.window.stack.currentWidget().viewport().height(), 100)
        for key in ('small', 'large', 'extra_large', 'fit', 'standard'):
            self.window.apply_window_preset(key)
            self.application.processEvents()
            self.assertTrue(self.window.screen().availableGeometry().contains(self.window.frameGeometry()))
        self.window.apply_window_preset('custom', 1000, 660)
        self.window.persist_window()
        saved = load_config(self.directory / 'settings.json')
        self.assertEqual(saved['theme'], 'system')
        self.assertEqual(saved['appearance']['scale'], 115)
        self.assertEqual(saved['window']['width'], self.window.width())
        self.window.showMaximized()
        self.application.processEvents()
        self.window.persist_window()
        self.assertTrue(load_config(self.directory / 'settings.json')['window']['maximized'])
        self.window.reset_appearance()
        self.application.processEvents()
        self.assertFalse(self.window.isMaximized())
        self.assertEqual(self.window.metrics.scale, 100)
        self.assertEqual(self.window.metrics.density, 'standard')
        self.assertEqual(load_config(self.directory / 'settings.json')['output_directory'], self.config['output_directory'])

    def test_file_management_applies_immediately_and_blocks_metadata_only_when_disabled(self):
        window = self.window
        settings = window.settings_page
        collection = window.collection
        workflow = window.workflow
        window.show_settings_category('download')
        self.assertTrue(settings.create_video_folder.isVisible())
        self.assertTrue(settings.save_metadata.isVisible())
        self.assertFalse(settings.create_video_folder.isChecked())
        self.assertTrue(settings.save_metadata.isChecked())

        settings.output.setText(str(self.directory / '待保存目录'))
        settings.output.setModified(True)
        folder = settings.create_video_folder
        QTest.mouseClick(folder, Qt.MouseButton.LeftButton, pos=QPoint(10, folder.height() // 2))
        settings.save_metadata.setFocus()
        QTest.keyClick(settings.save_metadata, Qt.Key.Key_Space)
        saved = load_config(self.directory / 'settings.json')
        self.assertTrue(saved['create_video_folder'])
        self.assertFalse(saved['save_metadata'])
        self.assertEqual(saved['output_directory'], str(self.directory / 'downloads'))
        request = workflow.settings()
        self.assertTrue(request.create_video_folder)
        self.assertFalse(request.save_metadata)
        self.assertEqual(collection.mode.itemText(0), '视频 + 封面')

        window.navigate('collect')
        workflow.items['file-test'] = {'url': URL, 'preview': {'url': URL, 'title': '测试视频'}}
        workflow.changed.emit()
        collection.table.selectRow(0)
        self.assertTrue(collection.download.isEnabled())
        collection.mode.setCurrentIndex(1)
        self.assertFalse(collection.download.isEnabled())
        self.assertIn('保存视频元数据', collection.download.toolTip())
        self.assertFalse(workflow.start_download(['file-test']))
        self.assertFalse(workflow.running)

        with patch.object(window, 'save_preferences', return_value=False):
            settings.save_metadata.click()
        self.assertFalse(settings.save_metadata.isChecked())
        self.assertFalse(workflow.settings().save_metadata)
        settings.save_metadata.click()
        self.assertTrue(load_config(self.directory / 'settings.json')['save_metadata'])
        self.assertTrue(collection.download.isEnabled())
        self.assertEqual(collection.mode.itemText(0), '视频 + 信息 + 封面')

        settings.save_metadata.click()
        reopened = VideoWorkbench(root_dir=self.directory)
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.settings_page.create_video_folder.isChecked())
        self.assertFalse(reopened.settings_page.save_metadata.isChecked())
        self.assertEqual(reopened.collection.mode.currentText(), '视频 + 封面')

    def test_sidebar_entry_points_and_persisted_layout(self):
        window, layout = self.window, self.config['layout']
        self.assertIsNone(window.findChild(QMenuBar))
        page = window.collection
        self.until(lambda: page.columns.sizes()[0] > 100 and window.shell_splitter.sizes()[0] > 100)
        original_buttons = tuple(window.nav_buttons.values())
        window.shell_splitter.moveSplitter(229, 1)
        expected_width = layout['sidebar_width']
        self.assertGreater(expected_width, 200)
        window.sidebar_toggle.click()
        self.assertTrue(layout['sidebar_collapsed'])
        self.assertEqual(window.sidebar.width(), window.metrics.px(64))
        self.assertTrue(all(not button.text() and button.toolTip() for button in original_buttons))
        window.nav_buttons['about'].click()
        self.assertTrue(window.nav_buttons['about'].isChecked())
        self.assertEqual(window.active_page, 'about')
        window.sidebar_toggle.click()
        self.assertFalse(layout['sidebar_collapsed'])
        self.assertEqual(window.sidebar.width(), expected_width)
        window.nav_buttons['collect'].click()
        window.activateWindow()
        page.links.setFocus()
        self.application.processEvents()
        QTest.keyClick(page.links, Qt.Key.Key_S,
                       Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        # Qt 6.8 leaves a synthetic Shift modifier active after this chord.
        QTest.keyRelease(page.links, Qt.Key.Key_Shift)
        self.assertTrue(layout['sidebar_collapsed'])
        self.assertEqual(tuple(window.nav_buttons.values()), original_buttons)
        window.sidebar_toggle.click()

        QTest.qWait(70)
        page.columns.moveSplitter(round(page.columns.width() * .58), 1)
        page.preview_split.moveSplitter(180, 1)
        page.vertical_split.moveSplitter(page.vertical_split.height() - 142, 1)
        expanded = dict(layout)
        self.assertNotEqual(expanded['workspace_left_percent'], DEFAULT_LAYOUT['workspace_left_percent'])
        self.assertNotEqual(expanded['preview_height'], DEFAULT_LAYOUT['preview_height'])
        window.download_strip.toggle.click()
        self.assertTrue(layout['progress_collapsed'])
        self.assertFalse(window.download_strip.scroll.isVisible())
        self.assertEqual(layout['progress_height'], expanded['progress_height'])
        window.sidebar_toggle.click()
        page.persist_layout()
        saved = load_config(self.directory / 'settings.json')
        self.assertEqual(saved['layout'], layout)
        reopened = VideoWorkbench(root_dir=self.directory, cover_cache=CoverCache(self.directory / 'reopen-covers'))
        self.addCleanup(reopened.close)
        reopened.show()
        QTest.qWait(150)
        self.assertEqual(reopened.config['layout'], layout)
        self.assertEqual(reopened.sidebar.width(), reopened.metrics.px(64))
        self.assertFalse(reopened.download_strip.scroll.isVisible())
        reopened.download_strip.toggle.click()
        self.assertTrue(reopened.download_strip.scroll.isVisible())
        reopened.reset_appearance()
        self.assertEqual(reopened.config['layout'], DEFAULT_LAYOUT)
        self.assertEqual(reopened.config['output_directory'], self.config['output_directory'])

    def test_clipboard_requires_explicit_opt_in_and_acceptance(self):
        w = self.window
        offer, settings = w.clipboard_offer, w.settings_page
        self.assertFalse(offer._listening)
        self.assertFalse(settings.clipboard_links.isChecked())
        offer.offer(URL)
        self.assertFalse(offer.urls)
        w.show_settings_category('general')
        settings.clipboard_links.click()
        self.assertTrue(load_config(w.config_path)['clipboard_links'])
        self.assertFalse(offer.urls)
        w.collection.links.setPlainText('我的草稿')
        text = '分享 https://youtu.be/BaW_jenozKc\n' + URL + '\nhttps://invalid.test/user?other=private'
        with patch.object(w.workflow, 'start_preview') as start:
            with patch('qt_clipboard.QApplication.clipboard') as source:
                source.return_value.mimeData.return_value.text.return_value = text
                offer._schedule()
                self.until(offer.isVisible)
            self.assertEqual(offer.urls, (URL,))
            start.assert_not_called()
            w.workflow.running = True
            offer.refresh()
            self.assertFalse(offer.add.isEnabled())
            w.workflow.running = False
            offer.refresh()
            offer.add.click()
            start.assert_called_once_with(URL, automatic=True)
            self.assertEqual(w.collection.links.toPlainText(), '我的草稿')
            self.assertFalse(offer.isVisible())
            self.assertEqual(w.active_page, 'collect')
            self.assertFalse(w.workflow.downloads)
            w.workflow.items['existing'] = {'url': URL}
            offer.offer(text)
            self.assertFalse(offer.urls)
            offer.offer('https://not-supported.test/video/1234')
            self.assertFalse(offer.urls)
            offer.offer('https://www.douyin.com/video/123456')
            offer.dismiss.click()
            self.assertFalse(offer.urls)
            offer.offer('BV1nx411u79K')
            self.assertTrue(offer.urls)
            settings.clipboard_links.click()
            self.assertFalse(offer.urls)
            self.assertFalse(offer._listening)
            self.assertFalse(load_config(w.config_path)['clipboard_links'])

    def test_general_switches_rollback_and_tray_persistence(self):
        w = self.window
        w.show_settings_category('general')
        page = w.settings_page
        self.assertFalse(page.tray_after_download.isChecked())
        with patch.object(w, 'save_preferences', return_value=False):
            page.clipboard_links.click()
            self.assertFalse(page.clipboard_links.isChecked())
            self.assertFalse(w.clipboard_offer._listening)
            w.download_strip.notifications.click()
            self.assertFalse(w.download_strip.notifications.isChecked())
        page.tray_after_download.click()
        self.assertTrue(load_config(w.config_path)['tray_after_download'])
        page.notifications.click()
        self.assertTrue(w.download_strip.notifications.isChecked())
        w.download_strip.notifications.click()
        self.assertFalse(page.notifications.isChecked())
        self.assertFalse(load_config(w.config_path)['completion_notifications'])

    def test_tray_only_hides_successful_video_batches_and_restores_without_notification(self):
        w = self.window
        w.config['tray_after_download'] = True
        batch = {'mode': 'video', 'counts': {'downloaded': 1}, 'output': str(self.directory)}
        with patch('qt_app.QSystemTrayIcon.isSystemTrayAvailable', return_value=False):
            w.batch_finished(batch)
            self.assertTrue(w.isVisible())
            self.assertIn('托盘不可用', w.status_label.toolTip())
        with patch('qt_app.QSystemTrayIcon.isSystemTrayAvailable', return_value=True):
            for changes in ({'mode': 'metadata'}, {'stopped': True}, {'paused': True},
                            {'counts': {'downloaded': 1, 'failed': 1}}, {'counts': {'skipped_archive': 1}},
                            {'counts': {'downloaded': 1, 'cancelled': 1}}):
                w.batch_finished({**batch, **changes})
                self.assertTrue(w.isVisible())
            w.tray_timer.start()
            w.batch_finished(batch)
            self.assertFalse(w.isVisible())
            self.assertTrue(w.tray.isVisible())
            self.assertFalse(w.tray_timer.isActive())
            w.hide_notification_icon()
            self.assertTrue(w.tray.isVisible())
            w.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
            self.assertTrue(w.isVisible())
            self.assertFalse(w.tray.isVisible())
            w.minimize_after_download(batch)
            w.tray_menu.actions()[0].trigger()
            self.assertTrue(w.isVisible())
            self.assertFalse(w.tray.isVisible())

    def test_queue_retry_button_and_unique_batch_message(self):
        w = self.window
        flow = w.workflow
        page = w.transfer
        w.navigate('queue')
        self.assertFalse(page.retry_all_button.isEnabled())
        flow.items['one'] = {'url': URL, 'preview': {'url': URL, 'title': '示例'}}
        failure = {'counts': {'failed': 1}, 'items': [{'status': 'failed', 'error': 'timeout'}]}
        success = {'counts': {'downloaded': 1}, 'items': [{'status': 'downloaded'}]}
        with patch('qt_workflow.run_download', side_effect=[failure, success]):
            flow.start_download(['one'])
            self.until(lambda: not flow.running)
            page.table.clearSelection()
            self.assertTrue(page.retry_all_button.isEnabled())
            page.retry_all_button.click()
            self.assertFalse(page.retry_all_button.isEnabled())
            self.until(lambda: not flow.running)
        w.navigate('collect')
        self.assertEqual(w.download_strip.heading.toolTip(), flow.status)
        self.assertEqual(w.download_strip.detail.toolTip(), '')
        self.assertNotIn(flow.status, w.status_label.toolTip())
        self.assertEqual(w.download_strip.progress.value(), 100)
        self.assertFalse(page.retry_all_button.isEnabled())

    def test_disk_and_chart_handle_low_space_unknown_and_real_samples(self):
        w = self.window
        self.until(lambda: w.disk_space.free is not None)
        disk = w.disk_space
        disk.timer.stop()
        self.assertIn(str(w.workflow.output), disk.toolTip())
        disk.free = 512 * 1024 * 1024
        disk.render_space()
        self.assertIn('空间偏低', disk.text())
        disk.free = None
        disk.render_space()
        self.assertIn('—', disk.text())
        self.assertNotIn('偏低', disk.text())
        chart = w.transfer.speed_chart
        w.navigate('queue')
        chart.refresh([(0, 500), (1, 1200), (1.6, 800), (5, 1024)], True)
        self.application.processEvents()
        self.assertTrue(chart.isVisible())
        self.assertEqual(chart.peak, 1200)
        self.assertFalse(chart.grab().isNull())
        chart.refresh([], False)
        self.assertTrue(chart.isHidden())

    def test_segment_progress_replaces_meter_and_preserves_control_height(self):
        w = self.window
        strip, flow = w.download_strip, w.workflow
        flow.items['one'] = {'url': URL, 'preview': {'url': URL, 'title': '分段测试'}}
        flow.downloads['one'] = dict(flow.items['one'], state='download_active', status='下载中')
        flow.running, flow.task_kind = True, 'download'
        try:
            for parts in ([{'downloaded': 3, 'total': 5}] * 4, []):
                flow._handle_progress({'key': 'one', 'stage': 'downloading', 'speed': 1024,
                                       'downloaded': 12, 'total': 20, 'collector_segments': parts})
                flow.changed.emit()
                QTest.qWait(50)
                self.assertEqual(strip.segments.isVisible(), bool(parts))
                self.assertEqual(strip.progress.isVisible(), not parts)
                self.assertTrue(strip.speed_chart.isVisible())
                self.assertEqual(strip.scroll.verticalScrollBar().maximum(), 0)
        finally:
            flow.running, flow.task_kind = False, None

    def test_general_preferences_reject_malformed_legacy_flags(self):
        path = self.directory / 'legacy.json'
        path.write_text('{"clipboard_links":"yes", "tray_after_download":1}', encoding='utf-8')
        cfg = load_config(path)
        self.assertFalse(cfg['clipboard_links'])
        self.assertFalse(cfg['tray_after_download'])

    def test_existing_navigation_and_preview_playback_routes(self):
        window = self.window
        self.assertEqual(tuple(window.nav_buttons), ('collect', 'queue', 'history', 'logs', 'data', 'theme', 'settings', 'about'))
        window.nav_buttons['settings'].click()
        self.assertEqual(window.active_page, 'settings')
        page = window.settings_page
        for key in ('sites', 'updates'):
            self.assertTrue(page.select_category(key))
            self.assertEqual(page.tabs.tabData(page.tabs.currentIndex()), key)
            self.assertTrue(page._pages[key].isVisible())
        self.assertTrue(page.update_button.isVisible())
        window.nav_buttons['logs'].click()
        self.assertTrue(window._logs_dialog.isVisible())
        window._logs_dialog.close()
        window.theme_actions['dark'].trigger()
        self.assertTrue(window.metrics.dark)
        window.navigate('collect')
        item = {'url': URL, 'preview': {'url': URL, 'title': 'Routing example', 'qualities': []}}
        window.workflow.items['preview'] = item
        window.workflow.changed.emit()
        self.until(lambda: window.collection.table.rowCount() == 1)
        window.collection.table.selectRow(0)
        self.until(window.collection.open_source.isEnabled)
        with patch('qt_collection.QDesktopServices.openUrl', return_value=True) as launch:
            window.collection.open_source.click()
        self.assertEqual(launch.call_args.args[0].toString(), URL)
        self.assertFalse(window.collection.play_file.isEnabled())
        path = self.directory / 'example.mp4'
        path.write_bytes(b'file routing fixture')
        item['download_result'] = {'status': 'downloaded', 'files': [str(path)]}
        window.workflow.changed.emit()
        with patch('qt_collection.os.startfile') as launch_file:
            window.collection.play_file.click()
        launch_file.assert_called_once_with(str(path))
        self.assertEqual(window.transfer.table.rowCount(), 0)

    def test_automatic_import_cover_dedup_queue_and_actual_http(self):
        ffmpeg = collector.find_ffmpeg()
        self.assertIsNotNone(ffmpeg)
        fixture = self.directory / 'fixture.mp4'
        subprocess.run([ffmpeg, '-nostdin', '-loglevel', 'error', '-f', 'lavfi',
                        '-i', 'testsrc2=size=64x64:rate=5:duration=0.6', '-pix_fmt', 'yuv420p',
                        '-c:v', 'libx264', str(fixture)], check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        media = fixture.read_bytes()
        padding = 3 * 1024 * 1024
        server = TestServer(supports_range=True, delay=0.012)
        self.addCleanup(server.close)
        server.payload = media + padding.to_bytes(4, 'big') + b'free' + bytes(padding - 8)
        art = self.directory / 'cover.png'
        Image.new('RGB', (180, 102), '#356482').save(art)
        preview = {'url': URL, 'id': 'workbench-test', 'title': '真实回环传输样本', 'uploader': 'fixture',
                   'duration': 0.6, 'platform': 'youtube', 'thumbnail': 'https://example.test/cover.png',
                   'description': 'Test fixture', 'qualities': [{'label': '64p', 'height': 64}]}
        extracted = {'id': 'workbench-test', 'title': preview['title'], 'extractor_key': 'Youtube',
                     'extractor': 'youtube', 'formats': [{'format_id': 'b', 'url': server.url, 'ext': 'mp4',
                                                         'height': 64, 'vcodec': 'avc1', 'acodec': 'none'}]}

        # Only the remote extractor and thumbnail are fixtures. Local HTTP bytes, dispatch,
        # range/fallback logic, verification, persisted history and Qt presentation are real.
        def foreground_engine(url, settings, *, pause, stop, emit, progress_emit):
            with patch.object(YoutubeDL, 'extract_info', return_value=copy.deepcopy(extracted)):
                return collector.collect(url, settings, emit=emit, stop=stop, progress_emit=progress_emit)

        snapshots = []
        workflow = self.window.workflow
        workflow.changed.connect(lambda: snapshots.append(dict(workflow.progress)) if workflow.progress else None)
        with patch('qt_workflow.preview_video', return_value=preview) as extract, \
                patch('qt_workflow.thumbnail_bytes', return_value=art.read_bytes()), \
                patch('qt_workflow.run_download', side_effect=foreground_engine):
            self.window.collection.links.setPlainText(URL + '\nhttps://youtu.be/BaW_jenozKc')
            self.until(lambda: workflow.items and next(iter(workflow.items.values())).get('cover'))
            self.assertEqual(extract.call_count, 1)
            self.assertEqual(self.window.collection.table.rowCount(), 1)
            self.assertIsNotNone(self.window.collection.cover.pixmap())
            self.assertEqual(self.window.transfer.table.rowCount(), 0)
            self.assertEqual(self.window.download_strip.heading.text(), '暂无下载任务')
            self.window.collection.download.click()
            self.assertEqual(self.window.active_page, 'collect')
            self.assertEqual(self.window.transfer.table.rowCount(), 1)
            self.assertNotEqual(self.window.download_strip.heading.text(), '暂无下载任务')
            self.until(lambda: not workflow.running)
        row = next(iter(workflow.items.values()))['download_result']
        self.assertEqual(row['status'], 'downloaded', row)
        self.assertGreaterEqual(server.max_active, 2)
        self.assertEqual(Path(row['files'][0]).read_bytes(), server.payload)
        self.assertTrue(any(event.get('collector_transfer_mode') == 'segmented' for event in snapshots))
        self.assertIn('100%', self.window.transfer.table.item(0, 2).text())
        self.window.navigate('history')
        self.until(lambda: not self.window.history.workers_alive())
        self.assertTrue(Path(row['report_path']).is_file() if 'report_path' in row
                        else list((self.directory / 'downloads' / 'reports').glob('*.json')))

    @unittest.skipUnless(os.name == 'nt', 'Windows display diagnostic')
    def test_native_dpi_with_manifest_context(self):
        hwnd = int(self.window.winId())
        get_dpi = ctypes.windll.user32.GetDpiForWindow
        get_dpi.argtypes = [ctypes.c_void_p]
        get_dpi.restype = ctypes.c_uint
        dpi = get_dpi(hwnd)
        self.assertGreaterEqual(dpi, 96)
        self.assertAlmostEqual(self.window.devicePixelRatioF(), dpi / 96, places=2)
