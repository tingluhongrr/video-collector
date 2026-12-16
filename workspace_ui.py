"""Presentation-only workspace; all task commands remain on gui.App."""
import tkinter as tk
from tkinter import ttk, font as tkfont
from PIL import ImageTk

from app_version import APP_VERSION
from site_config import download_file_preferences
from ui_theme import FONT
from ui_components import RoundedCard
from ui_icons import navigation_icon


class WorkspaceUI:
    def build_workspace(self):
        self.rounded_cards = []
        shell = ttk.Frame(self.root, style='Page.TFrame')
        shell.pack(fill='both', expand=True)
        shell.rowconfigure(0, weight=1)
        shell.columnconfigure(1, weight=1)
        self.build_navigation(shell)
        outer = ttk.Frame(shell, padding=(14, 12, 14, 8), style='Page.TFrame')
        outer.grid(row=0, column=1, sticky='nsew')
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        heading = ttk.Frame(outer, style='Page.TFrame')
        heading.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        ttk.Label(heading, text='视频采集', style='PageTitle.TLabel').pack(side='left')
        ttk.Label(heading, text='Bilibili  /  YouTube  /  抖音', style='PageSub.TLabel').pack(side='right')
        self.workspace_split = split = ttk.Panedwindow(outer, orient='horizontal')
        split.grid(row=1, column=0, sticky='nsew')
        split.bind('<Configure>', self.keep_workspace_usable, add='+')
        self.left_workspace = left = ttk.Frame(split, style='Page.TFrame', width=350)
        right_card = RoundedCard(split, self, padding=10, width=450)
        self.rounded_cards.append(right_card)
        right = right_card.body
        split.add(left, weight=1)
        split.add(right_card, weight=1)
        self.build_input(left)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.preview_canvas = self.native(tk.Canvas(right, highlightthickness=0, width=1, height=1), bg='card')
        self.preview_canvas.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(right, orient='vertical', command=self.preview_canvas.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.preview_canvas.configure(yscrollcommand=scrollbar.set)
        self.preview_body = ttk.Frame(self.preview_canvas, padding=(0, 0, 8, 8), style='Card.TFrame')
        self.preview_window = self.preview_canvas.create_window((0, 0), window=self.preview_body, anchor='nw')
        self.preview_body.bind('<Configure>', lambda _: self.preview_canvas.configure(scrollregion=self.preview_canvas.bbox('all')))
        self.preview_canvas.bind('<Configure>', self.resize_preview)
        self.root.bind('<MouseWheel>', self.scroll_preview, add='+')
        self.build_preview(self.preview_body)
        options = ttk.Frame(right, style='Card.TFrame', padding=(0, 8, 0, 0))
        options.grid(row=1, column=0, columnspan=2, sticky='ew')
        self.build_download_options(options)
        self.build_download_actions(right)
        self.build_download_center(outer)
        self.status_label = ttk.Label(outer, textvariable=self.status, style='PageMuted.TLabel', width=1)
        self.status_label.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        for widget, variable in ((self.status_label, self.status), (self.detail_label, self.progress_detail),
                                 (self.progress_heading, self.progress_title)):
            self.bind_text_hint(widget, variable)
        outer.bind('<Configure>', self.resize_status)
        self.mode.trace_add('write', lambda *_: self.update_buttons())
        self.root.after(30, self.balance_workspace)
        self.root.bind('<Configure>', self.keep_workspace_usable, add='+')

    def balance_workspace(self):
        width = self.workspace_split.winfo_width()
        if width > 10:
            self.workspace_split.sashpos(0, max(0, (width - 6) // 2))

    def keep_workspace_usable(self, event):
        if not hasattr(self, 'download_button'):
            return
        # Keep the user's 1:1 workspace ratio and 1:2 input/queue ratio on resize.
        compact = self.left_workspace.winfo_height() < 480
        if compact != getattr(self, '_compact_input', None):
            self._compact_input = compact
            padding = 4 if compact else 10
            self.link_card.body.grid_configure(padx=padding, pady=padding)
            self.input_heading.grid_configure(pady=(0, 2 if compact else 8))
            self.input_actions.grid_configure(pady=(2 if compact else 8, 0))
            self.links.configure(pady=2 if compact else 6)
            self.preview_button.configure(style='Compact.Accent.TButton' if compact else 'Accent.TButton')
            self.import_button.configure(style='Compact.TButton' if compact else 'TButton')
            self.clear_button.configure(style='Compact.Ghost.TButton' if compact else 'Ghost.TButton')
        self.balance_workspace()

    def build_navigation(self, shell):
        self.sidebar = side = ttk.Frame(shell, padding=(10, 18, 10, 12), style='Header.TFrame')
        side.grid(row=0, column=0, sticky='ns')
        side.columnconfigure(0, weight=1)
        self.brand_icon = self.app_icon.subsample(10, 10)
        self.native(tk.Label(side, image=self.brand_icon, borderwidth=0), bg='navy').grid(row=0, column=0, sticky='w', padx=8)
        ttk.Label(side, text='VideoCollector', style='Header.TLabel', font=('Segoe UI', 10, 'bold')).grid(row=1, column=0, sticky='w', padx=8, pady=(8, 0))
        ttk.Label(side, text=f'视频采集器  v{APP_VERSION}', style='HeaderMuted.TLabel').grid(row=2, column=0, sticky='w', padx=8, pady=(3, 22))
        self.nav_buttons = {}
        entries = [('collect', '⌂', '视频采集'), ('history', '◷', '下载历史'),
                   ('logs', '≡', '运行日志'), ('settings', '⚙', '站点设置'), ('updates', '↻', '组件更新'), ('about', 'ⓘ', '关于')]
        for row, (key, icon, label) in enumerate(entries, 3):
            button = ttk.Button(side, text=f'   {label}', compound='left', style='NavSelected.TButton' if key == 'collect' else 'Nav.TButton',
                                command=lambda key=key: self.navigate(key))
            button.grid(row=row, column=0, sticky='ew', pady=3)
            self.nav_buttons[key] = button
        self.refresh_navigation_icons()
        self.history_button = self.nav_buttons['history']
        self.log_button = self.nav_buttons['logs']
        self.settings_button = self.nav_buttons['settings']
        footer_row = len(entries) + 3
        side.rowconfigure(footer_row, weight=1)
        self.theme_button = ttk.Button(side, text='亮色模式' if self.theme_mode == 'dark' else '暗色模式',
                                       style='Header.TButton', command=self.toggle_theme)
        self.theme_button.grid(row=footer_row + 1, column=0, sticky='ew', pady=(12, 6))
        self.update_button = ttk.Button(side, text='检查更新', style='Header.TButton', command=self.start_update)
        self.update_button.grid(row=footer_row + 2, column=0, sticky='ew')
        ttk.Label(side, textvariable=self.version_text, style='HeaderMuted.TLabel', wraplength=140).grid(row=footer_row + 3, column=0, sticky='w', pady=(8, 0))

    def refresh_navigation_icons(self):
        if not hasattr(self, 'nav_buttons'):
            return
        self.navigation_images = {}
        size = max(16, round(float(self.root.tk.call('tk', 'scaling')) * 10))
        selected = getattr(self, 'active_navigation', 'collect')
        for name, button in self.nav_buttons.items():
            color = self.palette['header_ink' if name == selected else 'header_muted']
            icon = ImageTk.PhotoImage(navigation_icon(name, color, size))
            self.navigation_images[name] = icon
            button.configure(image=icon)

    def navigate(self, key):
        if key in ('settings', 'updates') and self.running:
            self.connection_settings()
            return
        if key == 'collect':
            self.links.focus_set()
        elif key == 'history':
            self.show_history()
            self.history_dialog.window.bind('<Destroy>', lambda e: self.restore_navigation(e, self.history_dialog.window), add='+')
        elif key == 'logs':
            self.show_logs()
            self.log_window.bind('<Destroy>', lambda e: self.restore_navigation(e, self.log_window), add='+')
        elif key in ('settings', 'updates'):
            self.connection_settings()
            if key == 'updates':
                self.site_dialog.select_category('组件更新')
            self.site_dialog.dialog.bind('<Destroy>', lambda e: self.restore_navigation(e, self.site_dialog.dialog), add='+')
        elif key == 'about':
            self.show_about()
        self.active_navigation = key
        self.refresh_navigation_icons()
        for name, button in self.nav_buttons.items():
            button.configure(style='NavSelected.TButton' if name == key else 'Nav.TButton')

    def restore_navigation(self, event, window):
        if event.widget == window:
            self.active_navigation = 'collect'
            self.refresh_navigation_icons()
            for key, button in self.nav_buttons.items():
                button.configure(style='NavSelected.TButton' if key == 'collect' else 'Nav.TButton')

    def show_about(self):
        if getattr(self, 'about_window', None) and self.about_window.winfo_exists():
            self.about_window.lift()
            return
        window = self.about_window = tk.Toplevel(self.root)
        window.title('关于 VideoCollector')
        window.geometry('460x290')
        window.transient(self.root)
        self.native(window, bg='card')
        body = ttk.Frame(window, padding=24, style='Card.TFrame')
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='VideoCollector', style='Title.TLabel').pack(anchor='w')
        ttk.Label(body, text=f'视频采集器 v{APP_VERSION}', style='Muted.TLabel').pack(anchor='w', pady=8)
        ttk.Label(body, text='指定视频的解析、预览、下载与历史管理。\n\n仅供个人学习、研究和非商业交流。\n软件与第三方组件许可见程序目录。',
                  style='Muted.TLabel', wraplength=400, justify='left').pack(anchor='w')
        ttk.Button(body, text='关闭', command=window.destroy).pack(anchor='e', pady=(20, 0))
        window.bind('<Destroy>', lambda e: self.restore_navigation(e, window), add='+')

    def build_input(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1, uniform='left_sections')
        parent.rowconfigure(1, minsize=10)
        parent.rowconfigure(2, weight=2, uniform='left_sections')
        self.link_card = entry_shell = RoundedCard(parent, self, padding=10, radius=6)
        self.rounded_cards.append(entry_shell)
        entry_shell.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        entry_card = entry_shell.body
        entry_card.columnconfigure(0, weight=1)
        entry_card.rowconfigure(1, weight=1)
        self.input_heading = heading = ttk.Frame(entry_card, style='Card.TFrame')
        heading.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Label(heading, text='添加视频链接', style='Section.TLabel').pack(side='left')
        self.clear_button = ttk.Button(heading, text='清空', style='Ghost.TButton', command=self.clear_links)
        self.clear_button.pack(side='right')
        entry = self.native(tk.Frame(entry_card, highlightthickness=1), bg='input', highlightbackground='border')
        entry.grid(row=1, column=0, sticky='nsew')
        entry.columnconfigure(0, weight=1)
        entry.rowconfigure(0, weight=1)
        self.links = self.native(tk.Text(entry, height=1, width=1, wrap='word', font=(FONT, 9), relief='flat',
                                        padx=10, pady=6, borderwidth=0), bg='input', fg='ink', insertbackground='blue',
                                 selectbackground='selection', selectforeground='ink')
        self.links.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(entry, orient='vertical', command=self.links.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.links.configure(yscrollcommand=scrollbar.set)
        self.link_hint = self.native(tk.Label(self.links, text='粘贴链接，自动加入队列（每行一条）', font=(FONT, 9), anchor='nw'), bg='input', fg='input_hint')
        self.link_hint.place(x=10, y=6)
        self.link_hint.bind('<Button-1>', lambda _: self.links.focus_set())
        for event in ('<KeyRelease>', '<FocusIn>', '<FocusOut>'):
            self.links.bind(event, self.update_link_hint, add='+')
        self.links.bind('<<Modified>>', self.on_links_modified, add='+')
        self.links.edit_modified(False)
        self.input_actions = actions = ttk.Frame(entry_card, style='Card.TFrame')
        actions.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        actions.columnconfigure(0, weight=1)
        self.preview_button = ttk.Button(actions, text='添加并解析', style='Accent.TButton', command=self.start_preview)
        self.preview_button.grid(row=0, column=0, sticky='ew')
        self.import_button = ttk.Button(actions, text='导入 TXT', command=self.import_file)
        self.import_button.grid(row=0, column=1, padx=(8, 0))
        self.queue_card = queue_shell = RoundedCard(parent, self, padding=10)
        self.rounded_cards.append(queue_shell)
        queue_shell.grid(row=2, column=0, sticky='nsew', padx=(0, 8))
        queue = queue_shell.body
        queue.rowconfigure(1, weight=1)
        queue.columnconfigure(0, weight=1)
        toolbar = ttk.Frame(queue, style='Card.TFrame')
        toolbar.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        ttk.Label(toolbar, text='视频队列', style='Section.TLabel').pack(side='left')
        ttk.Label(toolbar, textvariable=self.queue_count, style='Muted.TLabel').pack(side='left', padx=6)
        self.remove_button = ttk.Button(toolbar, text='移除', style='Ghost.TButton', command=self.remove_selected)
        self.remove_button.pack(side='right')
        self.select_all_button = ttk.Button(toolbar, text='全选', style='Ghost.TButton', command=self.select_all)
        self.select_all_button.pack(side='right')
        table = ttk.Frame(queue, style='Card.TFrame')
        table.grid(row=1, column=0, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        # Keep title/status first for existing insertion and result-update interfaces.
        columns = ('title', 'status', 'selected', 'author', 'duration', 'more')
        self.queue_columns = ('selected', 'title', 'author', 'duration', 'status', 'more')
        self.tree = ttk.Treeview(table, columns=columns, displaycolumns=self.queue_columns, show='headings',
                                 selectmode='extended', height=5, style='Queue.Treeview')
        for name, label, width in [('selected', '☐', 32), ('title', '视频标题', 160), ('author', '作者', 80),
                                   ('duration', '时长', 56), ('status', '任务状态', 88), ('more', '操作', 42)]:
            self.tree.heading(name, text=label, anchor='w', command=self.select_all if name == 'selected' else lambda: None)
            self.tree.column(name, width=width, minwidth=width if name != 'title' else 90,
                             stretch=name == 'title', anchor='center' if name in ('selected', 'duration', 'more') else 'w')
        self.tree.grid(row=0, column=0, sticky='nsew')
        self.queue_vscroll = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview,
                                           style='Queue.Vertical.TScrollbar')
        self.queue_hscroll = ttk.Scrollbar(table, orient='horizontal', command=self.tree.xview,
                                           style='Queue.Horizontal.TScrollbar')
        self.queue_vscroll.grid(row=0, column=1, sticky='ns')
        self.queue_hscroll.grid(row=1, column=0, sticky='ew')
        self.queue_vscroll.grid_remove()
        self.queue_hscroll.grid_remove()
        self._queue_scroll_probe = False
        self._queue_item_count = 0
        table.bind('<Configure>', self.recheck_queue_scrollbars, add='+')
        self.tree.configure(yscrollcommand=lambda first, last: self.update_queue_scrollbar(self.queue_vscroll, first, last),
                            xscrollcommand=lambda first, last: self.update_queue_scrollbar(self.queue_hscroll, first, last))
        self.queue_empty = self.native(tk.Label(self.tree, text='还没有视频\n添加链接，自动解析信息与封面', font=(FONT, 9), justify='center'), fg='muted', bg='card')
        self.queue_empty.place(relx=.5, rely=.58, anchor='center')
        self.tree.bind('<<TreeviewSelect>>', self.queue_selection_changed)
        self.tree.bind('<Button-1>', self.queue_click, add='+')
        self.tree.bind('<Button-3>', self.queue_menu, add='+')
        self.tree.bind('<Configure>', lambda _: self.refresh_queue_cells())
        self.tree.bind('<Motion>', self.queue_hover)
        self.tree.bind('<Leave>', self.hide_queue_hint)
        self.update_tree_colors()

    def clear_links(self):
        if not self.running and not self.paused_jobs and not self._closing:
            self.cancel_auto_parse_timer()
            self._auto_parse_pending = False
            self._auto_seen_urls.clear()
            self.links.delete('1.0', 'end')
            self.links.edit_modified(False)
            self.update_link_hint()

    def select_all(self):
        children = self.tree.get_children()
        self.tree.selection_set(() if len(self.tree.selection()) == len(children) else children)

    def remove_selected(self):
        if self.paused_jobs or self._closing or self.running and self.task_kind != 'download':
            return
        selection = list(self.tree.selection())
        with self._queue_lock:
            removable = [key for key in selection if not self.running or key != self._active_download_key]
            if self.running:
                self._removed_download_keys.update(removable)
        for key in removable:
            self.cancel_preview_item(key)
            self.tree.delete(key)
            self.items.pop(key, None)
        self.refresh_queue()
        self.render_selection()

    def queue_selection_changed(self, _=None):
        self.refresh_queue_cells()
        self.render_selection()

    def update_queue_scrollbar(self, scrollbar, first, last):
        scrollbar.set(first, last)
        if self._queue_scroll_probe:
            return
        overflow = bool(self.items) and (float(first) > 0.0 or float(last) < 1.0)
        if overflow and not scrollbar.winfo_manager():
            scrollbar.grid()
        elif not overflow and scrollbar.winfo_manager():
            scrollbar.grid_remove()

    def recheck_queue_scrollbars(self, _=None):
        if self._queue_scroll_probe or not (self.queue_vscroll.winfo_manager() or self.queue_hscroll.winfo_manager()):
            return
        self._queue_scroll_probe = True
        self.queue_vscroll.grid_remove()
        self.queue_hscroll.grid_remove()
        self.root.after_idle(self.refresh_queue_scrollbars)

    def refresh_queue_scrollbars(self):
        count = len(self.items)
        if count < self._queue_item_count:
            self.recheck_queue_scrollbars()
        self._queue_item_count = count
        if self._queue_scroll_probe:
            table = self.tree.master
            if (self.tree.winfo_width(), self.tree.winfo_height()) != (table.winfo_width(), table.winfo_height()):
                return
            self._queue_scroll_probe = False
        self.update_queue_scrollbar(self.queue_vscroll, *self.tree.yview())
        self.update_queue_scrollbar(self.queue_hscroll, *self.tree.xview())

    def refresh_queue_cells(self):
        self.refresh_queue_scrollbars()
        selected = set(self.tree.selection())
        font = tkfont.Font(self.root, font=(FONT, 9))
        width = max(20, self.tree.column('title', 'width') - 18)
        for key in self.tree.get_children():
            item = self.items.get(key, {})
            data = item.get('preview') or {}
            title = str(data.get('title') or item.get('url') or self.tree.set(key, 'title'))
            short = title
            if font.measure(short) > width:
                lo, hi = 0, len(title)
                while lo < hi:
                    middle = (lo + hi + 1) // 2
                    if font.measure(title[:middle] + '…') <= width:
                        lo = middle
                    else:
                        hi = middle - 1
                short = title[:lo] + '…'
            self.tree.set(key, 'title', short)
            self.tree.set(key, 'selected', '☑' if key in selected else '☐')
            self.tree.set(key, 'author', data.get('uploader') or '—')
            duration = data.get('duration')
            self.tree.set(key, 'duration', self.format_duration(duration))
            self.tree.set(key, 'more', '···')

    @staticmethod
    def format_duration(seconds):
        if seconds is None:
            return '—'
        hours, rest = divmod(max(0, int(seconds)), 3600)
        minutes, seconds = divmod(rest, 60)
        return f'{hours}:{minutes:02}:{seconds:02}' if hours else f'{minutes:02}:{seconds:02}'

    def queue_column(self, x):
        column = self.tree.identify_column(x)
        return self.queue_columns[int(column[1:]) - 1] if column and column != '#0' else ''

    def queue_click(self, event):
        key = self.tree.identify_row(event.y)
        if not key:
            return
        if self.queue_column(event.x) == 'selected':
            if key in self.tree.selection():
                self.tree.selection_remove(key)
            else:
                self.tree.selection_add(key)
            self.tree.focus(key)
            return 'break'
        if self.queue_column(event.x) == 'more':
            return self.queue_menu(event)

    def queue_menu(self, event):
        key = self.tree.identify_row(event.y)
        if not key:
            return
        if key not in self.tree.selection():
            self.tree.selection_set(key)
        self.tree.focus(key)
        self.render_selection()
        menu = tk.Menu(self.root, tearoff=False, bg=self.palette['card'], fg=self.palette['ink'],
                       activebackground=self.palette['selection'], activeforeground=self.palette['selection_ink'],
                       disabledforeground=self.palette['muted'])
        idle = not self.running and not self.paused_jobs and not self._closing
        download_reason = self.download_selected_hint.get()
        download_suffix = f'（{download_reason.rstrip("。 ")}）' if download_reason else ''
        download_state = 'disabled' if download_reason else 'normal'
        menu.add_command(label='下载所选' + download_suffix, command=lambda: self.start_download(list(self.tree.selection())), state=download_state)
        retryable = idle and any(not self.items.get(selected, {}).get('info_pending') and
                                (not self.items.get(selected, {}).get('preview') or
                                 self.missing_preview_fields(self.items[selected]['preview']))
                                for selected in self.tree.selection())
        menu.add_command(label='重试解析所选', command=self.retry_preview_selected, state='normal' if retryable else 'disabled')
        menu.add_command(label='重新解析所选', command=self.refresh_preview_selected,
                         state='normal' if idle else 'disabled')
        retry_cover = any(self.items.get(selected, {}).get('preview') and
                          not self.items[selected].get('cover_pending') and
                          not (self.items[selected].get('cover') and self.items[selected].get('cover_state') == '获取成功')
                          for selected in self.tree.selection())
        menu.add_command(label='重试封面所选', command=self.retry_cover_selected,
                         state='normal' if retry_cover and not self._closing else 'disabled')
        menu.add_command(label='取消解析与封面', command=self.cancel_preview_selected,
                         state='normal' if not self._closing and any(
                             self.items.get(selected, {}).get('info_pending') or self.items.get(selected, {}).get('cover_pending')
                             for selected in self.tree.selection()) else 'disabled')
        menu.add_command(label='打开文件', command=self.open_selected_file, state=self.open_file_button.cget('state'))
        menu.add_command(label='定位文件夹', command=self.locate_selected_file, state=self.locate_button.cget('state'))
        menu.add_command(label='重新下载' + download_suffix, command=self.redownload_selected, state=download_state)
        menu.add_separator()
        menu.add_command(label='全选 / 取消全选', command=self.select_all)
        menu.add_command(label='移除所选', command=self.remove_selected, state=self.remove_button.cget('state'))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def hide_queue_hint(self, _=None):
        self._queue_hovered = None
        if getattr(self, '_queue_hint_job', None):
            self.root.after_cancel(self._queue_hint_job)
            self._queue_hint_job = None
        if getattr(self, '_queue_hint', None):
            self._queue_hint.destroy()
            self._queue_hint = None

    def queue_hover(self, event):
        key = self.tree.identify_row(event.y)
        column = self.queue_column(event.x)
        identity = (key, column)
        if identity == getattr(self, '_queue_hovered', None):
            return
        self.hide_queue_hint()
        self._queue_hovered = identity
        if not key or column not in ('title', 'author', 'status'):
            return
        item = self.items.get(key, {})
        data = item.get('preview') or {}
        text = (data.get('title') or item.get('url') or self.tree.set(key, 'title')) if column == 'title' else (
            data.get('uploader') or '—') if column == 'author' else (
            item.get('error') or (item.get('download_result') or {}).get('hint')
            or (item.get('download_result') or {}).get('error') or self.tree.set(key, 'status'))
        x, y = event.x_root, event.y_root
        def show():
            self._queue_hint_job = None
            self._queue_hint = popup = tk.Toplevel(self.root)
            popup.overrideredirect(True)
            self.native(tk.Label(popup, text=text, wraplength=500, justify='left', padx=10, pady=8, font=(FONT, 9)), bg='card', fg='ink').pack()
            popup.update_idletasks()
            popup.geometry(f'+{min(x + 12, self.root.winfo_screenwidth() - popup.winfo_reqwidth() - 10)}+{min(y + 20, self.root.winfo_screenheight() - popup.winfo_reqheight() - 10)}')
        self._queue_hint_job = self.root.after(500, show)

    def build_preview(self, parent):
        self.cover_section = ttk.Frame(parent, style='Card.TFrame')
        self.cover_section.pack(fill='x', pady=(0, 12))
        self.cover = self.native(tk.Label(self.cover_section, font=(FONT, 9), borderwidth=0, compound='bottom'),
                                 bg='cover', fg='cover_text')
        self.cover.pack(fill='x')
        self.show_cover(None, '添加链接，开启视频预览')
        ttk.Separator(parent).pack(fill='x', pady=(0, 10))
        self.information_section = info = ttk.Frame(parent, style='Card.TFrame')
        info.pack(fill='x', pady=(0, 8))
        self.title_label = ttk.Label(info, text='选择视频，查看详情', style='Title.TLabel', wraplength=440)
        self.title_label.pack(fill='x')
        self.author_label = ttk.Label(info, text='作者 —    ·    时长 —', style='Muted.TLabel', wraplength=440)
        self.author_label.pack(fill='x', pady=(8, 8))
        self.platform_label = ttk.Label(info, text='等待预览', style='Badge.TLabel')
        self.platform_label.pack(anchor='w')
        self.available_quality = ttk.Label(info, text='可用画质 —', style='Muted.TLabel', wraplength=440)
        self.available_quality.pack(fill='x', pady=(8, 6))
        self.description = ttk.Label(info, text='在左侧队列选择视频，查看视频信息。',
                                     style='Muted.TLabel', wraplength=440, justify='left')
        self.description.pack(fill='x', pady=(0, 8))
        # Retain the existing quality hint interface without another information tab.
        self.quality_note = ttk.Label(info, text='解析后显示当前可用清晰度', style='Muted.TLabel')

    def build_download_options(self, parent):
        self.detail_tabs = tabs = ttk.Notebook(parent)
        tabs.pack(fill='x')
        download = ttk.Frame(tabs, style='Card.TFrame', padding=(4, 8))
        location = ttk.Frame(tabs, style='Card.TFrame', padding=(4, 8))
        for page, label in ((download, '下载设置'), (location, '文件位置')):
            tabs.add(page, text=label)
        row = ttk.Frame(download, style='Card.TFrame')
        row.pack(fill='x')
        ttk.Label(row, text='下载画质').pack(side='left', padx=(0, 8))
        self.quality_combo = ttk.Combobox(row, textvariable=self.quality, state='disabled', width=12)
        self.quality_combo.pack(side='left', fill='x', expand=True)
        self.quality_combo.bind('<<ComboboxSelected>>', self.set_quality)
        self.bind_text_hint(self.quality_combo, self.quality_note)
        row = ttk.Frame(download, style='Card.TFrame')
        row.pack(fill='x', pady=(5, 5))
        self.mode_buttons = []
        video_label = '视频 + 信息' if download_file_preferences(self.config)['save_metadata'] else '仅视频'
        for text, value in [(video_label, 'video'), ('仅保存信息', 'metadata')]:
            button = ttk.Radiobutton(row, text=text, variable=self.mode, value=value)
            button.pack(side='left', padx=(0, 10))
            self.mode_buttons.append(button)
        row = ttk.Frame(download, style='Card.TFrame')
        row.pack(fill='x')
        ttk.Label(row, text='保存位置').pack(side='left', padx=(0, 8))
        self.output_entry = ttk.Entry(row, textvariable=self.output, width=6)
        self.output_entry.bind('<FocusOut>', lambda _: self.remember_output())
        self.output_entry.bind('<Return>', lambda _: self.remember_output())
        self.output_entry.pack(side='left', fill='x', expand=True)
        self.output_button = self.choose_output_button = ttk.Button(row, text='浏览…', command=self.choose_output)
        self.output_button.pack(side='left', padx=(6, 0))
        self.file_location = tk.StringVar(value='下载完成后显示原文件位置')
        self.file_location_label = ttk.Label(location, textvariable=self.file_location, style='Muted.TLabel', wraplength=360)
        self.file_location_label.pack(fill='x', pady=(0, 8))
        self.bind_text_hint(self.file_location_label, self.file_location)
        row = ttk.Frame(location, style='Card.TFrame')
        row.pack(fill='x')
        self.open_file_button = ttk.Button(row, text='打开文件', command=self.open_selected_file, state='disabled')
        self.locate_button = ttk.Button(row, text='定位文件夹', command=self.locate_selected_file, state='disabled')
        self.redownload_button = ttk.Button(row, text='重新下载', command=self.redownload_selected, state='disabled')
        for button in (self.open_file_button, self.locate_button, self.redownload_button):
            button.pack(side='left', padx=(0, 6))

    def build_download_actions(self, parent):
        row = ttk.Frame(parent, padding=(0, 8, 0, 0), style='Card.TFrame')
        row.grid(row=2, column=0, columnspan=2, sticky='ew')
        row.columnconfigure(0, weight=1)
        self.download_button = ttk.Button(row, text='下载所选', style='Accent.TButton', command=lambda: self.start_download(list(self.tree.selection())), state='disabled')
        self.download_button.grid(row=0, column=0, sticky='ew')
        self.all_button = ttk.Button(row, text='下载全部', command=lambda: self.start_download(list(self.items)), state='disabled')
        self.all_button.grid(row=0, column=1, padx=6)
        self.download_selected_hint = tk.StringVar(self.root, value=self.download_disabled_reason((), selection=True))
        self.download_all_hint = tk.StringVar(self.root, value=self.download_disabled_reason(()))
        self.bind_text_hint(self.download_button, self.download_selected_hint, hide_on_change=True)
        self.bind_text_hint(self.all_button, self.download_all_hint, hide_on_change=True)
        self.open_button = ttk.Button(row, text='打开目录', style='Ghost.TButton', command=self.open_output)
        self.open_button.grid(row=0, column=2)
        row.bind('<Configure>', self.resize_download_actions, add='+')

    def resize_download_actions(self, event):
        required = sum(button.winfo_reqwidth() for button in (self.download_button, self.all_button, self.open_button)) + 12
        wrapped = event.width < required
        if wrapped == getattr(self, '_download_actions_wrapped', False):
            return
        self._download_actions_wrapped = wrapped
        self.open_button.grid_configure(row=1 if wrapped else 0, column=0 if wrapped else 2,
                                        columnspan=2 if wrapped else 1, sticky='e' if wrapped else '',
                                        pady=(4, 0) if wrapped else 0)

    def build_download_center(self, parent):
        self.current_task = tk.StringVar(value='当前没有下载任务')
        self.transfer_summary = tk.StringVar(value='等待任务开始')
        self.progress_panel = progress_shell = RoundedCard(parent, self, padding=10)
        self.rounded_cards.append(progress_shell)
        progress_shell.grid(row=2, column=0, sticky='ew', pady=(10, 0))
        panel = progress_shell.body
        row = ttk.Frame(panel, style='Card.TFrame')
        row.pack(fill='x')
        row.columnconfigure(1, weight=1)
        self.progress_panel_title = ttk.Label(row, text='下载进度', style='Section.TLabel')
        self.progress_panel_title.grid(row=0, column=0, padx=(0, 10))
        self.progress_heading = ttk.Label(row, textvariable=self.progress_title, style='Muted.TLabel', width=1)
        self.progress_heading.grid(row=0, column=1, sticky='ew')
        ttk.Label(row, textvariable=self.percent, style='Badge.TLabel').grid(row=0, column=2, padx=8)
        self.pause_button = ttk.Button(row, text='立刻暂停', style='Danger.TButton', command=self.request_pause, state='disabled')
        self.pause_button.grid(row=0, column=3, padx=(0, 6))
        self.stop_button = ttk.Button(row, text='停止任务', style='Danger.TButton', command=self.request_stop, state='disabled')
        self.stop_button.grid(row=0, column=4)
        task_row = ttk.Frame(panel, style='Card.TFrame')
        task_row.pack(fill='x', pady=(4, 3))
        task_row.columnconfigure(0, weight=1)
        self.task_label = ttk.Label(task_row, textvariable=self.current_task, style='Muted.TLabel', width=1)
        self.task_label.grid(row=0, column=0, sticky='ew')
        self.bind_text_hint(self.task_label, self.current_task)
        self.transfer_mode_label = ttk.Label(task_row, textvariable=self.segment_detail, style='Muted.TLabel')
        self.transfer_mode_label.grid(row=0, column=1, padx=(8, 0))
        self.bind_text_hint(self.transfer_mode_label, self.transfer_summary)
        # Both renderers share one slot. The ordinary progress widget keeps all
        # original values/animation; real segment data paints over it when present.
        self.progress_slot = ttk.Frame(panel, style='Card.TFrame')
        self.progress_slot.pack(fill='x', pady=(0, 6))
        self.progress_slot.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(self.progress_slot, maximum=100, style='Blue.Horizontal.TProgressbar')
        self.progress.grid(row=0, column=0, sticky='ew')
        self.segment_row = ttk.Frame(self.progress_slot, style='Card.TFrame')
        self.segment_canvas = self.native(tk.Canvas(self.segment_row, height=16, width=1,
                                                     highlightthickness=0, borderwidth=0), bg='card')
        self.segment_canvas.pack(fill='both', expand=True)
        self.segment_canvas.bind('<Configure>', lambda _: self.draw_segments())
        self.bind_text_hint(self.segment_canvas, self.segment_detail)
        detail = ttk.Frame(panel, style='Card.TFrame')
        detail.pack(fill='x')
        detail.columnconfigure(0, weight=1)
        self.detail_label = ttk.Label(detail, textvariable=self.progress_detail, style='Muted.TLabel', width=1)
        self.detail_label.grid(row=0, column=0, sticky='ew')
        self.notify_toggle = ttk.Checkbutton(detail, text='完成提醒', variable=self.notifications_enabled,
                                            command=self.save_notification_preference)
        self.notify_toggle.grid(row=0, column=1, sticky='e', padx=(8, 0))


    def update_task_display(self, event):
        item = self.items.get(event.get('key'), {})
        data = item.get('preview') or {}
        name = data.get('title') or item.get('url') or event.get('filename') or '当前任务'
        self.current_task.set(str(name))
        if event.get('stage') == 'downloading':
            mode = event.get('collector_transfer_mode')
            label = f'HTTP 并发分段 · {len(self.segment_values)} 段' if mode == 'segmented' and self.segment_values else (
                '常规下载 · 未启用并发分段' if mode == 'ordinary' else '正在传输 · 由下载器报告进度')
            self.transfer_summary.set(label + '\n' + self.progress_detail.get())
        else:
            self.transfer_summary.set(self.progress_title.get() + '\n' + self.progress_detail.get())
