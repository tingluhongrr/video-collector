"""Production Qt entry and main-thread integration for VideoCollector."""
import ctypes
import copy
from datetime import datetime, timezone
import os
import sys
from pathlib import Path
import uuid

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QLocale, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
    QGridLayout, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QSystemTrayIcon, QVBoxLayout, QWidget,
)

from app_version import APP_VERSION
from localization import activate, resolve_language, tr
from collector import ROOT
from cover_cache import CoverCache
from dpi_awareness import prepare_windows_dpi
from log_ui import message_level
from path_manager import PathLocator, PathManager
from persistence import atomic_json
from qt_collection import CollectionPage, button, card, label
from qt_documents import DOCUMENTS, DocumentDialog, open_project
from qt_clipboard import ClipboardOffer
from qt_floating import FloatingBall
from qt_progress import ProgressStrip
from qt_transfer import TransferPage
from qt_history import QtHistory, _read_hidden
from qt_monitor import DiskSpace
from qt_settings import QtSettings
from qt_shell import GlassSurface, WorkbenchShell
from qt_workflow import Workflow
from site_config import load_config, managed_config, save_config
from updater import current_version


def create_application():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    prepare_windows_dpi()
    if os.name == 'nt':
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('VideoCollector.Desktop')
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName('VideoCollector')
    app.setApplicationDisplayName('VideoCollector')
    app.setApplicationVersion(APP_VERSION)
    app.setStyle('Fusion')
    return app


