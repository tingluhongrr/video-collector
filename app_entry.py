"""Windows 打包入口；默认打开 GUI，诊断模式不显示窗口。"""
import json
import subprocess
import sys
import traceback
from pathlib import Path

if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()


import collector
from app_version import APP_VERSION


def self_test(output):
    result = {'frozen': collector.FROZEN, 'output_root': str(collector.ROOT), 'app_version': APP_VERSION}
    try:
        from media_downloader import EnsureMP4PP, VideoDownloader
        from segmented_downloader import SegmentedHttpFD
        from media_validation import validate_media
        result['mp4_processor'] = EnsureMP4PP.__name__
        result['segment_downloader'] = SegmentedHttpFD.__name__
        result['media_validation'] = callable(validate_media)
        import yt_dlp
        from updater import current_version
        result['yt_dlp_version'] = current_version()
        result['yt_dlp_path'] = yt_dlp.__file__
        result['default_download_directory'] = str(collector.DEFAULT_OUTPUT)
        from yt_dlp.extractor import gen_extractor_classes
        from yt_dlp_ejs.yt.solver import core, lib
        import requests
        result['requests'] = requests.__version__
        # yt-dlp-ejs exposes JS data via importlib.resources.
        result['ejs'] = bool(core() and lib())
        result['extractors'] = [ie.ie_key() for ie in gen_extractor_classes()
                                if ie.ie_key() in {'Youtube', 'BiliBili', 'Douyin'}]
        with VideoDownloader({'quiet': True}) as ydl:
            result['douyin_compatibility'] = type(ydl.get_info_extractor('Douyin')).__module__ == 'douyin_extractor'
            result['bilibili_cdn_fallback'] = type(ydl.get_info_extractor('BiliBili')).__module__ == 'bilibili_extractor'
        for label, executable, flag in [('ffmpeg', collector.find_ffmpeg(), '-version'),
                                         ('node', collector.find_node(), '--version')]:
            if not executable:
                raise RuntimeError(f'{label} missing')
            completed = subprocess.run([executable, flag], capture_output=True, text=True,
                                       check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            result[label] = {'path': executable, 'version': completed.stdout.splitlines()[0]}
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        import PySide6
        from cover_cache import CoverCache
        from dpi_awareness import per_monitor_v2, window_dpi
        from path_manager import PathLocator
        from qt_app import VideoWorkbench, create_application
        from qt_documents import DOCUMENTS, read_document
        from localization import LANGUAGES, resolve_language
        from PySide6.QtCore import QLocale
        from site_config import default_config, load_config

        application = create_application()
        result['default_language'] = resolve_language('default', collector.ROOT, QLocale.system().name())
        result['offline_documents'] = {
            locale: all(len(read_document(collector.ROOT, kind, locale).strip()) > 150 for kind in DOCUMENTS)
            for locale in LANGUAGES
        }
        with TemporaryDirectory(prefix='workbench-startup-', dir=Path(output).resolve().parent) as temporary:
            path = Path(temporary)
            config = default_config()
            config['completion_notifications'] = False
            config['appearance']['motion'] = 'reduced'
            managed = not path.resolve().is_relative_to(collector.ROOT.resolve())
            if managed:
                locator = PathLocator(default_parent=path / 'Downloads', location_file=path / 'location.json')
                window = VideoWorkbench(locator=locator, config=config)
                paths = window.paths
                result['managed_storage'] = (paths.video_dir.parent == paths.data_dir.parent
                                             and paths.video_dir.is_dir() and paths.data_dir.is_dir()
                                             and paths.settings.is_file()
                                             and window.workflow.settings().data_directory == paths.data_dir
                                             and not any(paths.video_dir.iterdir()))
            else:
                window = VideoWorkbench(root_dir=path, config=config, cover_cache=CoverCache(path / 'covers'))
            window.show()
            application.processEvents()
            handle = SimpleNamespace(winfo_id=lambda: int(window.winId()))
            result['framework'] = 'PySide6 ' + PySide6.__version__
            result['dpi'] = {'window_dpi': window_dpi(handle), 'per_monitor_v2': per_monitor_v2(handle),
                             'device_pixel_ratio': window.devicePixelRatioF()}
            result['window_title'] = window.windowTitle()
            result['about_version'] = window.about_version.text()
            result['version_labels'] = (f'v{APP_VERSION}' in result['window_title']
                                        and result['about_version'] == f'视频采集器 v{APP_VERSION}')
            result['pages'] = {}
            for page in ('collect', 'queue', 'history', 'data', 'settings', 'about'):
                window.navigate(page)
                application.processEvents()
                result['pages'][page] = window.stack.currentWidget().isVisible()
            window.show_settings_category('plan')
            application.processEvents()
            result['download_plan'] = (window.settings_page.name_preview.text().endswith('.mp4')
                                       and window.workflow.settings().minimum_quality == 0)
            window.show_download_settings()
            controls = {'create_video_folder': window.settings_page.create_video_folder,
                        'save_cover': window.settings_page.save_cover,
                        'save_metadata': window.settings_page.save_metadata}
            defaults = {name: control.isChecked() for name, control in controls.items()}
            for name, control in controls.items():
                control.setChecked(not defaults[name])
            saved = load_config(window.config_path)
            download_settings = window.workflow.settings()
            result['download_file_management'] = {
                'defaults': defaults,
                'saved': {name: saved[name] for name in controls},
                'forwarded': {name: getattr(download_settings, name) for name in controls},
            }
            result['window_icon'] = not window.windowIcon().isNull()
            result['icon_resource'] = (collector.RESOURCE_ROOT / 'assets' / 'video-collector.ico').is_file()
            result['themes'] = []
            for mode in ('light', 'dark', 'system'):
                config['theme'] = mode
                window.apply_appearance()
                if window.metrics.mode != mode or (mode != 'system' and window.metrics.dark != (mode == 'dark')):
                    raise RuntimeError(f'{mode} theme failed')
                result['themes'].append(mode)
            config['appearance'].update(density='compact', scale=135, material='solid')
            window.apply_appearance()
            result['scale'] = window.metrics.scale
            result['window_size'] = [window.width(), window.height()]
            window.navigate('collect')
            application.processEvents()
            result['material_fallback'] = not window.metrics.glass_enabled
            result['reduced_motion'] = not window.metrics.animations_enabled
            window.sidebar_toggle.click()
            application.processEvents()
            result['icon_sidebar'] = bool(config['layout']['sidebar_collapsed']
                                          and window.sidebar.width() == window.metrics.px(64))
            window.sidebar_toggle.click()
            window.download_strip.toggle.click()
            result['collapsible_progress'] = (config['layout']['progress_collapsed']
                                               and not window.download_strip.scroll.isVisible())
            window.download_strip.toggle.click()
            result['four_pane_layout'] = (all(size > 0 for size in window.collection.columns.sizes())
                                          and window.collection.vertical_split.sizes()[1] > 0)
            tools = window.collection.open_tools('presets')
            application.processEvents()
            result['desktop_controls'] = {
                'video_tools': bool(window.collection.tools_button.text()) and tools.tabs.count() == 4,
                'presets': tools.mode == 'presets' and tools.presets.choice.count() >= 4,
                'floating_ball_off': not window.settings_page.floating_ball.isChecked() and not window.floating_ball.isVisible(),
                'navigation': list(window.nav_buttons) == ['collect', 'queue', 'history', 'logs', 'data', 'theme', 'settings', 'about'],
                'data_dashboard': 'videos' in window.data_page.stats and 'data' not in window.settings_page._pages,
                'preflight': bool(window.collection.check_button.text() and window.history.recover_button.text()),
                'retry': not window.transfer.retry_all_button.isEnabled(),
                'clipboard_off': not window.settings_page.clipboard_links.isChecked() and not window.clipboard_offer.urls,
                'tray_off': not window.settings_page.tray_after_download.isChecked(),
                'speed': window.transfer.speed_chart.isHidden() and window.download_strip.speed_chart.isHidden(),
                'space': bool(window.disk_space.text()),
            }
            tools.reject()
            from dataclasses import replace
            from queue_store import QueueStore
            queue_file = path / 'diagnostic-queue.sqlite3'
            link = 'https://www.youtube.com/watch?v=BaW_jenozKc'
            base = replace(window.workflow.settings(), download=True, quality='720')
            row = dict(url=link, preview={'title': '队列自检', 'url': link}, quality='720',
                       state='download_waiting')
            QueueStore(queue_file).save({'example': row}, {'example': base})
            opened = QueueStore(queue_file).load(base)
            result['queue_persistence'] = (len(opened) == 1 and opened[0][1]['state'] == 'paused'
                                           and opened[0][2].quality == '720' and opened[0][2].output == base.output)
            window.history.cancel_refresh()
            window.workflow.close()
            from PySide6.QtCore import QEventLoop, QTimer
            while not window.workers_done():
                loop = QEventLoop()
                QTimer.singleShot(20, loop.quit)
                loop.exec()
            window.close()
            application.processEvents()
        result['gui'] = 'ok'
        file_management = result['download_file_management']
        result['ok'] = (len(result['extractors']) == 3 and result['ejs']
                        and all(result['offline_documents'].values())
                        and result['douyin_compatibility'] and result['bilibili_cdn_fallback']
                        and result['media_validation'] and result['version_labels'] and result['scale'] == 135
                        and result['window_icon'] and all(result['pages'].values()) and result['download_plan']
                        and result['queue_persistence']
                        and result['material_fallback'] and result['reduced_motion']
                        and result['icon_sidebar'] and result['collapsible_progress']
                        and result['four_pane_layout'] and all(result['desktop_controls'].values())
                        and (not managed or result['managed_storage'])
                        and file_management['defaults'] == {'create_video_folder': False, 'save_metadata': True, 'save_cover': True}
                        and file_management['saved'] == file_management['forwarded']
                        == {'create_video_folder': True, 'save_metadata': False, 'save_cover': False})
    except Exception:
        result.update(ok=False, error=traceback.format_exc())
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['ok'] else 1


def notification_test(output):
    """发送明确标注为测试的完成提醒，不下载视频。"""
    from tempfile import TemporaryDirectory
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QSystemTrayIcon
    from qt_app import VideoWorkbench, create_application
    from site_config import default_config

    application = create_application()
    with TemporaryDirectory(prefix='workbench-notify-', dir=Path(output).resolve().parent) as temporary:
        window = VideoWorkbench(root_dir=temporary, config=default_config())
        available = QSystemTrayIcon.isSystemTrayAvailable() and QSystemTrayIcon.supportsMessages()
        result = {'frozen': collector.FROZEN, 'ok': available, 'test_only': True,
                  'tray_support': available}
        if available:
            window.tray.show()
            window.tray.showMessage('视频采集器 · 测试', '演示通知，没有下载视频。')
            QTimer.singleShot(8000, application.quit)
            application.exec()
            window.tray.hide()
        window.close()
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == '--version':
        print(f'VideoCollector v{APP_VERSION}')
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == '--self-test':
        raise SystemExit(self_test(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == '--auth-test':
        try:
            from auth_selftest import run_auth_selftest
            output = Path(sys.argv[2]).resolve()
            result = run_auth_selftest(output.parent)
        except Exception:
            result = {'ok': False, 'error': traceback.format_exc()}
        Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        raise SystemExit(0 if result['ok'] else 1)
    if len(sys.argv) == 3 and sys.argv[1] == '--preview-test':
        try:
            from preview_selftest import run_preview_selftest
            output = Path(sys.argv[2]).resolve()
            result = run_preview_selftest(output.parent)
        except Exception:
            result = {'ok': False, 'synthetic_metadata': True, 'real_local_http': True,
                      'error': traceback.format_exc()}
        Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        raise SystemExit(0 if result['ok'] else 1)
    if len(sys.argv) == 3 and sys.argv[1] == '--integration-test':
        try:
            from packaged_selftest import run_packaged_selftest
            output = Path(sys.argv[2]).resolve()
            result = run_packaged_selftest(output.parent)
        except Exception:
            result = {'ok': False, 'error': traceback.format_exc()}
        Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        raise SystemExit(0 if result['ok'] else 1)
    if len(sys.argv) == 3 and sys.argv[1] == '--encoding-test':
        try:
            from encoding_selftest import run_encoding_selftest
            output = Path(sys.argv[2]).resolve()
            result = run_encoding_selftest(output.parent)
        except Exception:
            result = {'ok': False, 'error': traceback.format_exc()}
        Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        raise SystemExit(0 if result['ok'] else 1)
    if len(sys.argv) == 3 and sys.argv[1] == '--notification-test':
        raise SystemExit(notification_test(sys.argv[2]))
    if len(sys.argv) > 1 and sys.argv[1] == '--cli':
        sys.argv.pop(1)
        raise SystemExit(collector.main(persist_log=True))
    from qt_app import main
    raise SystemExit(main())
