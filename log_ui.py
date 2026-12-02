"""运行日志视图；数据始终来自主窗口已有的日志事件队列。"""
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ui_theme import apply_native_theme, register_native


def message_level(message):
    """仅为显示推断级别，不改写日志内容或影响任务处理。"""
    text = str(message).lower()
    if any(word in text for word in ('error', 'exception', 'traceback', '失败', '错误')):
        return 'error'
    if any(word in text for word in ('warning', 'warn:', '警告', '回退', '重试')):
        return 'warning'
    return 'info'


class LogWindow:
    def __init__(self, app):
        self.app = app
        self.window = window = tk.Toplevel(app.root)
        window.title('运行日志 · 视频采集器')
        window.geometry('900x560')
        window.minsize(650, 380)
        register_native(window, bg='bg')
        outer = ttk.Frame(window, padding=16, style='Page.TFrame')
        outer.pack(fill='both', expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)
        header = ttk.Frame(outer, style='Page.TFrame')
        header.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        ttk.Label(header, text='运行日志', style='PageTitle.TLabel').pack(anchor='w')
        ttk.Label(header, text='处理过程与错误详情', style='PageSub.TLabel').pack(anchor='w', pady=(3, 0))
        tools = ttk.Frame(outer, style='Page.TFrame')
        tools.grid(row=1, column=0, sticky='ew', pady=(0, 10))
        tools.columnconfigure(1, weight=1)
        ttk.Label(tools, text='搜索', style='PageMuted.TLabel').grid(row=0, column=0, padx=(0, 8))
        self.query = tk.StringVar()
        self.search_entry = ttk.Entry(tools, textvariable=self.query)
        self.search_entry.grid(row=0, column=1, sticky='ew')
        self.level = tk.StringVar(value='全部级别')
        self.level_combo = ttk.Combobox(tools, textvariable=self.level, state='readonly', width=9,
                                       values=('全部级别', '错误', '警告', '普通信息'))
        self.level_combo.grid(row=0, column=2, padx=(8, 0))
        self.clear_button = ttk.Button(tools, text='清空', command=self.clear)
        self.clear_button.grid(row=0, column=3, padx=8)
        self.export_button = ttk.Button(tools, text='导出', command=self.export)
        self.export_button.grid(row=0, column=4)
        body = ttk.Frame(outer, style='Card.TFrame')
        body.grid(row=2, column=0, sticky='nsew')
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.text = tk.Text(body, wrap='word', font=('Consolas', 10), padx=14, pady=12,
                            relief='flat', borderwidth=0, state='disabled')
        register_native(self.text, bg='log_bg', fg='log_fg', selectbackground='log_selection',
                        selectforeground='log_fg', insertbackground='log_fg')
        self.text.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.text.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.text.configure(yscrollcommand=scroll.set)
        self.summary = tk.StringVar()
        ttk.Label(outer, textvariable=self.summary, style='PageMuted.TLabel').grid(
            row=3, column=0, sticky='ew', pady=(10, 0))
        self.query.trace_add('write', lambda *_: self.refresh())
        self.level.trace_add('write', lambda *_: self.refresh())
        self.apply_theme()
        self.refresh()
        self.search_entry.focus_set()

    def apply_theme(self):
        apply_native_theme(self.window, self.app.palette)
        self.text.tag_configure('error', foreground=self.app.palette['red'])
        self.text.tag_configure('warning', foreground=self.app.palette.get('warning', self.app.palette['muted']))
        self.text.tag_configure('info', foreground=self.app.palette['log_fg'])

    def visible_messages(self):
        query = self.query.get().strip().casefold()
        level = {'错误': 'error', '警告': 'warning', '普通信息': 'info'}.get(self.level.get())
        return [str(message) for message in self.app.logs
                if (not query or query in str(message).casefold())
                and (not level or message_level(message) == level)]

    def refresh(self):
        if not self.window.winfo_exists():
            return
        previous = self.text.yview()
        messages = self.visible_messages()
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        for index, message in enumerate(messages):
            # 保持原窗口 '\n'.join(logs) 的文本语义，主题切换不改动内容。
            self.text.insert('end', ('\n' if index else '') + message, (message_level(message),))
        self.text.configure(state='disabled')
        if previous[1] >= .995:
            self.text.see('end')
        else:
            self.text.yview_moveto(previous[0])
        self.summary.set(f'显示 {len(messages)} / {len(self.app.logs)} 条 · 仅保留本次运行最近 1500 条日志')

    def clear(self):
        self.app.logs.clear()
        self.refresh()

    def export(self):
        path = filedialog.asksaveasfilename(parent=self.window, title='导出运行日志',
                    initialfile='VideoCollector-log.txt', defaultextension='.txt',
                    filetypes=[('文本文件', '*.txt'), ('全部文件', '*.*')])
        if not path:
            return
        try:
            # 导出完整的当前日志，筛选只影响查看。
            Path(path).write_text('\n'.join(map(str, self.app.logs)), encoding='utf-8-sig')
            self.summary.set('日志已导出。')
        except OSError as exc:
            messagebox.showerror('导出失败', str(exc), parent=self.window)
