"""轻量桌面布局组件，不引入额外 GUI 框架。"""
import tkinter as tk
from tkinter import ttk

from ui_theme import register_native


class RoundedCard(tk.Frame):
    """圆角卡片外壳；子控件放在 body 中，仍使用正常 grid / pack 布局。

    主窗口切换主题后调用 update_colors()；所有颜色都使用主题语义角色。
    圆角区域只是画布背景，不参与点击、焦点或业务事件处理。
    """
    def __init__(self, parent, app, padding=12, surround='bg', radius=10, **kwargs):
        self.app, self.surround, self.radius = app, surround, radius
        super().__init__(parent, bg=app.palette[surround], borderwidth=0, **kwargs)
        register_native(self, bg=surround)
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, background=app.palette[surround],
                                highlightthickness=0, borderwidth=0, width=1, height=1)
        register_native(self.canvas, background=surround)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.canvas.rowconfigure(0, weight=1)
        self.canvas.columnconfigure(0, weight=1)
        self.body = ttk.Frame(self.canvas, style='Card.TFrame')
        left, top, right, bottom = self._padding(padding)
        # 内容留在圆角曲线以内；不依赖固定坐标或窗口尺寸。
        self.body.grid(row=0, column=0, sticky='nsew',
                       padx=(max(radius, left), max(radius, right)),
                       pady=(max(radius, top), max(radius, bottom)))
        self.canvas.bind('<Configure>', lambda _: self._draw(), add='+')
        self.update_colors()

    @staticmethod
    def _padding(value):
        values = (value,) if isinstance(value, (int, float)) else tuple(value)
        if len(values) == 1:
            return values * 4
        if len(values) == 2:
            return values[0], values[1], values[0], values[1]
        if len(values) == 3:
            return values[0], values[1], values[2], values[1]
        if len(values) == 4:
            return values
        raise ValueError('padding must contain one to four numbers')

    def update_colors(self):
        self.configure(background=self.app.palette[self.surround])
        self.canvas.configure(background=self.app.palette[self.surround])
        self._draw()

    def _draw(self):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.canvas.delete('card-surface')
        if width <= 1 or height <= 1:
            return
        radius = min(self.radius, width / 2, height / 2)
        # 四段二次曲线构成圆角，平面填色、不使用阴影或渐变。
        self.canvas.create_polygon(
            radius, 0, width - radius, 0, width, 0, width, radius,
            width, height - radius, width, height, width - radius, height,
            radius, height, 0, height, 0, height - radius,
            0, radius, 0, 0,
            smooth=True, splinesteps=20, fill=self.app.palette['card'], outline='',
            tags=('card-surface',))
        self.canvas.tag_lower('card-surface')
