"""下载历史窗口：读取已有报告，搜索并定位原文件。"""
import os
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from download_history import load_history, search_history, available_files
from ui_theme import apply_native_theme, register_native


def open_history_file(row, parent):
    try:
        files = available_files(row)
        if not files:
            messagebox.showinfo('原文件未找到', '原位置没有完整的 MP4 文件。可添加以前的保存目录查找，或重新下载。', parent=parent)
            return
        os.startfile(files[0])
    except OSError as exc:
        messagebox.showerror('打开失败', str(exc), parent=parent)


def locate_history_file(row, parent):
    try:
        files = available_files(row)
        if files:
            subprocess.Popen(['explorer.exe', '/select,' + str(files[0].resolve())])
        elif row.get('directory') and Path(row['directory']).is_dir():
            os.startfile(Path(row['directory']))
        else:
            messagebox.showinfo('原位置未找到', '原文件夹不存在。可在下载历史中添加以前的保存目录，再点击刷新。', parent=parent)
    except OSError as exc:
        messagebox.showerror('定位失败', str(exc), parent=parent)


class HistoryWindow:
    def __init__(self, app):
        self.app = app
        self.rows, self.visible = [], {}
        self._generation = 0
        self._loading, self._refresh_pending, self._closed = False, False, False
        self._worker = None
        self.window = window = tk.Toplevel(app.root)
        window.title('下载历史 · 视频采集器')
        window.geometry(f'{min(1060, window.winfo_screenwidth() - 80)}x{min(640, window.winfo_screenheight() - 100)}')
        window.minsize(760, 430)
        register_native(window, bg='bg')
        outer = ttk.Frame(window, padding=20, style='Page.TFrame')
        outer.pack(fill='both', expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)
        header = ttk.Frame(outer, padding=(0, 2, 0, 6), style='Page.TFrame')
        header.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        ttk.Label(header, text='下载历史', style='History.Title.TLabel').pack(anchor='w')
        ttk.Label(header, text='按标题、链接、编号或路径搜索 · 双击定位文件',
                  style='PageMuted.TLabel').pack(anchor='w', pady=(5, 0))
        searchbar = ttk.Frame(outer, padding=12, style='Card.TFrame')
        searchbar.grid(row=2, column=0, sticky='ew', pady=(0, 10))
        searchbar.columnconfigure(1, weight=1)
        ttk.Label(searchbar, text='搜索', style='Muted.TLabel').grid(row=0, column=0, padx=(0, 8), sticky='w')
        self.query = tk.StringVar()
        self.search_entry = ttk.Entry(searchbar, textvariable=self.query)
        self.search_entry.grid(row=0, column=1, sticky='ew')
        self.add_button = ttk.Button(searchbar, text='添加旧下载目录', command=self.add_directory)
        self.add_button.grid(row=0, column=2, padx=8)
        self.refresh_button = ttk.Button(searchbar, text='刷新', command=self.refresh)
        self.refresh_button.grid(row=0, column=3)
        table_border = tk.Frame(outer, highlightthickness=0)
        register_native(table_border, background='card', highlightbackground='border')
        table_border.grid(row=3, column=0, sticky='nsew')
        table = ttk.Frame(table_border, style='Card.TFrame')
        table.pack(fill='both', expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=('title', 'state', 'date', 'path'), show='headings', selectmode='browse')
        for name, label, width in [('title', '视频标题 / 编号', 280), ('state', '文件状态', 130),
                                   ('date', '下载日期', 110), ('path', '保存位置', 420)]:
            self.tree.heading(name, text=label)
            self.tree.column(name, width=width, minwidth=90, stretch=name in ('title', 'path'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        vertical = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(table, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.empty_state = tk.Label(self.tree, text='还没有下载记录\n完成下载后可在这里查找和重新下载',
                                    font=('Microsoft YaHei UI', 10), justify='center')
        register_native(self.empty_state, background='card', foreground='muted')
        self.summary = tk.StringVar(value='正在读取历史记录…')
        ttk.Label(outer, textvariable=self.summary, style='PageMuted.TLabel').grid(row=4, column=0, sticky='w', pady=(10, 6))
        self.details = tk.StringVar(value='选择一条记录，查看链接和保存位置。')
        details = ttk.Label(outer, textvariable=self.details, style='Muted.TLabel', wraplength=950,
                            justify='left', padding=(12, 10))
        details.grid(row=5, column=0, sticky='ew', pady=(0, 10))
        window.bind('<Configure>', lambda _: details.configure(wraplength=max(300, window.winfo_width() - 40)))
        actions = ttk.Frame(outer, style='Page.TFrame')
        actions.grid(row=6, column=0, sticky='ew')
        self.open_button = ttk.Button(actions, text='打开文件', command=self.open_selected, state='disabled')
        self.open_button.pack(side='left')
        self.locate_button = ttk.Button(actions, text='定位文件夹', command=self.locate_selected, state='disabled')
        self.locate_button.pack(side='left', padx=8)
        self.copy_button = ttk.Button(actions, text='复制路径', command=self.copy_path, state='disabled')
        self.copy_button.pack(side='left')
        self.redownload_button = ttk.Button(actions, text='重新下载所选', style='Accent.TButton', command=self.redownload, state='disabled')
        self.redownload_button.pack(side='right')
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.update_actions())
        self.tree.bind('<Double-1>', lambda _: self.locate_selected())
        self.query.trace_add('write', lambda *_: self.filter_rows())
        window.bind('<Control-f>', lambda _: self.search_entry.focus_set())
        self.search_entry.bind('<Escape>', lambda _: self.query.set(''))
        window.bind('<Destroy>', lambda event: self.cancel_refresh() if event.widget == window else None, add='+')
        self.apply_theme()
        self.search_entry.focus_set()
        self.refresh()

    def apply_theme(self):
        style = ttk.Style(self.window)
        style.configure('History.Title.TLabel', background=self.app.palette['bg'],
                        foreground=self.app.palette['ink'], font=('Microsoft YaHei UI', 18, 'bold'))
        apply_native_theme(self.window, self.app.palette)
        for tag, color in [('available', 'green'), ('missing', 'red'), ('unknown', 'muted')]:
            self.tree.tag_configure(tag, foreground=self.app.palette[color])

    def refresh(self):
        if self._closed or self.app._closing:
            return
        if self._loading:
            self._refresh_pending = True
            return
        self._loading = True
        self._generation += 1
        token = self._generation
        roots = self.app.history_roots()
        data_roots = self.app.history_data_roots() if hasattr(self.app, 'history_data_roots') else ()
        self.summary.set('正在读取下载记录并检查原位置…')
        self.refresh_button.configure(state='disabled')

        def work():
            try:
                rows = load_history(roots, data_roots=data_roots) if data_roots else load_history(roots)
                error = ''
            except Exception as exc:
                rows, error = [], str(exc)
            self.app.events.put(('history_loaded', (self, token, rows, error)))

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()
        self.app.track_worker(self._worker)

    def loaded(self, token, rows, error=''):
        if token != self._generation or self._closed:
            return
        self._loading = False
        self.refresh_button.configure(state='normal')
        self.rows = rows
        self.filter_rows()
        if error:
            self.summary.set('读取历史失败：' + error)
        if self._refresh_pending:
            self._refresh_pending = False
            self.refresh()

    def cancel_refresh(self):
        self._closed = True
        self._refresh_pending = False

    def filter_rows(self):
        selected = self.selected()
        def identity_of(row):
            return (row.get('platform'), row.get('video_id'), row.get('url'), row.get('directory'),
                    tuple(row.get('files') or []))
        identity = identity_of(selected) if selected else None
        self.tree.delete(*self.tree.get_children())
        self.visible = {}
        labels = {'available': '文件存在', 'missing': '原文件未找到', 'unknown': '仅有下载记录'}
        for index, row in enumerate(search_history(self.rows, self.query.get())):
            key = str(index)
            self.visible[key] = row
            state = row.get('availability', 'unknown')
            self.tree.insert('', 'end', iid=key, values=(row.get('title') or row.get('video_id') or row.get('url'),
                labels.get(state, labels['unknown']), row.get('download_date', ''), row.get('directory') or row.get('output', '')),
                tags=(state,))
            if identity == identity_of(row):
                self.tree.selection_set(key)
        self.summary.set(f'显示 {len(self.visible)} / {len(self.rows)} 条记录。找不到旧文件时，可添加以前的保存目录。')
        if self.visible:
            self.empty_state.place_forget()
        else:
            self.empty_state.configure(text='没有匹配的记录\n尝试其他关键词，或按 Esc 清空搜索' if self.query.get().strip()
                                       else '还没有下载记录\n完成下载后可在这里查找和重新下载')
            self.empty_state.place(relx=.5, rely=.55, anchor='center')
        self.update_actions()

    def selected(self):
        keys = self.tree.selection()
        return self.visible.get(keys[0]) if keys else None

    def update_actions(self):
        row = self.selected() or {}
        files = available_files(row)
        directory = row.get('directory', '')
        can_locate = bool(files or directory and Path(directory).is_dir())
        self.open_button.configure(state='normal' if files else 'disabled')
        self.locate_button.configure(state='normal' if can_locate else 'disabled')
        self.copy_button.configure(state='normal' if directory or row.get('files') else 'disabled')
        self.redownload_button.configure(state='normal' if row.get('url') and not self.app.running and not self.app.paused_jobs and not self.app._closing else 'disabled')
        if row:
            text = f"链接：{row.get('url') or '旧归档没有保留原链接，请在主窗口粘贴视频链接'}\n位置：{directory or row.get('output', '')}"
            if row.get('availability') != 'available':
                text += '\n原位置未找到完整视频；移动后的文件需要添加其保存目录才能查找。'
            self.details.set(text)
        else:
            self.details.set('选择一条记录，查看链接和保存位置。')

    def add_directory(self):
        path = filedialog.askdirectory(parent=self.window, title='选择以前的视频保存根目录')
        if path:
            self.app.remember_directory(path)
            self.refresh()

    def open_selected(self):
        if row := self.selected():
            open_history_file(row, self.window)

    def locate_selected(self):
        if row := self.selected():
            locate_history_file(row, self.window)

    def copy_path(self):
        if row := self.selected():
            value = row.get('files', [None])[0] if row.get('files') else row.get('directory', '')
            self.window.clipboard_clear()
            self.window.clipboard_append(value)
            self.summary.set('路径已复制。')

    def redownload(self):
        if row := self.selected():
            self.app.redownload_history(row)
            self.update_actions()
