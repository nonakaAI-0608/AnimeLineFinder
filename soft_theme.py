"""暖色の落ち着いた ttk テーマ。標準ライブラリだけで動く（角丸は起動時に画像を生成）。"""
import base64
import math
import struct
import tkinter as tk
import zlib
from tkinter import font as tkfont, ttk

BG, SURFACE, SUBTLE = '#FAF9F5', '#FFFFFF', '#F0EEE6'
BORDER, BORDER_STRONG = '#DEDBD0', '#C9C5B8'
INK, MUTED, DISABLED = '#2B2A27', '#6B6963', '#A9A69C'
ACCENT, ACCENT_HOVER, ACCENT_DOWN, ACCENT_SOFT = '#C15F3C', '#AE5434', '#97472B', '#F5E1D8'
ON_ACCENT = '#FFFFFF'   # 強調色の上に置く文字・チェックの色
ROUND = 1.0             # 角の丸みの倍率
SERIF_TITLE = True

# 音声ソフト風の暗い配色（濃紺の作業領域＋グレーの操作部＋サーモンピンク）
STUDIO = dict(BG='#21202E', SURFACE='#0C0C20', SUBTLE='#34334A', BORDER='#45445A', BORDER_STRONG='#5F5E76',
              INK='#E4E4EC', MUTED='#A9A9BA', DISABLED='#6C6B80', ACCENT='#FF8080', ACCENT_HOVER='#FF9999',
              ACCENT_DOWN='#E56A6A', ACCENT_SOFT='#573544', ON_ACCENT='#21131A', ROUND=.45, SERIF_TITLE=False)


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def png(w, h, rows):
    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b''.join(b'\0' + bytes(r) for r in rows))) + chunk(b'IEND', b''))


def _box(x, y, x0, y0, x1, y1, r):
    """角丸四角形の輪郭までの距離（内側が負）。"""
    dx = abs(x - (x0 + x1) / 2) - ((x1 - x0) / 2 - r)
    dy = abs(y - (y0 + y1) / 2) - ((y1 - y0) / 2 - r)
    return math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - r


def _seg(x, y, a, b):
    vx, vy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((x - a[0]) * vx + (y - a[1]) * vy) / (vx * vx + vy * vy)))
    return math.hypot(x - a[0] - t * vx, y - a[1] - t * vy)


# DAW 風の配色（中間の灰色＋青緑の強調色）
DAW = dict(BG='#333333', SURFACE='#262626', SUBTLE='#474747', BORDER='#4C4C4C', BORDER_STRONG='#707070',
           INK='#E6E6E6', MUTED='#B8B8B8', DISABLED='#7C7C7C', ACCENT='#22C79C', ACCENT_HOVER='#45D6B0',
           ACCENT_DOWN='#1AA37F', ACCENT_SOFT='#2B5A4E', ON_ACCENT='#0E211B', ROUND=.45, SERIF_TITLE=False)


