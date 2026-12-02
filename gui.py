"""中文桌面界面：链接 → 视频预览 → 选择画质 → 下载。"""
import io
import copy
import os
import queue
import threading
import time
import uuid
from collections import OrderedDict
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageDraw, ImageOps, ImageTk
from collector import (DEFAULT_OUTPUT, ROOT, RESOURCE_ROOT, UPDATE_NOTICE, Settings, collect, error_hint, parse_inputs,
                       preview_video, thumbnail_bytes)
from updater import current_version, update_latest
from site_config import download_file_preferences, load_config, managed_config, save_config
from path_manager import PathManager, load_paths
from settings_ui import SiteSettings
from completion_notifications import DesktopNotifier
from download_task import run_download
from app_version import APP_NAME, APP_VERSION
from dpi_awareness import create_root
from security_logging import redact_sensitive
from cover_cache import CoverCache, video_identity
from preview_tasks import PreviewScheduler
from preview_workflow import fetch_preview_cover, fetch_preview_info, missing_preview_fields
from history_ui import HistoryWindow, open_history_file, locate_history_file, available_files

from batch_workflow import BatchWorkflow, STATUSES
from workspace_ui import WorkspaceUI
from log_ui import LogWindow
from ui_theme import FONT, apply_theme, get_palette, register_native, apply_native_theme
PLATFORMS = {'bilibili': '哔哩哔哩', 'youtube': 'YouTube', 'douyin': '抖音'}



def duration_text(seconds):
    if seconds is None:
        return '—'
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{hours}:{minutes:02}:{seconds:02}' if hours else f'{minutes:02}:{seconds:02}'


def size_text(value):
    if value is None:
        return '大小未知'
    return f'{value / 1048576:.1f} MB' if value < 1073741824 else f'{value / 1073741824:.2f} GB'