class VideoWorkbench(WorkbenchShell):
    def __init__(self, *, root_dir=None, config=None, cover_cache=None, locator=None, startup=False):
        self.root_dir = Path(root_dir) if root_dir is not None else ROOT
        self.locator = (locator or PathLocator()) if root_dir is None else None
        self.paths = self.locator.load() if self.locator else None
        legacy = PathManager.legacy(self.root_dir)
        self.config_path = self.paths.settings if self.paths else legacy.settings
        self._is_closing = False
        self.media_dialog = None
        self._logs_dialog = None
        self._log_text = None
        self._log_query = None
        self._log_level = None
        self._configuration_writable = self.paths is not None or config is None or self.root_dir != ROOT
        self._log_write_failed = False
        if self.paths:
            self.paths.ensure(install_dir=ROOT)
            if config is None:
                config = managed_config(self.paths, ROOT)
            if not self.config_path.is_file():
                save_config(self.config_path, config)
        elif config is None:
            config = load_config(self.config_path)
        if startup:
            activate(resolve_language(config.get('ui_language'), self.root_dir, QLocale.system().name()))
        super().__init__(config, self._save)
        self.workflow = Workflow(config, cover_cache=cover_cache, paths=self.paths,
                                 queue_path=legacy.download_queue if self.root_dir != ROOT else None,
                                 directory_busy=lambda: getattr(getattr(self, 'settings_page', None),
                                                                'storage_busy', False))
        if not self.paths and self.root_dir != ROOT and not config.get('output_directory'):
            self.workflow.output = self.root_dir / 'downloads'
        self.workflow.directory_changed.connect(self._save)
        self.workflow.status_changed.connect(self.set_status)
        self.workflow.batch_finished.connect(self.batch_finished)
        self.workflow.update_finished.connect(self.update_finished)
        self.workflow.log_added.connect(self.append_log)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip('VideoCollector')
        self.tray.messageClicked.connect(self.raise_window)
        self.tray.activated.connect(self.tray_activated)
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction(tr('显示主窗口'), self.raise_window)
        self.tray_menu.addAction(tr('退出 VideoCollector'), self.quit_from_tray)
        self.tray.setContextMenu(self.tray_menu)
        self._in_tray = False
        self.tray_timer = QTimer(self, interval=30000, singleShot=True)
        self.tray_timer.timeout.connect(self.hide_notification_icon)
        self.clipboard_offer = ClipboardOffer(self, self.workflow)
        self.disk_space = DiskSpace(self, self.workflow)
        self.download_strip = ProgressStrip(self, self.workflow, lambda: self.navigate('queue'))
        self.download_strip.notifications_changed.connect(self.change_notifications)
        self.collection = CollectionPage(self, self.workflow, self.show_download_settings,
                                         progress_strip=self.download_strip)
        self.disk_space.changed.connect(self.collection.update_plan)
        self.transfer = TransferPage(self, self.workflow, self.show_logs)
        self.settings_page = QtSettings(self, root_dir=self.root_dir, output_changed=self.change_output,
                                        check_updates=self.workflow.start_update, update_reason=self.history_busy_reason,
                                        **({'path_manager': lambda: self.paths,
                                            'change_paths': self.change_directories,
                                            'migrate_paths': self.migrate_directories,
                                            'migration_finished': self.finish_migration} if self.paths else {}))
        self.settings_page.file_preferences_changed.connect(self.collection.update_selection)
        self.settings_page.plan_changed.connect(self.workflow.refresh_plan)
        self.settings_page.general_changed.connect(self.general_changed)
        self.settings_page.migration_busy_changed.connect(self.workflow.changed.emit)
        self.history = QtHistory(self, root_dir=self.root_dir, roots=self.history_roots,
                                 add_root=self.workflow.remember_directory, redownload=self.redownload_history,
                                 busy_reason=self.history_busy_reason,
                                 data_roots=self.history_data_roots if self.paths else None,
                                 hidden_path=self.paths.hidden if self.paths else None)
        if self.paths:
            self.history.hidden.update(_read_hidden(legacy.hidden))
        self.workflow.changed.connect(self.history.update_actions)
        self.workflow.changed.connect(self.settings_page.update_actions)
        self.set_page('collect', tr('视频采集'), '', self.collection)
        self.set_page('queue', tr('下载队列'), tr('可随时追加视频，调整等待顺序。未完成的任务会保留到下次启动。'), self.transfer)
        self.set_page('history', tr('下载历史'), tr('查找下载记录与本地视频。'), self.history)
        self.data_page = self.settings_page.data_page
        self.set_page('data', tr('数据管理'), tr('查看当前视频目录的磁盘占用，管理本机缓存和日志。'), self.data_page)
        self.set_page('settings', tr('设置'), tr('管理外观、窗口、保存位置和站点连接。'), self.settings_page)
        self.set_page('about', tr('关于'), '', self.make_about_page())
        self.set_navigation_action('logs', self.show_logs)
        self.page_changed.connect(self.page_selected)
        self.floating_ball = FloatingBall(self)
        self.destroyed.connect(self.floating_ball.deleteLater)
        self.set_status(self.workflow.status)
        if self.workflow.paused_jobs or self.workflow.pending_quality():
            self.navigate('queue')
        self.poll_timer = QTimer(self, interval=80)
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start()

    def make_about_page(self):
        pane = QWidget()
        root = QVBoxLayout(pane)
        root.setContentsMargins(0, 0, 0, 0)
        panel, body = card()
        root.addWidget(panel)
        root.addStretch(1)
        self.about_version = label(tr('视频采集器 v{0}').format(APP_VERSION), 'section')
        self.component_version = label('yt-dlp ' + current_version())
        info = label(tr('作者 汀鹭鸿\n支持哔哩哔哩、YouTube 和抖音的视频采集和视频信息整理。'))
        for widget in (self.about_version, info, self.component_version):
            body.addWidget(widget)
        body.addWidget(label(tr('软件和下载所得视频仅限非商业用途。允许个人按许可条件非商业分发。'), 'body'))
        body.addWidget(label('LicenseRef-VideoCollector-NonCommercial-1.0'))
        self.reader = DocumentDialog(self, ROOT)
        links = QGridLayout()
        for i, (key, name) in enumerate(DOCUMENTS.items()):
            links.addWidget(button(tr(name), lambda checked=False, k=key: self.reader.display(k)), i // 3, i % 3)
        links.addWidget(button(tr('组件更新'), lambda: self.show_settings_category('updates')), 1, 2)
        links.addWidget(button(tr('项目主页'), lambda: open_project(self)), 2, 0)
        links.addWidget(button(tr('查看最新版本'), lambda: open_project(self, releases=True)), 2, 1)
        body.addLayout(links)
        body.addWidget(label(tr('文档可离线阅读。项目主页和最新版本将在浏览器中打开 GitHub。')))

        def arrange():
            px = self.metrics.px
            body.setContentsMargins(px(18), px(16), px(18), px(16))
            body.setSpacing(px(10))

        self.appearance_changed.connect(arrange)
        arrange()
        return pane

    def _save(self):
        if not self._configuration_writable:
            return True
        try:
            save_config(self.config_path, self.config)
        except OSError:
            self.set_status(tr('设置保存失败。请检查配置目录的写入权限。'))
            return False
        if hasattr(self, 'download_strip'):
            self.download_strip.sync_notifications()
        return True

    def show_settings_category(self, category):
        if category == 'data':
            return self.navigate('data')
        self.navigate('settings')
        self.settings_page.select_category(category)

    def show_download_settings(self):
        self.show_settings_category('download')

    def change_notifications(self, enabled):
        self.settings_page.notifications.setChecked(enabled)
        self.download_strip.sync_notifications()

    def general_changed(self, key, enabled):
        if key == 'clipboard_links':
            self.clipboard_offer.listen(enabled)
        elif key == 'floating_ball':
            self.floating_ball.set_enabled(enabled)

    def change_output(self, path):
        if self.paths:
            return self.change_directories(parent=path)
        self.workflow.output = Path(path)
        self.collection.refresh_output()
        if self.active_page == 'history':
            self.history.refresh()
        return True

    def change_directories(self, *, parent=None, reset=False):
        if reason := self.settings_page.directory_busy_reason():
            self.set_status(reason)
            return False
        current = self.paths
        try:
            proposed = self.locator.defaults if reset else PathManager.for_parent(parent)
            if proposed.storage_parent is None:
                raise ValueError(tr('默认位置的子目录指向其他位置。请选择一个保存文件夹。'))
        except (OSError, RuntimeError, ValueError) as exc:
            self.set_status(tr('无法识别目录。{0}').format(exc))
            return False
        if proposed == current:
            return True
        config = copy.deepcopy(self.config)
        for field, directory in (('history_directories', current.video_dir),
                                 ('history_data_directories', current.data_dir)):
            roots = config.setdefault(field, [])
            if str(directory) not in roots:
                roots.append(str(directory))
        config['output_directory'] = str(proposed.video_dir)
        try:
            proposed.ensure(install_dir=ROOT)
            if proposed.data_dir != current.data_dir and proposed.settings.is_file():
                # Keep a distinct copy before making the selected location active.
                previous = proposed.config / f'settings.previous-{uuid.uuid4().hex}.json'
                with previous.open('xb') as backup:
                    backup.write(proposed.settings.read_bytes())
            hidden = self.history.hidden | _read_hidden(proposed.hidden)
            if hidden:
                atomic_json(proposed.hidden, {'hidden': sorted(hidden)})
            save_config(proposed.settings, config)
            if proposed.data_dir != current.data_dir:
                self.locator.save(proposed)
        except (OSError, RuntimeError, ValueError) as exc:
            self.set_status(tr('目录设置未生效。{0}').format(exc))
            return False
        self.config.clear()
        self.config.update(config)
        self.paths, self.config_path = proposed, proposed.settings
        self.workflow.set_paths(proposed)
        self.history.hidden_path, self.history.hidden = proposed.hidden, hidden
        self._log_write_failed = False
        self.collection.output.setModified(False)
        self.collection.refresh_output()
        self.settings_page.refresh_directories()
        if self.active_page == 'history':
            self.history.refresh()
        self.set_status(self.workflow.status if self.workflow.restored_count or self.workflow.queue_warning
                        else tr('目录设置已保存。'))
        return True

    def migrate_directories(self, source):
        from migration import migrate_legacy
        return migrate_legacy(Path(source), self.paths)

    def finish_migration(self, result):
        for directory in result.video_roots:
            self.workflow.remember_directory(directory)
        self.history.hidden.update(_read_hidden(self.paths.hidden))
        self.history.refresh()

    def history_roots(self):
        if self.paths:
            return list(dict.fromkeys([str(self.paths.video_dir), *self.config.get('history_directories', [])]))
        if self.root_dir != ROOT:
            return list(dict.fromkeys([str(self.workflow.output), *self.config.get('history_directories', [])]))
        return self.workflow.history_roots()

    def history_data_roots(self):
        return list(dict.fromkeys([str(self.paths.data_dir), *self.config.get('history_data_directories', [])]))

    def history_busy_reason(self):
        if self._is_closing:
            return tr('程序正在关闭。')
        if self.workflow.running or self.workflow.paused_jobs:
            return tr('请等待当前任务完成，或继续已暂停的下载。')
        if getattr(getattr(self, 'settings_page', None), 'storage_busy', False):
            if self.settings_page.data_page.cleaning:
                return tr('正在清理…')
            return tr('正在复制旧目录数据，请等待迁移完成。')
        return ''

    def redownload_history(self, row):
        self.workflow.redownload_history(row)
        if self.workflow.running:
            self.navigate('queue')

    def page_selected(self, key):
        if key == 'history':
            self.history.refresh()

    def poll(self):
        self.workflow.poll()
        if self._is_closing and self.workers_done():
            self.close()

    def workers_done(self):
        return self.workflow.can_close and not self.settings_page.workers_alive() and not self.history.workers_alive()

    def update_finished(self, _result):
        self.component_version.setText('yt-dlp ' + current_version())

    def log_matches(self, message):
        query = self._log_query.text().strip().casefold()
        level = self._log_level.currentData()
        return (not query or query in message.casefold()) and (not level or level == message_level(message))

    def append_log(self, message):
        if self.paths and not self._log_write_failed:
            try:
                self.paths.logs.mkdir(parents=True, exist_ok=True)
                logfile = self.paths.logs / (datetime.now().strftime('%Y-%m-%d') + '.log')
                if logfile.is_symlink():
                    raise OSError(tr('日志路径是链接'))
                with logfile.open('a', encoding='utf-8') as stream:
                    stream.write(f'{datetime.now(timezone.utc).isoformat()} {message}\n')
            except OSError:
                self._log_write_failed = True
                self.set_status(tr('无法写入运行日志。请检查数据目录权限。'))
        if self._log_text is not None and self.log_matches(message):
            self._log_text.appendPlainText(message)

    def refresh_logs(self):
        if self._log_text is not None:
            self._log_text.setPlainText('\n'.join(message for message in self.workflow.logs if self.log_matches(message)))

    def clear_logs(self):
        self.workflow.logs.clear()
        self.refresh_logs()
        self.set_status(tr('已清空当前日志视图，磁盘上的日志文件仍保留。'))

    def export_logs(self):
        path, _ = QFileDialog.getSaveFileName(self._logs_dialog, tr('导出任务日志'), 'VideoCollector-log.txt',
                                               tr('文本文件 (*.txt)'))
        if path:
            try:
                Path(path).write_text('\n'.join(self.workflow.logs), encoding='utf-8-sig')
                self.set_status(tr('日志已导出。'))
            except OSError as exc:
                QMessageBox.warning(self._logs_dialog, tr('无法导出日志'), str(exc))

    def show_logs(self):
        if self._logs_dialog is not None:
            self._logs_dialog.raise_()
            self._logs_dialog.activateWindow()
            return
        dialog = self._logs_dialog = QDialog(self)
        dialog.setWindowTitle(tr('任务日志'))
        layout = QVBoxLayout(dialog)
        self._log_query = QLineEdit()
        self._log_query.setPlaceholderText(tr('搜索日志'))
        self._log_query.setClearButtonEnabled(True)
        self._log_level = QComboBox()
        for description, level in [(tr('全部级别'), None), (tr('错误'), 'error'), (tr('警告'), 'warning'), (tr('普通信息'), 'info')]:
            self._log_level.addItem(description, level)
        filters = GlassSurface(self, 'toolbar')
        filter_controls = QHBoxLayout(filters)
        px = self.metrics.px
        filter_controls.setContentsMargins(px(9), px(7), px(9), px(7))
        filter_controls.addWidget(self._log_query, 1)
        filter_controls.addWidget(self._log_level)
        layout.addWidget(filters)
        self._log_text = QPlainTextEdit(dialog)
        self._log_text.setReadOnly(True)
        self._log_text.document().setMaximumBlockCount(2500)
        layout.addWidget(self._log_text)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        actions.button(QDialogButtonBox.StandardButton.Close).setText(tr('关闭'))
        actions.addButton(button(tr('清空视图'), self.clear_logs), QDialogButtonBox.ButtonRole.ActionRole)
        actions.addButton(button(tr('导出日志'), self.export_logs), QDialogButtonBox.ButtonRole.ActionRole)
        actions.rejected.connect(dialog.close)
        layout.addWidget(actions)
        visible = self.screen().availableGeometry()
        dialog.resize(max(240, min(self.metrics.px(660), visible.width() - 48)),
                      max(180, min(self.metrics.px(430), visible.height() - 64)))
        self._log_query.textChanged.connect(self.refresh_logs)
        self._log_level.currentIndexChanged.connect(self.refresh_logs)
        self.refresh_logs()

        def release(_result):
            self._log_text = self._log_query = self._log_level = None
            self._logs_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(release)
        self.show_popup(dialog)

    def show_popup(self, dialog):
        if not self.metrics.animations_enabled:
            dialog.show()
            return
        dialog.setWindowOpacity(0.86)
        animation = QPropertyAnimation(dialog, b'windowOpacity', dialog)
        animation.setStartValue(0.86)
        animation.setEndValue(1.0)
        animation.setDuration(135)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        dialog.show()
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def raise_window(self):
        if self._is_closing:
            return
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        if self._in_tray:
            self._in_tray = False
            self.tray.hide()

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.raise_window()

    def hide_notification_icon(self):
        if not self._in_tray:
            self.tray.hide()

    def quit_from_tray(self):
        self.raise_window()
        self.close()

    def minimize_after_download(self, batch):
        counts = batch.get('counts', {})
        if (not self.config.get('tray_after_download') or batch.get('mode') != 'video'
                or self.workflow.preview_busy or self.workflow.queue_warning
                or any(item.get('added_during_download') and key not in self.workflow.downloads
                       for key, item in self.workflow.items.items())
                or self.workflow.pending_quality()
                or batch.get('stopped') or batch.get('paused') or not counts.get('downloaded')
                or any(v for k, v in counts.items() if k not in ('downloaded', 'skipped_archive', 'duplicate'))
                or QApplication.activeModalWidget() is not None or self._logs_dialog is not None):
            return
        if not QSystemTrayIcon.isSystemTrayAvailable() or self.tray.icon().isNull():
            self.set_status(tr('系统托盘不可用，已保留主窗口。'))
            return
        self.tray_timer.stop()
        self.tray.show()
        if self.tray.isVisible():
            self._in_tray = True
            self.hide()

    def batch_finished(self, batch):
        if not self._is_closing and self.active_page == 'history':
            self.history.refresh()
        if self._is_closing:
            return
        if batch.get('paused'):
            self.set_status(tr('任务已暂停，已下载的内容会保留。'))
            return
        paths = batch.get('outputs', ())
        location = batch['output'] if len(paths) <= 1 else tr('{0} 个目录，可在下载队列查看').format(len(paths))
        if batch['counts'].get('quality_pending'):
            self.set_status(tr('有视频未达到最低画质，请在下载队列选择按可用画质下载或跳过。'))
            self.navigate('queue')
            self.transfer.state_filter.setCurrentIndex(0)
            self.transfer.refresh()
            pending = self.workflow.pending_quality()
            if pending and pending[0] in self.transfer._rows:
                self.transfer.table.selectRow(self.transfer._rows.index(pending[0]))
        elif batch['counts'].get('failed'):
            self.set_status(tr('可在下载队列查看错误原因并重试。') if batch.get('mode') == 'video'
                            else tr('请在运行日志中查看信息保存失败的原因。'))
        elif batch.get('stopped'):
            self.set_status(tr('任务已停止，未完成的文件已保留。'))
        elif batch['counts'].get('missing_file'):
            self.set_status(tr('原文件未找到，可选择对应任务重新下载。'))
        elif batch['counts'].get('quality_skipped'):
            self.set_status(tr('有视频未达到最低画质，已跳过。详情可在下载队列查看。'))
        elif batch.get('mode') == 'video':
            self.set_status(tr('保存位置  ') + location)
        else:
            self.set_status(tr('已处理视频信息，可在数据目录查看任务报告。'))
        self.minimize_after_download(batch)
        if not self.config.get('completion_notifications', True):
            return
        title = tr('任务已取消') if batch.get('stopped') else tr('视频采集任务结果')
        message = self.workflow.status + tr('\n保存位置 ') + location
        if QSystemTrayIcon.isSystemTrayAvailable() and QSystemTrayIcon.supportsMessages():
            self.tray.show()
            self.tray.showMessage(title, message)
            if not self._in_tray:
                self.tray_timer.start()
        elif not self._in_tray:
            notice = QMessageBox(QMessageBox.Icon.Information, title, message,
                                 QMessageBox.StandardButton.Ok, self)
            notice.setModal(False)
            notice.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            timeout = QTimer(notice, interval=9500, singleShot=True)
            timeout.timeout.connect(notice.close)
            timeout.start()
            self.show_popup(notice)

    def closeEvent(self, event):
        if not self._is_closing:
            if self.workflow.running and self.workflow.task_kind in ('download', 'metadata'):
                message = (tr('退出会暂停下载并保留队列，下次启动可继续。') if self.workflow.task_kind == 'download'
                           else tr('退出将停止本次信息保存，已保存的信息会保留。'))
                if self.workflow.queue_warning:
                    message = self.workflow.queue_warning + tr(' 仍要退出吗？')
                answer = QMessageBox.question(self, tr('退出 VideoCollector'),
                                              message,
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                              QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
            self._is_closing = True
            if self.media_dialog:
                self.media_dialog.reject()
            self.floating_ball.hide()
            self.clipboard_offer.listen(False)
            self.disk_space.timer.stop()
            self.tray_timer.stop()
            self.history.cancel_refresh()
            self.workflow.close()
        if not self.workers_done():
            self.set_status(tr('正在关闭，等待后台任务结束。'))
            event.ignore()
            return
        self.poll_timer.stop()
        self.collection.persist_layout()
        self.tray.hide()
        super().closeEvent(event)


def main():
    app = create_application()
    try:
        window = VideoWorkbench(startup=True)
    except (OSError, ValueError) as exc:
        QMessageBox.critical(None, tr('无法打开 VideoCollector 数据目录'), str(exc))
        return 1
    window.show()
    return app.exec()