class Theme:
    def __init__(self, root):
        self.root = root
        self.s = max(1.0, root.winfo_fpixels('1i') / 96)
        self.images = []
        self.fonts()
        self.style = ttk.Style(root)
        self.style.theme_create('soft', parent='clam')
        self.style.theme_use('soft')
        self.build()

    def px(self, n):
        return max(1, round(n * self.s))

    def fonts(self):
        have = set(tkfont.families(self.root))
        def pick(*names):
            return next((n for n in names if n in have), 'TkDefaultFont')
        body = pick('Yu Gothic UI', 'Meiryo UI', 'Segoe UI')
        title = pick('BIZ UDP明朝 Medium', 'BIZ UDPMincho Medium', '游明朝', 'Yu Mincho', body)
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkCaptionFont', 'TkTooltipFont'):
            tkfont.nametofont(name, root=self.root).configure(family=body, size=10, weight='normal')
        self.bold, self.title, self.small = (body, 10, 'bold'), (title, 18) if SERIF_TITLE else (body, 16, 'bold'), (body, 9)

    def image(self, w, h, shade, stretch=0):
        """stretch: 中央の1画素を引き伸ばす量。小さいまま敷き詰めると大きな面の描画が極端に遅くなる。"""
        rows = []
        for y in range(h):
            row = []
            for x in range(w):
                row += shade(x + .5, y + .5)
            rows.append(row)
        if stretch:
            # 横と縦を別々に引き伸ばせるようにした（(横, 縦) の組でも指定可）。
            # 横に長い入力欄などは横だけ大きくして、敷き詰めの回数を減らす。
            sx, sy = stretch if isinstance(stretch, tuple) else (stretch, stretch)
            mx, my = w // 2 * 4, h // 2
            rows = [row[:mx] + row[mx:mx + 4] * sx + row[mx:] for row in rows]
            rows = rows[:my] + [rows[my]] * sy + rows[my:]
            w, h = w + sx, h + sy
        img = tk.PhotoImage(master=self.root, data=base64.b64encode(png(w, h, rows)))
        self.images.append(img)
        return img

    @staticmethod
    def layers(items):
        """[(距離, 色), ...] を下から重ね、RGBA を返す。"""
        r = g = b = a = 0.0
        for dist, color in items:
            c = max(0.0, min(1.0, .5 - dist))
            if not c:
                continue
            sr, sg, sb = _rgb(color)
            out = c + a * (1 - c)
            r, g, b = ((s * c + d * a * (1 - c)) / out for s, d in ((sr, r), (sg, g), (sb, b)))
            a = out
        return [round(r), round(g), round(b), round(a * 255)]

    def box(self, fill, border, radius=7, line=1, stretch=(1200, 24)):
        r, bw = radius * ROUND * self.s, line * self.s
        n = 2 * math.ceil(r) + 5
        # 角の外側も背景色で塗る。半透明の画像は、大きな面に敷き詰めると描画が遅い。
        return self.image(n, n, lambda x, y: self.layers(
            [(-9, BG), (_box(x, y, 0, 0, n, n, r), border), (_box(x, y, 0, 0, n, n, r) + bw, fill)]), stretch)

    def mark(self, kind, on, fill, border, tick=None):
        tick = tick or ON_ACCENT
        n, gap = self.px(16), self.px(7)
        r = n / 2 if kind == 'radio' else 4 * ROUND * self.s
        def shade(x, y):
            d = _box(x, y, 0, 0, n, n, r)
            items = [(d, border), (d + 1.2 * self.s, fill)]
            if on and kind == 'radio':
                items.append((math.hypot(x - n / 2, y - n / 2) - n * .19, tick))
            elif on:
                p = [(n * .25, n * .52), (n * .43, n * .70), (n * .76, n * .32)]
                items.append((min(_seg(x, y, p[0], p[1]), _seg(x, y, p[1], p[2])) - .95 * self.s, tick))
            return self.layers(items)
        return self.image(n + gap, n, shade)

    def arrow(self, color, up=False):
        w, h = self.px(12), self.px(8)
        ys = (.72, .28) if up else (.28, .72)
        p = [(w * .2, h * ys[0]), (w * .5, h * ys[1]), (w * .8, h * ys[0])]
        return self.image(w, h, lambda x, y: self.layers(
            [(min(_seg(x, y, p[0], p[1]), _seg(x, y, p[1], p[2])) - .7 * self.s, color)]))

    def element(self, name, default, *states, radius=7, **kw):
        kw.setdefault('border', math.ceil(radius * ROUND * self.s) + 1)
        if kw['border'] and 'width' not in kw:   # 画像の大きさが部品の最小サイズにならないようにする
            kw['width'] = kw['height'] = 2 * kw['border']
        self.style.element_create(name, 'image', default, *states, sticky=kw.pop('sticky', 'nswe'), **kw)

    def button(self, style, normal, hover, down, off, fg, fg_off, bold=False):
        e = style + '.face'
        self.element(e, self.box(*normal), ('disabled', self.box(*off)), ('pressed', self.box(*down)),
                     ('active', self.box(*hover)), ('focus', self.box(normal[0], ACCENT_DOWN)), padding=0)
        self.style.layout(style, [(e, {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
        self.style.configure(style, padding=(self.px(14), self.px(5)), anchor='center', foreground=fg,
                             background=BG, font=self.bold if bold else 'TkDefaultFont')
        self.style.map(style, foreground=[('disabled', fg_off)], background=[])

    def build(self):
        st, px, root = self.style, self.px, self.root
        root.configure(background=BG)
        st.configure('.', background=BG, foreground=INK, font='TkDefaultFont', bordercolor=BORDER,
                     troughcolor=BG, focuscolor=ACCENT, selectbackground=ACCENT_SOFT, selectforeground=INK,
                     insertcolor=INK, lightcolor=BG, darkcolor=BG)
        st.map('.', foreground=[('disabled', DISABLED)])
        self.button('TButton', (SURFACE, BORDER_STRONG), (SUBTLE, BORDER_STRONG), (BORDER, BORDER_STRONG),
                    (BG, BORDER), INK, DISABLED)
        self.button('Accent.TButton', (ACCENT, ACCENT), (ACCENT_HOVER, ACCENT_HOVER), (ACCENT_DOWN, ACCENT_DOWN),
                    (SUBTLE, SUBTLE), ON_ACCENT, DISABLED, bold=True)
        self.button('Quiet.TButton', (BG, BG), (SUBTLE, SUBTLE), (BORDER, BORDER), (BG, BG), MUTED, DISABLED)
        st.layout('TMenubutton', [('TButton.face', {'sticky': 'nswe', 'children': [('Menubutton.padding', {
            'sticky': 'nswe', 'children': [('Soft.down', {'side': 'right', 'sticky': ''}),
                                           ('Menubutton.label', {'side': 'left', 'sticky': 'nswe'})]})]})])
        st.configure('TMenubutton', padding=(self.px(14), self.px(5), self.px(10), self.px(5)), background=BG, foreground=INK)
        st.map('TMenubutton', foreground=[('disabled', DISABLED)], background=[])
        st.configure('Title.TLabel', font=self.title)
        st.configure('Muted.TLabel', foreground=MUTED)
        st.configure('Status.TLabel', foreground=MUTED, font=self.small)

        field = dict(default=self.box(SURFACE, BORDER_STRONG))
        states = [('disabled', self.box(SUBTLE, BORDER)), ('focus', self.box(SURFACE, ACCENT, line=1.6))]
        for kind in ('Entry', 'Combobox', 'Spinbox'):
            self.element(kind + '.box', field['default'], *states, padding=0)
        st.layout('TEntry', [('Entry.box', {'sticky': 'nswe', 'children': [('Entry.padding', {
            'sticky': 'nswe', 'children': [('Entry.textarea', {'sticky': 'nswe'})]})]})])
        down, dim = self.arrow(MUTED), self.arrow(DISABLED)
        self.element('Soft.down', down, ('disabled', dim), border=0, sticky='e', width=px(20))
        self.element('Soft.up', self.arrow(MUTED, True), ('disabled', self.arrow(DISABLED, True)), border=0, sticky='')
        st.element_create('Combobox.downarrow', 'image', down, ('disabled', dim), border=0, sticky='',
                          width=px(26))
        st.layout('TCombobox', [('Combobox.box', {'sticky': 'nswe', 'children': [
            ('Combobox.downarrow', {'side': 'right', 'sticky': 'ns'}),
            ('Combobox.padding', {'sticky': 'nswe', 'children': [('Combobox.textarea', {'sticky': 'nswe'})]})]})])
        st.element_create('Spinbox.uparrow', 'image', self.images[-2], border=0, sticky='', width=px(20), height=px(11))
        st.element_create('Spinbox.downarrow', 'image', down, border=0, sticky='', width=px(20), height=px(11))
        st.layout('TSpinbox', [('Spinbox.box', {'sticky': 'nswe', 'children': [
            ('null', {'side': 'right', 'sticky': '', 'children': [
                ('Spinbox.uparrow', {'side': 'top'}), ('Spinbox.downarrow', {'side': 'bottom'})]}),
            ('Spinbox.padding', {'sticky': 'nswe', 'children': [('Spinbox.textarea', {'sticky': 'nswe'})]})]})])
        for s in ('TEntry', 'TCombobox', 'TSpinbox'):
            st.configure(s, padding=(px(9), px(6)), foreground=INK, fieldbackground=SURFACE)
            st.map(s, foreground=[('disabled', DISABLED)], fieldbackground=[], selectbackground=[],
                   selectforeground=[], background=[])

        for kind, widget in (('check', 'Checkbutton'), ('radio', 'Radiobutton')):
            off, on = self.mark(kind, False, SURFACE, BORDER_STRONG), self.mark(kind, True, ACCENT, ACCENT)
            self.element(widget + '.mark', off,
                         ('disabled', 'selected', self.mark(kind, True, DISABLED, DISABLED)),
                         ('disabled', self.mark(kind, False, SUBTLE, BORDER)), ('selected', on),
                         ('active', self.mark(kind, False, SUBTLE, ACCENT)), border=0, sticky='')
            st.layout('T' + widget, [(widget + '.padding', {'sticky': 'nswe', 'children': [
                (widget + '.mark', {'side': 'left', 'sticky': ''}),
                (widget + '.focus', {'side': 'left', 'sticky': 'w', 'children': [
                    (widget + '.label', {'sticky': 'nswe'})]})]})])
            st.configure('T' + widget, padding=(0, px(4)), focuscolor=BG)
            st.map('T' + widget, background=[], focuscolor=[('focus', ACCENT)])

        self.element('Card.border', self.box(BG, BORDER, radius=10, stretch=900), radius=10, padding=0)
        st.layout('TLabelframe', [('Card.border', {'sticky': 'nswe'})])
        st.configure('TLabelframe', padding=px(6), labeloutside=True, labelmargins=(px(2), 0, 0, px(5)))
        st.configure('TLabelframe.Label', font=self.bold, foreground=INK, background=BG)

        self.element('Tree.field', self.box(SURFACE, BORDER, radius=8, stretch=900), radius=8, padding=px(5))
        st.layout('Treeview', [('Tree.field', {'sticky': 'nswe', 'children': [
            ('Treeview.padding', {'sticky': 'nswe', 'children': [('Treeview.treearea', {'sticky': 'nswe'})]})]})])
        st.configure('Treeview', background=SURFACE, fieldbackground=SURFACE, foreground=INK, rowheight=px(30), padding=0)
        st.map('Treeview', background=[('selected', ACCENT_SOFT)], foreground=[('selected', INK)])
        st.layout('Treeview.Heading', [('Treeheading.cell', {'sticky': 'nswe'}), ('Treeheading.padding', {
            'sticky': 'nswe', 'children': [('Treeheading.image', {'side': 'right', 'sticky': ''}),
                                           ('Treeheading.text', {'sticky': 'we'})]})])
        st.configure('Treeview.Heading', background=SURFACE, foreground=MUTED, font=self.small,
                     relief='flat', borderwidth=0, padding=(px(6), px(6)))
        st.map('Treeview.Heading', background=[('active', SUBTLE)])

        for way in ('Vertical', 'Horizontal'):
            e = way + '.Soft.thumb'
            v = way == 'Vertical'
            img = (lambda c, v=v: self.thumb(c, (40, 1200) if v else (1200, 40)))
            self.element(e, img(BORDER_STRONG), ('disabled', img(BG)), ('active', img(MUTED)), border=px(5), width=px(12), height=px(12), sticky='nswe')
            st.layout(way + '.TScrollbar', [(way + '.Scrollbar.trough', {'sticky': 'ns' if v else 'we', 'children': [
                (e, {'expand': '1', 'sticky': 'nswe'})]})])
            st.configure(way + '.TScrollbar', troughcolor=BG, borderwidth=0, relief='flat', troughrelief='flat')
        self.element('Horizontal.Progressbar.trough', self.box(SUBTLE, BORDER, radius=4, stretch=(1200, 12)), radius=4, padding=0)
        self.element('Horizontal.Progressbar.pbar', self.box(ACCENT, ACCENT, radius=4, stretch=(1200, 12)), radius=4, padding=0)
        st.layout('Horizontal.TProgressbar', [('Horizontal.Progressbar.trough', {'sticky': 'we', 'children': [
            ('Horizontal.Progressbar.pbar', {'side': 'left', 'sticky': 'ns'})]})])
        for way in ('Horizontal', 'Vertical'):
            st.configure(way + '.TProgressbar', background=ACCENT, troughcolor=BORDER, borderwidth=0, bordercolor=BORDER,
                         lightcolor=ACCENT, darkcolor=ACCENT, thickness=px(6))
        st.configure('TNotebook', background=BG, borderwidth=0, tabmargins=(0, 0, 0, px(8)))
        st.configure('TNotebook.Tab', background=BG, foreground=MUTED, padding=(px(16), px(7)), borderwidth=0)
        st.map('TNotebook.Tab', background=[('selected', SUBTLE)], foreground=[('selected', INK)],
               padding=[], lightcolor=[], expand=[])
        st.configure('TSeparator', background=BORDER)

        for key, value in {
                'Toplevel.background': BG, 'Text.background': SURFACE, 'Text.foreground': INK,
                'Text.relief': 'flat', 'Text.highlightThickness': 1, 'Text.highlightBackground': BORDER,
                'Text.highlightColor': ACCENT, 'Text.padX': px(10), 'Text.padY': px(8), 'Text.font': 'TkDefaultFont',
                'Text.selectBackground': ACCENT_SOFT, 'Text.selectForeground': INK, 'Text.insertBackground': INK,
                'Listbox.background': SURFACE, 'Listbox.foreground': INK, 'Listbox.relief': 'flat',
                'Listbox.borderWidth': 0, 'Listbox.highlightThickness': 1, 'Listbox.highlightBackground': BORDER,
                'Listbox.highlightColor': BORDER, 'Listbox.selectBackground': ACCENT_SOFT, 'Listbox.selectForeground': INK,
                'Listbox.selectBorderWidth': 0, 'Listbox.activeStyle': 'none', 'Listbox.font': 'TkDefaultFont',
                'Menu.background': SURFACE, 'Menu.foreground': INK, 'Menu.activeBackground': ACCENT_SOFT,
                'Menu.activeForeground': INK, 'Menu.relief': 'flat'}.items():
            root.option_add('*' + key, value)

    def thumb(self, color, stretch=40):
        n, pad = self.px(12), 3 * self.s
        # 溝と同じ色で下地を塗る。半透明のまま長い棒に敷き詰めると描画が遅い。
        return self.image(n, n, lambda x, y: self.layers(
            [(-9, BG), (_box(x, y, pad, pad, n - pad, n - pad, (n - 2 * pad) / 2), color)]), stretch)


def keep_on_screen(root):
    """開いた窓の下や右が画面（タスクバーを除く）からはみ出していたら、中へ動かす。起動時に1回だけ。"""
    try:
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0):
            return
        if root.state() != 'normal':
            return
        x, y = root.winfo_x(), root.winfo_y()
        if not (area.left <= x < area.right and area.top <= y < area.bottom):
            return      # 別の画面に開いたときは触らない
        edge = root.winfo_rootx() - x
        width = root.winfo_width() + edge * 2
        height = root.winfo_rooty() - y + root.winfo_height() + edge
        nx = max(area.left, min(x, area.right - width))
        ny = max(area.top, min(y, area.bottom - height))
        if (nx, ny) != (x, y):
            root.geometry(f'+{nx}+{ny}')
    except (AttributeError, OSError, tk.TclError):
        pass


def apply(root, palette=None):
    globals().update(palette or {})
    first = []

    def shown(event):
        if event.widget is root and not first:
            first.append(root.after_idle(keep_on_screen, root))
    root.bind('<Map>', shown, add='+')
    root._soft_theme = Theme(root)
    return root._soft_theme


def header(parent, title, note):
    frame = ttk.Frame(parent)
    ttk.Label(frame, text=title, style='Title.TLabel').pack(anchor='w')
    ttk.Label(frame, text=note, style='Muted.TLabel').pack(anchor='w', pady=(2, 0))
    return frame


class Fold(ttk.Frame):
    """見出しを押すと開閉する枠。中身は .body に置く。"""

    def __init__(self, parent, title, opened=False, summary=None):
        super().__init__(parent)
        self.title, self.opened = title, opened
        top = ttk.Frame(self)
        top.pack(fill='x')
        self.toggle = ttk.Button(top, style='Quiet.TButton', command=self.flip)
        self.toggle.pack(side='left')
        if summary is not None:
            ttk.Label(top, textvariable=summary, style='Muted.TLabel').pack(side='left', padx=8)
        self.body = ttk.Frame(self, padding=(14, 2, 0, 6))
        self.show()

    def flip(self):
        self.opened = not self.opened
        self.show()

    def show(self):
        self.toggle.configure(text=('▼  ' if self.opened else '▶  ') + self.title)
        if self.opened:
            self.body.pack(fill='x')
        else:
            self.body.pack_forget()


def menu(parent, text, items):
    """[(文言, 処理), None(区切り線), ...] のメニュー付きボタン。"""
    button = ttk.Menubutton(parent, text=text)
    m = tk.Menu(button, tearoff=False)
    for item in items:
        m.add_separator() if item is None else m.add_command(label=item[0], command=item[1])
    button['menu'] = m
    return button