class App(WorkspaceUI, BatchWorkflow):
    AUTO_PARSE_DELAY_MS = 650

    def __init__(self, root, *, cover_cache=None, paths=None):
        self.root = root
        self.paths = paths
        self.storage = paths or PathManager.legacy(ROOT)
        if os.name == 'nt':
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('VideoCollector.Desktop')
            root.iconbitmap(default=str(RESOURCE_ROOT / 'assets' / 'video-collector.ico'))
        self.app_icon = tk.PhotoImage(file=str(RESOURCE_ROOT / 'assets' / 'video-collector-window.png'))
        root.iconphoto(True, self.app_icon)
        root.title(f'{APP_NAME} v{APP_VERSION} · 视频工作台')
        width = min(1240, max(960, root.winfo_screenwidth() - 80))
        height = min(840, max(600, root.winfo_screenheight() - 120))
        root.geometry(f'{width}x{height}')
        root.minsize(960, 600)
        self.events, self.stop = queue.Queue(), threading.Event()
        self.pause = threading.Event()
        self.task_kind, self.paused_jobs, self.paused_settings = None, [], None
        self.running, self.items, self.logs = False, {}, []
        self._worker, self._closing, self._poll_job = None, False, None
        self._background_workers = []
        self._cover_cache = cover_cache if cover_cache is not None else CoverCache(
            self.storage.cache / 'covers' if paths else None)
        self._preview_scheduler = None
        self._preview_activity = False
        self._info_cache = OrderedDict()
        self._auto_parse_after = None
        self._auto_parse_pending = False
        self._auto_seen_urls = set()
        self._queue_lock = threading.Lock()
        self._active_download_key, self._removed_download_keys = None, set()
        self.config = managed_config(paths, ROOT) if paths else load_config(self.storage.settings)
        if paths and not paths.settings.is_file():
            save_config(paths.settings, self.config)
        self.notifications_enabled = tk.BooleanVar(value=self.config.get('completion_notifications', True))
        self.notifier = DesktopNotifier(root, RESOURCE_ROOT / 'assets' / 'video-collector.ico')
        self._batch_counter, self._last_completed_batch = 0, 0
        self.theme_mode = self.config.get('theme', 'light')
        self.palette = get_palette(self.theme_mode)
        register_native(root, bg='bg')
        self.cover_image, self.quality_map = None, {}
        self._cover_bytes, self._cover_size = None, None
        self._cover_placeholder = '添加链接，开启视频预览'
        self.output = tk.StringVar(value=self.config.get('output_directory') or str(DEFAULT_OUTPUT))
        self.cookies, self.proxy, self.node = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.quality, self.mode = tk.StringVar(value='解析后选择画质'), tk.StringVar(value='video')
        self.status = tk.StringVar(value=UPDATE_NOTICE or '准备好了，添加链接即可开始。')
        self.version_text = tk.StringVar(value='yt-dlp ' + current_version())
        self.queue_count = tk.StringVar(value='0 个视频')
        self.progress_title = tk.StringVar(value='下载任务')
        self.progress_detail = tk.StringVar(value='任务开始后，这里会显示下载进度、速度和剩余时间')
        self.segment_detail = tk.StringVar(value='')
        self.segment_values = []
        self.percent = tk.StringVar(value='—')
        self.style()
        self.build_workspace()
        root.bind('<<VideoCollectorDpiChanged>>', lambda _: self.style(), add='+')
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Destroy>', self.preview_window_destroyed, add='+')
        self._poll_job = root.after(80, self.poll)

    def resize_status(self, event):
        # 底栏保持一行高，长提示不挤压输入区和队列；完整过程在日志查看。
        self.status_label.configure(wraplength=0)
        self.detail_label.configure(wraplength=0)
        self.progress_heading.configure(wraplength=0)

    def bind_text_hint(self, widget, variable, *, hide_on_change=False):
        pending, popup = [None], [None]

        def hide(*_):
            if pending[0] is not None:
                widget.after_cancel(pending[0])
                pending[0] = None
            if popup[0] is not None:
                popup[0].destroy()
                popup[0] = None

        def show():
            pending[0] = None
            text = variable.get() if hasattr(variable, 'get') else variable.cget('text')
            if not text:
                return
            popup[0] = tk.Toplevel(self.root)
            popup[0].withdraw()
            popup[0].overrideredirect(True)
            self.native(tk.Label(popup[0], text=text, font=(FONT, 9),
                                 padx=12, pady=8, wraplength=540, justify='left'),
                        bg='navy', fg='header_ink').pack()
            popup[0].update_idletasks()
            x = min(widget.winfo_rootx(), self.root.winfo_screenwidth() - popup[0].winfo_reqwidth() - 12)
            y = widget.winfo_rooty() - popup[0].winfo_reqheight() - 8
            popup[0].geometry(f'+{max(0, x)}+{max(0, y)}')
            popup[0].deiconify()

        def enter(_):
            hide()
            pending[0] = widget.after(550, show)

        widget.bind('<Enter>', enter, add='+')
        widget.bind('<Leave>', hide, add='+')
        widget.bind('<Destroy>', hide, add='+')
        if hide_on_change:
            variable.trace_add('write', hide)
        widget.bind('<Button-1>', hide, add='+')

    def resize_preview(self, event):
        self.preview_canvas.itemconfigure(self.preview_window, width=event.width)
        width = max(160, event.width - 8)
        for label in (self.title_label, self.author_label, self.available_quality,
                      self.description, self.quality_note, self.file_location_label):
            label.configure(wraplength=width)
        self.render_cover(width)

    def scroll_preview(self, event):
        widget = event.widget
        while widget is not None:
            if widget in (self.preview_body, self.preview_canvas):
                if self.preview_canvas.yview() != (0.0, 1.0):
                    self.preview_canvas.yview_scroll(-int(event.delta / 120), 'units')
                return 'break'
            widget = getattr(widget, 'master', None)

    def style(self):
        self.palette = get_palette(self.theme_mode)
        apply_theme(self.root, self.theme_mode)
        apply_native_theme(self.root, self.palette)
        self.update_tree_colors()
        self.refresh_navigation_icons()
        for card in getattr(self, 'rounded_cards', []):
            card.update_colors()
        if hasattr(self, 'segment_canvas'):
            self.draw_segments()
        if dialog := getattr(self, 'site_dialog', None):
            if not dialog._closed:
                dialog.apply_theme()
        if dialog := getattr(self, 'history_dialog', None):
            if dialog.window.winfo_exists():
                dialog.apply_theme()
        if dialog := getattr(self, 'log_dialog', None):
            if dialog.window.winfo_exists():
                dialog.apply_theme()

    def native(self, widget, **roles):
        register_native(widget, **roles)
        apply_native_theme(widget, self.palette)
        return widget

    def update_tree_colors(self):
        if not hasattr(self, 'tree'):
            return
        for tag, role in [('ready', 'green'), ('failed', 'red'), ('working', 'blue'), ('muted', 'muted'), ('partial', 'warning')]:
            self.tree.tag_configure(tag, foreground=self.palette[role])

    def toggle_theme(self):
        self.theme_mode = 'light' if self.theme_mode == 'dark' else 'dark'
        self.config['theme'] = self.theme_mode
        self.style()
        self.show_cover(self._cover_bytes, self._cover_placeholder)
        self.theme_button.configure(text='亮色模式' if self.theme_mode == 'dark' else '暗色模式')
        label = '暗色' if self.theme_mode == 'dark' else '亮色'
        try:
            save_config(self.storage.settings, self.config)
        except OSError as exc:
            self.status.set(f'已切换到{label}模式；偏好保存失败，本次仍可使用。')
            self.log_event('界面模式偏好保存失败：' + str(exc))
        else:
            self.status.set(f'已切换到{label}模式，下次启动会使用这个模式。')

    def save_notification_preference(self):
        self.config['completion_notifications'] = self.notifications_enabled.get()
        state = '开启' if self.notifications_enabled.get() else '关闭'
        try:
            save_config(self.storage.settings, self.config)
        except OSError as exc:
            self.status.set(f'完成提醒已{state}；偏好保存失败，本次仍可使用。')
            self.log_event('完成提醒偏好保存失败：' + str(exc))
        else:
            self.status.set(f'完成提醒已{state}，下次启动会保留这个选择。')

    def notify_batch_complete(self, batch):
        if not self.notifications_enabled.get():
            return
        heading = ('任务已暂停' if batch.get('paused') else '任务已停止' if batch['stopped']
                   else '下载完成' if batch.get('mode', 'video') == 'video' else '信息保存完成')
        title = '视频采集器 · ' + heading
        message = self.batch_summary(batch['counts']) + '\n保存位置：' + batch['output']
        try:
            delivered = self.notifier.show(title, message)
        except Exception as exc:
            delivered = False
            self.log_event('系统完成提醒未发送：' + str(exc))
        if not delivered:
            try:
                self.show_completion_fallback(title, message)
            except tk.TclError:
                self.log_event('完成提醒窗口未能显示，任务摘要已保留在状态栏和日志中。')

    def show_completion_fallback(self, title, message):
        # 非模态提示不会阻塞下一批任务；系统通知不可用时仍能在程序中看到摘要。
        previous = getattr(self, 'completion_popup', None)
        if previous and previous.winfo_exists():
            previous.destroy()
        popup = self.completion_popup = tk.Toplevel(self.root)
        popup.withdraw()
        popup.title(title)
        popup.transient(self.root)
        popup.resizable(False, False)
        dismiss_job = [None]

        def cancel_timer(event=None):
            if event is not None and event.widget != popup:
                return
            if dismiss_job[0] is not None:
                popup.after_cancel(dismiss_job[0])
                dismiss_job[0] = None

        popup.bind('<Destroy>', cancel_timer, add='+')
        self.native(popup, bg='card')
        body = ttk.Frame(popup, padding=20, style='Card.TFrame')
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=title, style='Section.TLabel').pack(anchor='w')
        ttk.Label(body, text=message, style='TLabel', justify='left', wraplength=400).pack(fill='x', pady=(10, 14))
        ttk.Button(body, text='关闭', command=popup.destroy).pack(anchor='e')
        popup.update_idletasks()
        x = max(0, min(self.root.winfo_rootx() + self.root.winfo_width() - popup.winfo_reqwidth() - 20,
                       self.root.winfo_screenwidth() - popup.winfo_reqwidth() - 20))
        y = max(0, min(self.root.winfo_rooty() + self.root.winfo_height() - popup.winfo_reqheight() - 30,
                       self.root.winfo_screenheight() - popup.winfo_reqheight() - 60))
        popup.geometry(f'+{x}+{y}')
        popup.deiconify()
        dismiss_job[0] = popup.after(12000, popup.destroy)

    def section_heading(self, parent, number, title):
        row = ttk.Frame(parent, style='Card.TFrame')
        ttk.Label(row, text=number, style='Step.TLabel').pack(side='left', padx=(0, 9))
        ttk.Label(row, text=title, style='Section.TLabel').pack(side='left')
        return row


    def update_link_hint(self, _=None):
        if self.links.get('1.0', 'end').strip() or self.root.focus_get() == self.links:
            self.link_hint.place_forget()
        else:
            self.link_hint.place(x=10, y=6)

    def cancel_auto_parse_timer(self):
        if self._auto_parse_after is not None:
            try:
                self.root.after_cancel(self._auto_parse_after)
            except tk.TclError:
                pass
            self._auto_parse_after = None

    def schedule_auto_parse(self):
        self.cancel_auto_parse_timer()
        if not self._closing:
            self._auto_parse_pending = False
            self._auto_parse_after = self.root.after(self.AUTO_PARSE_DELAY_MS, self.auto_parse_links)

    def on_links_modified(self, _=None):
        if not self.links.edit_modified():
            return
        self.links.edit_modified(False)
        self.update_link_hint()
        urls, _ = parse_inputs(self.links.get('1.0', 'end'))
        self._auto_seen_urls.intersection_update(urls)
        self.cancel_auto_parse_timer()
        if self._closing or not urls:
            self._auto_parse_pending = False
            return
        self.schedule_auto_parse()

    def auto_parse_links(self):
        self._auto_parse_after = None
        if self._closing:
            return
        urls, _ = parse_inputs(self.links.get('1.0', 'end'))
        self._auto_seen_urls.intersection_update(urls)
        fresh = [url for url in urls if url not in self._auto_seen_urls]
        self._auto_parse_pending = False
        if not fresh:
            return
        if self.running or self.paused_jobs:
            self._auto_parse_pending = True
            return
        # Invalid/unfinished lines are intentionally ignored in automatic mode.
        # The explicit button remains available for validation and manual retry.
        self.start_preview('\n'.join(fresh), automatic=True)

    def refresh_queue(self):
        total = len(self.items)
        self.queue_count.set(f'{total} 个')
        self.refresh_queue_cells()
        if total:
            self.queue_empty.place_forget()
        else:
            self.queue_empty.place(relx=.5, rely=.58, anchor='center')

    def set_row_status(self, key, status):
        if key not in self.items or not self.tree.exists(key):
            return
        self.tree.set(key, 'status', status)
        tag = ('partial' if status.startswith('部分成功') else
               'failed' if '失败' in status or '无效' in status else
               'working' if status in ('处理中', '读取信息', '正在解析', '下载中', '校验中') else
               'ready' if status in ('就绪', '待下载', '信息解析成功', '已下载', '已下载 · 跳过', '信息已保存') else 'muted')
        self.tree.item(key, tags=(tag,))


    def show_cover(self, data, placeholder='暂无封面，不影响下载'):
        self._cover_bytes, self._cover_placeholder = data, placeholder
        self._cover_size = None
        width = max(160, self.preview_canvas.winfo_width() - 8)
        self.render_cover(width)

    def render_cover(self, width):
        width = max(160, min(760, int(width)))
        height = min(220 if self._cover_bytes else 140, round(width * 9 / 16))
        if self._cover_size == (width, height):
            return
        self._cover_size = (width, height)
        canvas = Image.new('RGB', (width, height), self.palette['cover'])
        text = self._cover_placeholder
        if self._cover_bytes:
            try:
                with Image.open(io.BytesIO(self._cover_bytes)) as im:
                    im = ImageOps.contain(im.convert('RGB'), canvas.size)
                    canvas.paste(im, ((width - im.width) // 2, (height - im.height) // 2))
                text = ''
            except Exception:
                text = '封面无法显示，不影响下载'
        else:
            drawing = ImageDraw.Draw(canvas)
            cx, cy = width // 2, height // 2
            drawing.ellipse((cx - 33, cy - 33, cx + 33, cy + 33), fill=self.palette['cover_circle'],
                            outline=self.palette['cover_outline'], width=2)
            drawing.polygon([(cx - 9, cy - 16), (cx - 9, cy + 16), (cx + 17, cy)], fill=self.palette['cover_play'])
            drawing.line((24, height - 22, width - 24, height - 22), fill=self.palette['cover_line'], width=1)
        self.cover_image = ImageTk.PhotoImage(canvas)
        self.cover.configure(image=self.cover_image, text=text, wraplength=width, pady=4 if text else 0)

    def settings(self):
        if not self.output.get().strip():
            raise ValueError('请选择保存目录。')
        output = Path(self.output.get().strip())
        if self.paths:
            PathManager(output, self.paths.data_dir).validate(install_dir=ROOT)
        return Settings(output=output, download=self.mode.get() == 'video',
                        site_profiles=copy.deepcopy(self.config['sites']),
                        segment_workers=self.config.get('segment_workers', 4),
                        output_profile=self.config.get('output_profile', 'editing'),
                        hardware_encoding=self.config.get('hardware_encoding', 'auto'),
                        data_directory=self.paths.data_dir if self.paths else None,
                        legacy_video_directories=tuple(self.config.get('history_directories', ())),
                        history_data_directories=tuple(self.config.get('history_data_directories', ())),
                        **download_file_preferences(self.config))

    def selected(self):
        selection = self.tree.selection()
        focus = self.tree.focus()
        return focus if focus in selection else selection[0] if selection else None

    def render_selection(self):
        key = self.selected()
        item = self.items.get(key, {})
        data = item.get('preview')
        if (data and not item.get('cover') and not item.get('cover_pending')
                and not item.get('cover_cancelled') and item.get('cover_state') != '获取失败'
                and not (item.get('info_pending') and item.get('preview_refresh'))
                and not self._closing):
            self.request_cover(key)
        cover_state = item.get('cover_state')
        placeholder = ('封面获取失败，可右键重试，不影响下载' if cover_state == '获取失败' else
                       '封面已取消，可右键重试' if item.get('cover_cancelled') else
                       '封面加载中' if data and not item.get('cover_done') else '暂无封面，不影响下载')
        self.show_cover(item.get('cover'), placeholder)
        if data:
            title = data.get('title') or '未命名视频'
            self.title_label.configure(text=title)
            author = (data.get('uploader') or '未知')[:36]
            self.author_label.configure(text=f"作者 {author}    ·    时长 {duration_text(data.get('duration'))}")
            self.platform_label.configure(text=PLATFORMS.get(data.get('platform'), '视频'))
            desc = ' '.join((data.get('description') or '暂无简介').split())
            state = item.get('parse_state', '信息解析成功')
            cover_note = item.get('cover_state')
            self.description.configure(text=(state + (' · 封面' + cover_note if cover_note else '') + '\n' + desc))
            self.quality_map = {'最高可用画质': 'best', **{q['label']: str(q['height']) for q in data['qualities']}}
            self.quality_combo.configure(values=list(self.quality_map))
            self.quality.set(next((label for label, key in self.quality_map.items() if key == item.get('quality')), '最高可用画质'))
            self.quality_note.configure(text=f"可用分辨率 {len(data['qualities'])} 档 · 按所选上限匹配格式" if data['qualities'] else '平台未提供分辨率信息，将选择最高可用格式')
        else:
            self.title_label.configure(text='解析失败' if item.get('error') else '等待视频信息' if item else '选择视频，查看详情')
            self.author_label.configure(text='作者 —    ·    时长 —')
            self.platform_label.configure(text='待解析')
            self.description.configure(text=redact_sensitive(item.get('error', '添加链接并确认后，自动解析视频信息。'))[:500])
            self.quality.set('解析后选择画质')
            self.quality_map = {}
            self.quality_note.configure(text='成功获取信息后即可选择清晰度')
        self.available_quality.configure(text='可用画质  ' + (' / '.join(q['label'] for q in data['qualities']) if data and data.get('qualities') else '—'))
        self.update_buttons()

    def render_file_location(self):
        item = self.items.get(self.selected(), {})
        result = item.get('download_result', {})
        files = [Path(p) for p in (result.get('files') or []) if isinstance(p, str)]
        existing = available_files(result)
        directory = result.get('directory') or (str(files[0].parent) if files else '')
        hint = ('原文件位置：' if existing else '原位置未找到文件：') + str(directory) if directory else (
            result.get('hint') or '下载完成或命中历史记录后，将显示原文件位置')
        self.file_location.set(hint)
        self.open_file_button.configure(state='normal' if existing else 'disabled')
        self.locate_button.configure(state='normal' if existing or directory and Path(directory).is_dir() else 'disabled')
        self.redownload_button.configure(state='normal' if item.get('preview') and not self.running and not self.paused_jobs and not self._closing else 'disabled')

    def open_selected_file(self):
        open_history_file(self.items.get(self.selected(), {}).get('download_result', {}), self.root)

    def locate_selected_file(self):
        locate_history_file(self.items.get(self.selected(), {}).get('download_result', {}), self.root)

    def redownload_selected(self):
        self.start_download([self.selected()], force=True)

    def show_history(self):
        if self._closing:
            return
        dialog = getattr(self, 'history_dialog', None)
        if dialog and dialog.window.winfo_exists():
            dialog.window.deiconify()
            dialog.window.lift()
            dialog.refresh()
        else:
            self.history_dialog = HistoryWindow(self)

    def history_roots(self):
        return list(dict.fromkeys([self.output.get().strip() or str(DEFAULT_OUTPUT),
                                   str(DEFAULT_OUTPUT), *self.config.get('history_directories', [])]))

    def history_data_roots(self):
        return [self.paths.data_dir, *self.config.get('history_data_directories', ())] if self.paths else []

    def remember_directory(self, path, *, select=False):
        if not str(path).strip():
            return
        try:
            value = str(Path(path).expanduser().resolve())
            if self.paths and select:
                PathManager(Path(value), self.paths.data_dir).ensure(install_dir=ROOT)
        except (OSError, ValueError) as exc:
            self.status.set(f'无法使用保存目录。{exc}')
            return
        roots = self.config.setdefault('history_directories', [])
        if os.path.normcase(value) not in {os.path.normcase(p) for p in roots}:
            roots.append(value)
        if select:
            self.config['output_directory'] = value
        try:
            save_config(self.storage.settings, self.config)
        except OSError as exc:
            self.status.set('目录偏好保存失败，本次仍可使用。')
            self.log_event('目录偏好保存失败：' + str(exc))

    def remember_output(self):
        value = self.output.get().strip()
        if value:
            self.remember_directory(value, select=True)

    def redownload_history(self, row):
        if self.running or self.paused_jobs or self._closing or not row.get('url'):
            return
        try:
            settings = replace(self.settings(), download=True, force_download=True,
                               force_download_id=uuid.uuid4().hex[:12])
        except ValueError as exc:
            messagebox.showinfo('保存位置', str(exc), parent=self.root)
            return
        key = 'history-' + uuid.uuid4().hex[:12]
        item = {'url': row['url'], 'preview': {'url': row['url'], 'title': row.get('title'),
                'platform': row.get('platform'), 'qualities': []}, 'quality': 'best', 'download_result': dict(row)}
        self.items[key] = item
        self.tree.insert('', 'end', iid=key, values=(row.get('title') or row['url'], '等待重新下载'))
        self.tree.selection_set(key)
        self.refresh_queue()
        self.render_selection()
        self.start_download_jobs([(key, dict(item))], settings)

    def set_quality(self, _=None):
        for key in self.tree.selection():
            if item := self.items.get(key):
                item['quality'] = self.quality_map.get(self.quality.get(), 'best')

    def metadata_disabled_reason(self):
        if self.mode.get() != 'video' and not download_file_preferences(self.config)['save_metadata']:
            return '请在桌面工作台的下载文件管理中开启“保存视频元数据”后再保存信息。'
        return ''

    def download_disabled_reason(self, keys, *, selection=False):
        if self._closing:
            return '程序正在关闭。'
        if self.paused_jobs:
            return '请先继续或停止已暂停的任务。'
        if self.running:
            return '请等待当前任务结束。'
        if reason := self.metadata_disabled_reason():
            return reason
        if not keys:
            return '请先勾选队列项目。' if selection else '请先添加视频链接，解析完成后即可下载。'
        if any(self.items.get(key, {}).get('preview') for key in keys):
            return ''
        if any(self.items.get(key, {}).get('parse_state') == '解析失败' for key in keys):
            return '尚无解析成功的项目，可右键重试。'
        return '解析完成后即可下载。'

    def update_buttons(self):
        ready = bool(self.items.get(self.selected(), {}).get('preview'))
        video_mode = self.mode.get() == 'video'
        idle = not self.running and not self.paused_jobs and not self._closing
        for button, hint, keys, selection, scope in (
                (self.download_button, self.download_selected_hint, self.tree.selection(), True, '所选'),
                (self.all_button, self.download_all_hint, self.items, False, '全部')):
            reason = self.download_disabled_reason(keys, selection=selection)
            button.configure(text=('下载' if video_mode else '保存') + scope,
                             state='disabled' if reason else 'normal')
            if hint.get() != reason:
                hint.set(reason)
        self.quality_combo.configure(state='readonly' if ready and idle else 'disabled')
        for widget in (self.preview_button, self.import_button, self.update_button):
            widget.configure(state='normal' if idle else 'disabled')
        preview_busy = any(item.get('info_pending') or item.get('cover_pending') for item in self.items.values())
        self.stop_button.configure(state='normal' if not self._closing and (self.paused_jobs and not self.running or self.running and not self.stop.is_set() or preview_busy and not self.running) else 'disabled')
        resumable = bool(self.paused_jobs) and not self.running and not self._closing
        can_pause = self.running and self.task_kind == 'download' and not self.pause.is_set() and not self.stop.is_set() and not self._closing
        self.pause_button.configure(text='继续下载' if resumable else '暂停中…' if self.running and self.pause.is_set() else '立刻暂停',
                                    state='normal' if resumable or can_pause else 'disabled')
        for widget in (self.clear_button, self.remove_button):
            widget.configure(state='normal' if idle else 'disabled')
        if self.running and self.task_kind == 'download' and not self._closing and not self.pause.is_set():
            with self._queue_lock:
                removable = any(key != self._active_download_key for key in self.tree.selection())
            self.remove_button.configure(state='normal' if removable else 'disabled')
        self.render_file_location()
        if dialog := getattr(self, 'history_dialog', None):
            if dialog.window.winfo_exists():
                dialog.update_actions()
        if idle and self._auto_parse_pending and self._auto_parse_after is None:
            self.schedule_auto_parse()

    def begin(self, message, task_kind=None):
        self.running = True
        self.stop.clear()
        self.pause.clear()
        self.task_kind = task_kind
        self.paused_jobs, self.paused_settings = [], None
        self.clear_segments()
        self.status.set(message)
        self.transfer_summary.set(message)
        self.update_buttons()

    def launch_worker(self, target, args=()):
        """Only the GUI thread creates foreground workers; they communicate by events."""
        self._worker = threading.Thread(target=target, args=args, daemon=True)
        self._worker.start()
        self.track_worker(self._worker)

    def track_worker(self, worker):
        self._background_workers = [item for item in self._background_workers if item.is_alive()]
        self._background_workers.append(worker)

    def start_update(self):
        if self.running or self.paused_jobs or self._closing:
            return
        self.begin('正在检查采集组件更新…')
        self.current_task.set('采集组件更新')
        self.progress_title.set('检查并更新 yt-dlp')
        self.progress_detail.set('从 PyPI 官方获取版本，校验后安装；重启程序生效')
        self.indeterminate()
        self.stop_button.configure(state='disabled')
        proxy = self.config.get('update_proxy') or None

        def worker():
            try:
                result = update_latest(self.storage.updates, proxy=proxy, emit=lambda msg: self.events.put(('update_status', msg)))
                self.events.put(('updated', result))
            except Exception as exc:
                self.log_event('更新失败：' + str(exc))
                self.events.put(('done', '更新失败，当前版本仍可使用。请检查网络或日志。'))
        self.launch_worker(worker)

    def start_preview(self, text=None, *, automatic=False):
        if self.running or self.paused_jobs or self._closing:
            return
        try:
            settings = self.settings()
            urls, errors = parse_inputs(self.links.get('1.0', 'end') if text is None else text)
            if not urls and not errors:
                raise ValueError('请先粘贴视频链接。')
        except ValueError as exc:
            if automatic:
                self.status.set(str(exc) + '；也可使用“添加并解析”手动重试。')
            else:
                messagebox.showinfo('还需要一点信息', str(exc))
            return
        self._auto_seen_urls.update(urls)
        existing = {}
        for key, item in self.items.items():
            for value in (item.get('url'), (item.get('preview') or {}).get('url')):
                if value:
                    existing[value] = key
        jobs, duplicate_count = [], 0
        for url in urls:
            key = existing.get(url)
            if key is not None:
                if (self.items[key].get('info_pending') or
                        self.items[key].get('preview') and not self.missing_preview_fields(self.items[key]['preview'])
                        or any(job_key == key for job_key, _ in jobs)):
                    duplicate_count += 1
                    continue
                self.items[key].pop('error', None)
                self.items[key].pop('duplicate_of', None)
                self.set_row_status(key, '等待解析')
            else:
                key = 'queue-' + uuid.uuid4().hex
                self.items[key] = {'url': url, 'quality': 'best'}
                self.tree.insert('', 'end', iid=key, values=(url, '等待解析'), tags=('muted',))
                existing[url] = key
            jobs.append((key, url))
        for error in errors:
            if any(item.get('url') == error['input'] and item.get('error') == error['error'] for item in self.items.values()):
                continue
            key = 'error-' + uuid.uuid4().hex
            self.items[key] = {'url': error['input'], 'error': error['error']}
            self.tree.insert('', 'end', iid=key, values=(error['input'], '链接无效'), tags=('failed',))
        if jobs:
            self.tree.selection_set(jobs[0][0])
        elif self.items and not self.tree.selection():
            self.tree.selection_set(next(iter(self.items)))
        self.update_link_hint()
        self.refresh_queue()
        self.render_selection()
        if not jobs:
            self.status.set(f'未添加新视频；忽略 {duplicate_count} 个已有链接。' if duplicate_count else '请检查队列中的无效链接。')
            return
        self.start_preview_jobs(jobs, settings)

    def retry_preview_selected(self):
        if self.running or self.paused_jobs or self._closing:
            return
        try:
            settings = self.settings()
        except ValueError as exc:
            messagebox.showinfo('保存位置', str(exc))
            return
        jobs = []
        for key in self.tree.selection():
            item = self.items.get(key, {})
            if item.get('info_pending') or item.get('preview') and not self.missing_preview_fields(item['preview']):
                continue
            urls, _ = parse_inputs(item.get('url', ''))
            if urls:
                item.pop('error', None)
                item.pop('duplicate_of', None)
                self.set_row_status(key, '等待解析')
                jobs.append((key, urls[0]))
        if jobs:
            self.start_preview_jobs(jobs, settings)

    missing_preview_fields = staticmethod(missing_preview_fields)

    def preview_scheduler(self):
        if self._preview_scheduler is None:
            self._preview_scheduler = PreviewScheduler(
                self.fetch_preview_info, self.fetch_preview_cover,
                lambda kind, value: self.events.put((kind, value)))
        return self._preview_scheduler

    def fetch_preview_info(self, source, settings, cancelled):
        return fetch_preview_info(source, settings, cancelled, extract=preview_video, log=self.log_event)

    def fetch_preview_cover(self, info, settings, cancelled):
        return fetch_preview_cover(info, settings, cancelled, cache=self._cover_cache,
                                   fetch=thumbnail_bytes, log=self.log_event)

    def cached_preview(self, source):
        entry = self._info_cache.get(source)
        if entry is None or time.monotonic() - entry[0] >= 1800:
            return None
        self._info_cache.move_to_end(source)
        return copy.deepcopy(entry[1])

    def remember_preview(self, source, data):
        for url in dict.fromkeys((source, data.get('url'))):
            if url:
                self._info_cache[url] = (time.monotonic(), copy.deepcopy(data))
                self._info_cache.move_to_end(url)
        while len(self._info_cache) > 256:
            self._info_cache.popitem(last=False)

    def start_preview_jobs(self, jobs, settings, refresh=False):
        if self._closing:
            return
        scheduler = self.preview_scheduler()
        for key, source in jobs:
            item = self.items.get(key)
            if item is None or item.get('info_pending') and not refresh:
                continue
            item['preview_settings'] = settings
            if not refresh and not item.get('preview'):
                cached = self.cached_preview(source)
                if cached is not None:
                    self.apply_preview(key, cached, refresh=False)
                    if not self.missing_preview_fields(cached):
                        continue
            if refresh:
                scheduler.cancel(key)
                item['cover_generation'] = item.get('cover_generation', 0) + 1
                item['cover_pending'] = False
            generation = item.get('info_generation', 0) + 1
            item.update(info_generation=generation, info_pending=True, info_cancelled=False,
                        parse_state='等待解析', preview_refresh=refresh, preview_settings=settings)
            item.pop('error', None)
            item.pop('duplicate_of', None)
            self.update_preview_row(key)
            if scheduler.submit_info(key, generation, source, settings):
                self._preview_activity = True
        self.update_buttons()
        if not self.running:
            self.status.set('正在后台解析视频信息；信息就绪即可下载，封面独立获取。')

    def request_cover(self, key, settings=None):
        item = self.items.get(key)
        if item is None or not item.get('preview') or item.get('duplicate_of') or self._closing:
            return
        if item.get('cover_pending') or item.get('cover') and item.get('cover_state') == '获取成功':
            return
        try:
            settings = settings or item.get('preview_settings') or self.settings()
        except ValueError:
            return
        generation = item.get('cover_generation', 0) + 1
        item.update(cover_generation=generation, cover_pending=True, cover_cancelled=False,
                    cover_state='等待获取', cover_done=False)
        if self.preview_scheduler().submit_cover(key, generation, dict(item['preview']), settings):
            self._preview_activity = True

    def refresh_preview_selected(self):
        if self.running or self.paused_jobs or self._closing:
            return
        try:
            settings = self.settings()
        except ValueError as exc:
            messagebox.showinfo('保存位置', str(exc))
            return
        jobs = [(key, self.items[key]['url']) for key in self.tree.selection()
                if key in self.items and parse_inputs(self.items[key]['url'])[0]]
        self.start_preview_jobs(jobs, settings, refresh=True)

    def retry_cover_selected(self):
        if self._closing:
            return
        for key in self.tree.selection():
            item = self.items.get(key, {})
            if item.get('preview'):
                self.request_cover(key)
        self.render_selection()

    def cancel_preview_item(self, key, kind=None):
        item = self.items.get(key)
        if self._preview_scheduler is not None:
            self._preview_scheduler.cancel(key, kind)
        if item is None:
            return
        for task in ('info', 'cover') if kind is None else (kind,):
            item[task + '_generation'] = item.get(task + '_generation', 0) + 1
            item[task + '_pending'] = False
            item[task + '_cancelled'] = True
            if task == 'info' and not item.get('preview'):
                item['parse_state'] = '等待解析'
            elif task == 'info':
                item['parse_state'] = '部分成功' if self.missing_preview_fields(item['preview']) else '信息解析成功'
            elif task == 'cover' and not item.get('cover'):
                item.update(cover_state='等待获取', cover_done=True)
        self.update_preview_row(key)

    def cancel_preview_selected(self):
        for key in self.tree.selection():
            item = self.items.get(key, {})
            if item.get('info_pending') or item.get('cover_pending'):
                self.cancel_preview_item(key)
        self.render_selection()

    def update_preview_row(self, key):
        item = self.items.get(key, {})
        with self._queue_lock:
            active = self._active_download_key
        if (not item or item.get('download_result')
                or self.running and self.task_kind in ('download', 'metadata') and key == active):
            return
        state = item.get('parse_state', '等待解析')
        if item.get('info_cancelled') and not item.get('preview'):
            state += ' · 已取消'
        elif item.get('info_cancelled'):
            state += ' · 刷新已取消'
        elif item.get('preview') and item.get('cover_state') == '获取失败':
            state = '部分成功 · 封面失败'
        self.set_row_status(key, state)

    def apply_preview(self, key, data, refresh=False):
        item = self.items.get(key)
        if item is None or not self.tree.exists(key):
            return
        duplicate = next((other for other, row in self.items.items()
                          if other != key and (row.get('preview') or {}).get('url') == data.get('url')), None)
        if duplicate is not None:
            item.update(duplicate_of=duplicate, error='重复视频，队列中已有相同视频。', info_pending=False,
                        parse_state='信息解析成功')
            self.set_row_status(key, '重复链接')
            return
        previous = item.get('preview')
        old_identity = video_identity(previous) if previous else None
        data = dict(data)
        if previous and not refresh:
            data = {**data, **{name: value for name, value in previous.items()
                              if value is not None and value != '' and value != []}}
        data['qualities'] = [q for q in data.get('qualities') or []
                             if isinstance(q, dict) and type(q.get('height')) is int and q['height'] > 0
                             and isinstance(q.get('label'), str)]
        heights = [q['height'] for q in data['qualities'] if q['height'] <= 1080]
        if not previous:
            item['quality'] = str(max(heights)) if heights else 'best'
        item.pop('error', None)
        item.update(preview=data, info_pending=False, info_cancelled=False,
                    parse_state='部分成功' if self.missing_preview_fields(data) else '信息解析成功')
        if old_identity and old_identity != video_identity(data):
            if self._preview_scheduler is not None:
                self._preview_scheduler.cancel(key, 'cover')
            item.update(cover=None, cover_done=False, cover_state='等待获取', cover_pending=False,
                        cover_cancelled=False, cover_generation=item.get('cover_generation', 0) + 1)
        self.remember_preview(item['url'], data)
        self.refresh_queue_cells()
        self.request_cover(key)
        self.update_preview_row(key)
        if self.selected() == key:
            self.render_selection()

    def consume_preview_task(self, event):
        if self._closing:
            return
        key, kind = event.get('item_id'), event.get('kind')
        item = self.items.get(key)
        if item is None or kind not in ('info', 'cover') or not self.tree.exists(key):
            return
        if event.get('generation') != item.get(kind + '_generation'):
            return
        expected_source = item.get('url') if kind == 'info' else (item.get('preview') or {}).get('url')
        if event.get('source') != expected_source:
            return
        state = event.get('state')
        if state in ('queued', 'running'):
            item['parse_state' if kind == 'info' else 'cover_state'] = (
                ('等待解析' if state == 'queued' else '正在解析') if kind == 'info' else
                ('等待获取' if state == 'queued' else '正在获取'))
        else:
            item[kind + '_pending'] = False
            if state == 'succeeded' and kind == 'info':
                self.apply_preview(key, event['value'], refresh=item.get('preview_refresh', False))
            elif state == 'succeeded':
                item.update(cover=event['value'], cover_done=True, cover_state='获取成功')
                item.pop('cover_error', None)
            elif state == 'failed':
                error = redact_sensitive(str(event.get('error') or '请求未成功'))
                if kind == 'info':
                    item.update(error=redact_sensitive(error_hint(error)),
                                parse_state='部分成功' if item.get('preview') else '解析失败')
                else:
                    item.update(cover_error=error, cover_done=True, cover_state='获取失败')
                self.log_event(('信息解析失败：' if kind == 'info' else '封面获取失败：') + error)
            elif state == 'cancelled':
                item[kind + '_cancelled'] = True
                item['parse_state' if kind == 'info' else 'cover_state'] = '等待解析' if kind == 'info' else '等待获取'
        self.update_preview_row(key)
        if self.selected() == key:
            self.render_selection()
        self.update_buttons()

    def preview_window_destroyed(self, event):
        if event.widget is self.root:
            self.cancel_auto_parse_timer()
            if self._preview_scheduler is not None:
                self._preview_scheduler.shutdown()

    def finish_preview_activity(self):
        if (not self._preview_activity or self._closing
                or any(item.get('info_pending') or item.get('cover_pending') for item in self.items.values())):
            return
        self._preview_activity = False
        if not self.running and not self.paused_jobs and not self.status.get().startswith('已取消'):
            self.status.set('信息与封面任务已处理；就绪项目可下载，失败项目可右键单独重试。')
        self.update_buttons()

    def start_download(self, keys, force=False):
        if self.running or self.paused_jobs or self._closing:
            return
        if not force and (reason := self.metadata_disabled_reason()):
            self.status.set(reason)
            return
        jobs = [(key, dict(self.items[key])) for key in keys if key in self.items and self.items[key].get('preview')]
        if not jobs:
            return
        try:
            settings = self.settings()
            if force:
                settings = replace(settings, download=True, force_download=True,
                                   force_download_id=uuid.uuid4().hex[:12])
        except ValueError as exc:
            messagebox.showinfo('保存位置', str(exc))
            return
        self.start_download_jobs(jobs, settings)

    def start_download_jobs(self, jobs, settings):
        if self.running or self._closing:
            return
        with self._queue_lock:
            self._active_download_key = None
            self._removed_download_keys.clear()
        self.remember_directory(settings.output, select=True)
        self.begin(f'已开始处理 {len(jobs)} 个视频', 'download' if settings.download else 'metadata')
        self.progress['value'] = 0
        self._batch_counter += 1
        self.launch_worker(self.download_worker, (jobs, settings, self._batch_counter))

    def download_worker(self, jobs, settings, batch_id=None):
        super().download_worker(jobs, settings, batch_id, download=run_download, collect_info=collect)

    def log_event(self, message):
        self.events.put(('log', redact_sensitive(str(message))))

    def indeterminate(self):
        if str(self.progress['mode']) != 'indeterminate':
            self.progress.configure(mode='indeterminate')
            self.progress.start(12)
        self.percent.set('…')

    def clear_segments(self):
        self.segment_values = []
        self.segment_detail.set('')
        self.segment_row.grid_remove()
        self.segment_canvas.delete('all')

    def show_segments(self, mode, segments):
        # 只有真实 HTTP 分段数据才覆盖原进度条；普通下载沿用原控件。
        if mode == 'segmented' and isinstance(segments, list) and 1 <= len(segments) <= 16:
            values = []
            for part in segments:
                if not isinstance(part, dict):
                    self.clear_segments()
                    return
                done, total = part.get('downloaded'), part.get('total')
                if type(done) is not int or type(total) is not int or total <= 0:
                    self.clear_segments()
                    return
                values.append((max(0, min(done, total)), total))
            self.segment_values = values
            self.segment_detail.set(f'分段进度 · {len(values)} 段')
            self.segment_row.grid(row=0, column=0, sticky='ew')
            self.segment_row.tkraise()
            self.draw_segments()
        elif mode == 'ordinary':
            self.clear_segments()
            self.segment_detail.set('常规下载 · 未启用并发分段')
        else:
            self.clear_segments()

    def draw_segments(self):
        canvas = self.segment_canvas
        canvas.delete('all')
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        count = len(self.segment_values)
        if width <= 1 or height <= 1 or not count:
            return
        for index, (done, total) in enumerate(self.segment_values):
            left, right = index * width / count, (index + 1) * width / count
            canvas.create_rectangle(left, 1, right, height - 1,
                                    fill=self.palette['progress_trough'], outline=self.palette['border'],
                                    tags=('segment-track',))
            if done:
                canvas.create_rectangle(left + 1, 2, left + (right - left - 2) * done / total + 1, height - 2,
                                        fill=self.palette['blue'], outline='', tags=('segment-fill',))

    def show_progress(self, event):
        event = dict(event)
        for field in ('error', 'hint', 'detail'):
            if event.get(field):
                event[field] = redact_sensitive(str(event[field]))
        stage = event['stage']
        if (self.pause.is_set() or self.stop.is_set()) and stage in ('extracting', 'downloading', 'processing', 'verifying'):
            return
        if event.get('key') in self.items and stage in ('downloading', 'verifying'):
            self.set_row_status(event['key'], '下载中' if stage == 'downloading' else '校验中')
        prefix = f"[{event['index']}/{event['count']}] "
        if stage in ('extracting', 'processing', 'verifying'):
            self.clear_segments()
            titles = {'extracting': '准备视频', 'processing': '正在合并音画 / 转换 MP4', 'verifying': '正在校验视频'}
            details = {'extracting': '正在获取最新下载地址', 'processing': '文件已接收，正在完成处理，请稍候',
                       'verifying': '正在检查音画完整性，可能需要一些时间'}
            if stage == 'processing' and 'EditingCompatible' in str(event.get('processor', '')):
                titles['processing'] = '正在生成剪辑兼容 MP4'
                details['processing'] = '检查 H.264 / AAC 编码，必要时转码；显卡不可用时自动使用 CPU'
            self.progress_title.set(prefix + titles[stage])
            self.progress_detail.set(event.get('detail') or details[stage])
            self.indeterminate()
        elif stage == 'downloading':
            self.show_segments(event.get('collector_transfer_mode'), event.get('collector_segments'))
            total, done = event.get('total'), event.get('downloaded', 0)
            self.progress_title.set(prefix + '正在下载当前文件')
            if total:
                self.progress.stop()
                self.progress.configure(mode='determinate')
                percent = min(100, 100 * done / total)
                self.progress['value'] = percent
                self.percent.set(f'{percent:.0f}%')
            else:
                self.indeterminate()
            speed = f"{size_text(event['speed'])}/s" if event.get('speed') else '计算速度中'
            eta = duration_text(event.get('eta'))
            self.progress_detail.set(f"{size_text(done)} / {size_text(total)}    ·    {speed}    ·    剩余 {eta}")
        else:
            self.clear_segments()
            self.progress.stop()
            self.progress.configure(mode='determinate')
            success = stage in ('downloaded', 'metadata_saved', 'skipped_archive')
            if stage != 'paused':
                self.progress['value'] = 100 if success else 0
                self.percent.set('100%' if success else '—')
            self.progress_title.set(prefix + STATUSES.get(stage, stage))
            self.progress_detail.set(event.get('hint') or event.get('error') or (
                '已找到原文件，本次跳过，未重复下载：' + str(event.get('directory', ''))
                if stage == 'skipped_archive' else '原文件未找到，可查看下载历史或点击“重新下载”'
                if stage == 'missing_file' else '文件与任务报告已保存'))
            if event.get('key') in self.items:
                if stage in ('downloaded', 'skipped_archive', 'missing_file'):
                    self.items[event['key']]['download_result'] = dict(event)
                self.set_row_status(event['key'], STATUSES.get(stage, stage))
                if self.selected() == event['key']:
                    self.render_file_location()
        self.update_task_display(event)

    def poll(self):
        self._poll_job = None
        refresh_logs = False
        for _ in range(150):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'log':
                self.logs.append(redact_sensitive(str(value)))
                self.logs = self.logs[-1500:]
                if getattr(self, 'log_window', None) and self.log_window.winfo_exists():
                    refresh_logs = True
            elif kind == 'preview_task':
                self.consume_preview_task(value)
            elif kind == 'row_status':
                self.set_row_status(value[0], value[1])
            elif kind == 'download_result':
                key, result = value
                if key in self.items:
                    result = dict(result)
                    for field in ('error', 'hint'):
                        if result.get(field):
                            result[field] = redact_sensitive(str(result[field]))
                    self.items[key]['download_result'] = result
                    if self.selected() == key:
                        self.render_file_location()
            elif kind == 'history_loaded':
                dialog, token, rows, error = value
                if dialog.window.winfo_exists():
                    dialog.loaded(token, rows, error)
            elif kind == 'preview':
                key, data = value
                if key not in self.items or not self.tree.exists(key):
                    continue
                duplicate = next((other for other, item in self.items.items()
                                  if other != key and (item.get('preview') or {}).get('url') == data.get('url')), None)
                if duplicate is not None:
                    self.items[key].update(duplicate_of=duplicate, error='重复视频，队列中已有相同视频。')
                    self.set_row_status(key, '重复链接')
                    if self.selected() == key:
                        self.render_selection()
                    continue
                data = dict(data)
                data['qualities'] = [q for q in data.get('qualities') or []
                                     if isinstance(q, dict) and type(q.get('height')) is int and q['height'] > 0
                                     and isinstance(q.get('label'), str)]
                heights = [q['height'] for q in data['qualities'] if q['height'] <= 1080]
                self.items[key].pop('error', None)
                self.items[key].update(preview=data, quality=str(max(heights)) if heights else 'best',
                                       parse_state='信息解析成功', cover_pending=True)
                self.tree.item(key, values=(data.get('title') or data['url'], '待下载'), tags=('ready',))
                self.refresh_queue_cells()
                if self.selected() == key:
                    self.render_selection()
            elif kind == 'cover':
                key, cover = value
                if key not in self.items or not self.tree.exists(key) or self.items[key].get('duplicate_of'):
                    continue
                self.items[key].update(cover=cover, cover_done=True, cover_pending=False,
                                       cover_state='获取成功' if cover else '获取失败')
                if self.selected() == key:
                    self.render_selection()
            elif kind == 'preview_error':
                key, error = value
                if key not in self.items or not self.tree.exists(key):
                    continue
                self.items[key]['error'] = redact_sensitive(str(error))
                self.items[key]['parse_state'] = '解析失败'
                self.set_row_status(key, '解析失败')
                if self.selected() == key:
                    self.render_selection()
            elif kind == 'progress':
                if value.get('key') is not None and value['key'] not in self.items:
                    continue
                self.show_progress(value)
            elif kind == 'update_status':
                self.progress_detail.set(value)
            elif kind == 'updated':
                self.running = False
                self.task_kind = None
                self.progress.stop()
                self.progress.configure(mode='determinate', value=100)
                self.percent.set('100%')
                installed = value['status'] == 'installed'
                if installed:
                    self.version_text.set(f"yt-dlp {current_version()} → {value['version']}")
                message = (f"已安装 {value['version']}，关闭并重新打开程序后生效。" if installed else f"当前 {value['version']} 已是最新正式版。")
                self.status.set(message)
                self.progress_title.set('更新已就绪' if installed else '检查完成')
                self.progress_detail.set(message)
                self.update_buttons()
            elif kind in ('done', 'batch_done'):
                if kind == 'batch_done':
                    if value['batch_id'] <= self._last_completed_batch:
                        continue
                    self._last_completed_batch = value['batch_id']
                self.running = False
                self.task_kind = None
                self.clear_segments()
                paused = kind == 'batch_done' and value.get('paused', False)
                if kind == 'batch_done':
                    self.paused_jobs = value.get('remaining', []) if paused else []
                    self.paused_settings = value.get('settings') if self.paused_jobs else None
                self.progress.stop()
                self.status.set(self.batch_summary(value['counts']) if kind == 'batch_done' else value)
                stopped = value['stopped'] if kind == 'batch_done' else self.stop.is_set()
                self.progress_title.set('已暂停' if paused else '已停止' if stopped else '本次处理结束')
                self.transfer_summary.set(self.progress_title.get() + '\n' + self.status.get())
                if paused:
                    self.progress_detail.set('已下载部分已保留；点击“继续下载”处理未完成的视频。'
                                             if self.paused_jobs else '当前视频已完成，没有待继续的任务。')
                if str(self.progress['mode']) == 'indeterminate':
                    self.progress.configure(mode='determinate', value=0)
                    self.percent.set('—')
                self.update_buttons()
                if kind == 'batch_done' and not self._closing:
                    self.notify_batch_complete(value)
                    if dialog := getattr(self, 'history_dialog', None):
                        if dialog.window.winfo_exists():
                            dialog.refresh()
        if refresh_logs:
            self.log_dialog.refresh()
        self.finish_preview_activity()
        if self._closing:
            self.status.set('正在停止后台任务并关闭窗口…')
            if not self.running and not self.workers_alive():
                self.destroy_window()
                return
        self._poll_job = self.root.after(80, self.poll)

    def connection_settings(self):
        if self._closing:
            return
        if self.running:
            messagebox.showinfo('正在处理', '请等待当前操作完成后再修改连接设置。')
            return
        dialog = getattr(self, 'site_dialog', None)
        if dialog and not dialog._closed:
            dialog.dialog.deiconify()
            dialog.dialog.lift()
            return
        self.site_dialog = SiteSettings(self, self.storage.config)

    def choose_file(self, variable):
        if path := filedialog.askopenfilename():
            variable.set(path)

    def choose_output(self):
        if path := filedialog.askdirectory(parent=self.root, title='选择视频保存文件夹',
                                           initialdir=self.output.get().strip() or str(DEFAULT_OUTPUT)):
            self.output.set(path)
            self.remember_output()

    def import_file(self):
        if self.running or self.paused_jobs or self._closing:
            return
        if path := filedialog.askopenfilename(filetypes=[('文本清单', '*.txt'), ('全部文件', '*.*')]):
            try:
                text = Path(path).read_text(encoding='utf-8-sig')
                self.links.insert('end', '\n' + text)
                self.update_link_hint()
                self.start_preview(text)
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('导入失败', str(exc))

    def open_output(self):
        try:
            path = self.settings().output.expanduser().resolve()
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror('打开失败', str(exc))

    def show_logs(self):
        if getattr(self, 'log_window', None) and self.log_window.winfo_exists():
            self.log_window.deiconify()
            self.log_window.lift()
            return
        self.log_dialog = LogWindow(self)
        self.log_window, self.log_text = self.log_dialog.window, self.log_dialog.text

    def request_stop(self):
        if self.paused_jobs and not self.running:
            for key, _ in self.paused_jobs:
                self.set_row_status(key, '已停止')
            self.paused_jobs, self.paused_settings = [], None
            self.pause.clear()
            self.status.set('已停止；未完成文件已保留，可重新开始下载。')
            self.transfer_summary.set(self.status.get())
            self.update_buttons()
            return
        if not self.running and self._preview_scheduler is not None:
            for key in list(self.items):
                item = self.items[key]
                if item.get('info_pending') or item.get('cover_pending'):
                    self.cancel_preview_item(key)
            self.status.set('已取消解析和封面获取；已取得的信息保留，可单独重试。')
            self.update_buttons()
            return
        self.stop.set()
        self.clear_segments()
        self.status.set('正在停止当前任务…')
        self.transfer_summary.set('正在停止网络请求与文件处理，保留未完成文件')
        self.progress_detail.set('正在停止；解析与组件更新将在当前请求返回后结束。')
        self.update_buttons()

    def request_pause(self):
        if self._closing:
            return
        if not self.running:
            if self.paused_jobs and self.paused_settings is not None:
                self.output.set(str(self.paused_settings.output))
                self.mode.set('video' if self.paused_settings.download else 'metadata')
                for key, item in self.paused_jobs:
                    self.items[key]['quality'] = item.get('quality', 'best')
                self.start_download_jobs(self.paused_jobs, self.paused_settings)
                self.render_selection()
            return
        if self.task_kind != 'download' or self.pause.is_set() or self.stop.is_set():
            return
        self.pause.set()
        self.stop.set()
        self.clear_segments()
        self.progress.stop()
        self.status.set('正在立刻暂停当前下载…')
        self.progress_title.set('正在暂停…')
        self.transfer_summary.set('正在中断下载和文件处理，保留已下载部分')
        self.progress_detail.set('正在中断下载和文件处理，保留已下载部分')
        self.update_buttons()

    def close(self):
        if self._closing:
            return
        self._closing = True
        self.cancel_auto_parse_timer()
        self._auto_parse_pending = False
        if self._preview_scheduler is not None:
            self._preview_scheduler.shutdown()
        if dialog := getattr(self, 'history_dialog', None):
            dialog.cancel_refresh()
        if self.running:
            self.request_stop()
            self.status.set('正在停止后台任务并关闭窗口…')
        else:
            self.paused_jobs, self.paused_settings = [], None
            if not self.workers_alive():
                self.destroy_window()
            else:
                self.update_buttons()
                self.status.set('正在等待后台任务结束并关闭窗口…')

    def workers_alive(self):
        self._background_workers = [worker for worker in self._background_workers if worker.is_alive()]
        workers = [self._worker, *self._background_workers]
        for name in ('history_dialog', 'site_dialog'):
            if dialog := getattr(self, name, None):
                workers.append(getattr(dialog, '_worker', None))
        return (any(worker is not None and worker.is_alive() for worker in workers)
                or self._preview_scheduler is not None and self._preview_scheduler.workers_alive())

    def destroy_window(self):
        self.cancel_auto_parse_timer()
        self.remember_output()
        self.notifier.close()
        self.progress.stop()
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    window = create_root()
    try:
        paths = load_paths()
        paths.ensure(install_dir=ROOT)
    except (OSError, ValueError) as exc:
        messagebox.showerror('无法打开 VideoCollector 数据目录', str(exc), parent=window)
        window.destroy()
        raise SystemExit(1)
    App(window, paths=paths)
    window.mainloop()
