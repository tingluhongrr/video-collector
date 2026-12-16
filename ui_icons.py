"""导航使用的同一套细线图标；本地绘制，无字体或外部资源依赖。"""
from PIL import Image, ImageDraw


def navigation_icon(name, color, size=18):
    """返回透明背景 PIL.Image，调用方保存对应 ImageTk.PhotoImage 引用。"""
    if not isinstance(size, int) or size < 8:
        raise ValueError('icon size must be an integer of at least 8')
    scale = 4
    unit = size * scale / 18
    result = Image.new('RGBA', (size * scale, size * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(result)
    stroke = max(1, round(1.45 * unit))

    def points(values):
        return [(round(x * unit), round(y * unit)) for x, y in values]

    def line(values, closed=False):
        values = points(values)
        if closed:
            values.append(values[0])
        draw.line(values, fill=color, width=stroke, joint='curve')
        radius = stroke / 2
        for x, y in (values[0], values[-1]):
            draw.ellipse((round(x - radius), round(y - radius),
                          round(x + radius), round(y + radius)), fill=color)

    def ellipse(bounds, fill=None):
        draw.ellipse(tuple(round(value * unit) for value in bounds),
                     outline=color, fill=fill, width=stroke)

    name = {'home': 'collect', 'download': 'downloads', 'log': 'logs',
            'update': 'updates', 'info': 'about'}.get(name, name)
    if name == 'collect':
        draw.rounded_rectangle(tuple(round(value * unit) for value in (2.5, 3.5, 15.5, 14.5)),
                               radius=round(2 * unit), outline=color, width=stroke)
        line([(7.5, 6.5), (11.3, 9), (7.5, 11.5), (7.5, 6.5)])
    elif name == 'downloads':
        line([(9, 2.5), (9, 10.5)])
        line([(5.7, 7.5), (9, 10.8), (12.3, 7.5)])
        line([(3, 11), (3, 15), (15, 15), (15, 11)])
    elif name == 'history':
        ellipse((2.5, 2.5, 15.5, 15.5))
        line([(9, 5.2), (9, 9), (12, 10.5)])
    elif name == 'logs':
        line([(10.5, 2.5), (4, 2.5), (4, 15.5), (14, 15.5), (14, 6),
              (10.5, 2.5), (10.5, 6), (14, 6)])
        line([(6.5, 9), (11.5, 9)])
        line([(6.5, 12), (11.5, 12)])
    elif name == 'data':
        ellipse((3, 2.5, 15, 7.5))
        for x in (3, 15):
            line([(x, 5), (x, 13)])
        for y in (9, 13):
            draw.arc(tuple(round(v * unit) for v in (3, y - 2.5, 15, y + 2.5)),
                     0, 180, fill=color, width=stroke)
    elif name == 'settings':
        for y, knob in ((4.5, 7), (9, 11), (13.5, 6)):
            line([(2.5, y), (knob - 1.6, y)])
            line([(knob + 1.6, y), (15.5, y)])
            ellipse((knob - 1.6, y - 1.6, knob + 1.6, y + 1.6))
    elif name == 'appearance':
        draw.rounded_rectangle(tuple(round(value * unit) for value in (2.5, 3.5, 15.5, 14.5)),
                               radius=round(1.7 * unit), outline=color, width=stroke)
        line([(3, 7), (15, 7)])
        line([(7.5, 10.5), (11.5, 10.5)])
    elif name == 'updates':
        line([(3, 5), (9, 2.5), (15, 5), (15, 9)])
        line([(3, 5), (9, 7.5), (15, 5)])
        line([(3, 5), (3, 13), (8, 15.2)])
        line([(9, 7.5), (9, 11.2)])
        line([(12.7, 15.5), (12.7, 10)])
        line([(10.3, 12.3), (12.7, 10), (15.2, 12.3)])
    elif name == 'about':
        ellipse((2.5, 2.5, 15.5, 15.5))
        ellipse((8.45, 5.1, 9.55, 6.2), fill=color)
        line([(9, 8.4), (9, 12.8)])
    elif name == 'theme':
        bounds = tuple(round(value * unit) for value in (2.5, 2.5, 15.5, 15.5))
        draw.pieslice(bounds, 90, 270, fill=color)
        ellipse((2.5, 2.5, 15.5, 15.5))
    elif name == 'play':
        line([(6, 3), (14.5, 9), (6, 15)], closed=True)
    elif name == 'external':
        line([(7.1, 3.6), (3, 3.6), (3, 15), (14.4, 15), (14.4, 10.9)])
        line([(8.5, 9.5), (15.2, 2.8)])
        line([(10.6, 2.8), (15.2, 2.8), (15.2, 7.4)])
    elif name == 'folder':
        line([(2.3, 14.6), (2.3, 4.4), (6.8, 4.4), (8.6, 6.2),
              (15.7, 6.2), (15.7, 14.6)], closed=True)
    elif name == 'check_updates':
        bounds = tuple(round(value * unit) for value in (3.2, 3.2, 14.8, 14.8))
        draw.arc(bounds, 35, 320, fill=color, width=stroke)
        line([(11, 5.7), (14.1, 5.7), (14.1, 2.6)])
    elif name in ('sidebar_expand', 'sidebar_collapse'):
        draw.rounded_rectangle(tuple(round(value * unit) for value in (2.3, 3.5, 15.7, 14.5)),
                               radius=round(1.5 * unit), outline=color, width=stroke)
        line([(6.6, 4), (6.6, 14)])
        base, tip = (9, 12) if name == 'sidebar_expand' else (12, 9)
        line([(base, 6.7), (tip, 9), (base, 11.3)])
    else:
        raise ValueError(f'Unknown navigation icon: {name}')
    return result.resize((size, size), Image.Resampling.LANCZOS)
