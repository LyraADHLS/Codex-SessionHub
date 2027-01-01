"""Double-buffered Win32 painting for the Codex SessionHub conversation switcher."""
import ctypes as C
import time
from ctypes import wintypes as W
from functools import lru_cache

import activity
import notices
import quota
from switcher import (OPTIONS, OPTIONS_TOP, OPTION_HEIGHT, OPTIONS_END, QUIET_LABELS, EXTRAS_TOP, EXTRAS_GAP,
                      LANGUAGE_TOP, LANGUAGE_BUTTONS, HEADER, ROW, FOOTER, TYPE_TOP, FACES, MIN_FONT, MAX_FONT)
from winpaint import Artwork, bind

INK, MUTED, VIOLET = 0x1A2540, 0x64728A, 0x5444D6
WASH, DIVIDER = 0xF3F2FF, 0xE9ECF4
NIGHT, EDGE, ICE, FAINT = 0x181B22, 0x2D323D, 0xEEF0F5, 0x9DA8BD
AQUA, LILAC, MINT = 0x90BEFF, 0xC1ADFF, 0x75D8B4
AMBER, ROSE = 0xF4BD76, 0xFFA4AD
GLYPHS = {"back": "\ue76b", "next": "\ue76c", "collapse": "\ue711", "settings": "\ue713",
          "down": "\ue70d", "up": "\ue70e", "history": "\ue81c", "image": "\ue723",
          "expand": "\ue740", "restore": "\ue73f", "send": "\ue74a", "done": "\ue930",
          "refresh": "\ue72c", "board": "\ue80a", "plus": "\ue710", "minus": "\ue738"}
COLORS = {
    "running": ("执行中", 0x12302F, MINT),
    "completed": ("任务完成", 0x1C2538, 0xBACAE6),
    "attention": ("有更新", 0x36291F, 0xFFD092),
    "aborted": ("已中断", 0x3A2330, 0xFFA4AD),
    "error": ("有错误", 0x3A2330, 0xFFA4AD),
    "stale": ("久未更新", 0x36291F, 0xFFD092),
    "untracked": ("原会话 ↗", 0x181F2F, 0x9DABC6),
    "unknown": ("状态未知", 0x1F243A, LILAC),
}


def color(rgb):
    return ((rgb & 255) << 16) | (rgb & 0xFF00) | (rgb >> 16)


def _fit_preview(text, fits):
    """Trim only when the actual font overflows the space for the question."""
    if fits(text):
        return text
    lo, hi = 0, len(text)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(text[:mid].rstrip() + "…"):
            lo = mid
        else:
            hi = mid
    prefix = text[:lo].rstrip()
    if lo and text[lo - 1:lo + 1].isascii() and text[lo - 1:lo + 1].isalpha():
        space = prefix.rfind(" ")
        if space >= max(1, lo - 12):
            prefix = prefix[:space]
    return prefix + "…"


@lru_cache(maxsize=1)
def graphics():
    g, u = C.WinDLL("gdi32"), C.WinDLL("user32")
    handle, n, dc = W.HANDLE, C.c_int, W.HDC
    bind(g.CreateCompatibleDC, dc, dc)
    bind(g.CreateCompatibleBitmap, W.HBITMAP, dc, n, n)
    bind(g.SelectObject, handle, dc, handle)
    bind(g.DeleteDC, W.BOOL, dc)
    bind(g.DeleteObject, W.BOOL, handle)
    bind(g.GetStockObject, handle, n)
    bind(g.SetDCBrushColor, W.COLORREF, dc, W.COLORREF)
    bind(g.SetTextColor, W.COLORREF, dc, W.COLORREF)
    bind(g.SetBkMode, n, dc, n)
    bind(g.RoundRect, W.BOOL, dc, n, n, n, n, n, n)
    bind(g.CreateFontW, W.HFONT, *([n] * 5 + [W.DWORD] * 8 + [W.LPCWSTR]))
    bind(g.GetTextFaceW, n, dc, n, W.LPWSTR)
    bind(g.GetTextExtentPoint32W, W.BOOL, dc, W.LPCWSTR, n, C.POINTER(W.SIZE))
    bind(g.BitBlt, W.BOOL, dc, n, n, n, n, dc, n, n, W.DWORD)
    bind(u.DrawTextW, n, dc, W.LPCWSTR, n, C.POINTER(W.RECT), W.UINT)
    bind(u.DrawIconEx, W.BOOL, dc, n, n, W.HICON, n, n, W.UINT, W.HBRUSH, W.UINT)
    return g, u


@lru_cache(maxsize=1)
def installed_faces():
    """GDI silently substitutes an unrelated font if the family isn't installed."""
    g, _ = graphics()
    dc = g.CreateCompatibleDC(None)
    found = []
    try:
        for family in FACES[:-1]:
            font = g.CreateFontW(-24, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, family)
            if not font:
                continue
            old = g.SelectObject(dc, font)
            try:
                name = C.create_unicode_buffer(64)
                if g.GetTextFaceW(dc, len(name), name) and name.value.casefold() == family.casefold():
                    found.append(family)
            finally:
                g.SelectObject(dc, old)
                g.DeleteObject(font)
    finally:
        g.DeleteDC(dc)
    return (*found, FACES[-1])


def reading_face(family):
    faces = installed_faces()
    return family if family in faces else faces[0]


class Canvas:
    def __init__(self, target, width, height, scale, icon):
        self.g, self.u = graphics()
        g = self.g
        self.target, self.scale, self.icon = target, scale, icon
        self.width, self.height = width, height
        self.dc = g.CreateCompatibleDC(target)
        self.bitmap = g.CreateCompatibleBitmap(target, width, height)
        if not self.dc or not self.bitmap:
            if self.dc:
                g.DeleteDC(self.dc)
            if self.bitmap:
                g.DeleteObject(self.bitmap)
            raise OSError("悬浮窗绘制资源暂不可用")
        self.previous = g.SelectObject(self.dc, self.bitmap)
        g.SelectObject(self.dc, g.GetStockObject(18))  # DC_BRUSH
        g.SelectObject(self.dc, g.GetStockObject(8))   # NULL_PEN
        g.SetBkMode(self.dc, 1)
        self.fonts = {}

    def px(self, logical):
        return round(logical * self.scale)

    def box(self, x, y, w, h, rgb, radius=0):
        p, g = self.px, self.g
        g.SetDCBrushColor(self.dc, color(rgb))
        d = p(radius * 2)
        g.RoundRect(self.dc, p(x), p(y), p(x + w), p(y + h), d, d)

    def dot(self, x, y, w, h, rgb):
        s = self.scale
        if not Artwork.ellipse(self.dc, x * s, y * s, w * s, h * s, rgb):
            self.box(x, y, w, h, rgb, min(w, h) / 2)

    def _font(self, value, size, bold, face=None):
        p, g = self.px, self.g
        face = face or ("Segoe UI" if value.isascii() else installed_faces()[0])
        key = (size, bold, face)
        if key not in self.fonts:
            self.fonts[key] = g.CreateFontW(-p(size), 0, 0, 0, 600 if bold else 400,
                                            0, 0, 0, 1, 0, 0, 4, 0, face)
        g.SelectObject(self.dc, self.fonts[key])

    def measure(self, value, size, bold=False, face=None):
        self._font(value, size, bold, face)
        extent = W.SIZE()
        length = len(value.encode("utf-16-le", "surrogatepass")) // 2
        self.g.GetTextExtentPoint32W(self.dc, value, length, C.byref(extent))
        return extent.cx / self.scale

    def glyph(self, key, x, y, w, h, size, rgb):
        self.text(GLYPHS[key], x, y, w, h, size, rgb, align=1, face="Segoe MDL2 Assets")

    def text(self, value, x, y, w, h, size, rgb, bold=False, align=0, wrap=False, face=None,
             preview=False):
        if not value or w <= 0 or h <= 0:
            return
        p, g = self.px, self.g
        self._font(value, size, bold, face)
        g.SetTextColor(self.dc, color(rgb))
        rect = W.RECT(p(x), p(y), p(x + w), p(y + h))
        if preview:
            # DT_END_ELLIPSIS alone can draw the top edge of a third line at fractional DPI.
            def fits(text):
                bounds = W.RECT(rect.left, rect.top, rect.right, rect.bottom)
                self.u.DrawTextW(self.dc, text, -1, C.byref(bounds), 0x0C10)  # CALCRECT, NOPREFIX, WORDBREAK
                return bounds.bottom <= rect.bottom and bounds.right <= rect.right
            value = _fit_preview(value, fits)
        # Vertical centering, single line, keep literal ampersands and ellipsize.
        flags = 0x8810 if wrap else 0x8824
        self.u.DrawTextW(self.dc, value, -1, C.byref(rect), flags | align)

    def logo(self, x, y, size):
        p = self.px
        self.u.DrawIconEx(self.dc, p(x), p(y), self.icon, p(size), p(size), 0, None, 3)

    def blit(self, target):
        self.g.BitBlt(target, 0, 0, self.width, self.height, self.dc, 0, 0, 0xCC0020)

    def finish(self):
        self.blit(self.target)
        self.close()

    def close(self):
        g = self.g
        g.SelectObject(self.dc, self.previous)
        g.DeleteDC(self.dc)
        g.DeleteObject(self.bitmap)
        for font in self.fonts.values():
            g.DeleteObject(font)


def badge(view, notice=""):
    if view.problem or notice:
        return "!"
    if not view.owner:
        return "…"
    return count_label(view.completed)


def count_label(n):
    return "99+" if n > 99 else str(int(n)) if n else ""


def badge_width(label):
    return 25 if len(label) > 2 else 18 if label else 0


def accent(kind):
    if kind in activity.REQUESTS:
        return AMBER
    if kind in activity.UPDATES:
        return ROSE
    return AQUA if kind in (*notices.COMPLETIONS, notices.LINK) else LILAC


def _orb(c, art, view, notice, glow=""):
    c.box(0, 0, 44, 44, 0x040611)
    inset = c.px(2) if glow else 0
    if glow:
        c.dot(0, 0, 44, 44, accent(glow))
        c.dot(1.5, 1.5, 41, 41, 0x040611)
    if not art.paint(c.dc, "mark", inset, inset, c.width - inset*2, c.height - inset*2):
        c.logo(9, 9, 26)
    label = badge(view, notice)
    if label:
        fill = 0xFFB28D if label == "!" else AQUA
        width = badge_width(label)
        x = 44 - width
        if width == 18:
            c.dot(x, 0, width, 17, 0x040611)
            c.dot(x + 1.5, 1.5, width - 3, 14, fill)
        else:
            c.box(x, 0, width, 17, 0x040611, 8)
            c.box(x + 1.5, 1.5, width - 3, 14, fill, 7)
        c.text(label, x + 1, 0, width - 2, 16.5, 10 if len(label) > 1 else 11, NIGHT, True, 1)
    if view.waiting:
        # Separate from the blue completion badge and the green running dot.
        c.dot(6, 30, 11, 11, 0x091221)
        c.dot(7.5, 31.5, 8, 8, AMBER)
    if view.running and not view.problem:
        c.dot(27.5, 31.5, 9, 9, 0x091221)
        c.dot(29, 33, 6, 6, MINT)


def _icon(c, key, x, hover):
    if hover == key:
        c.box(x, 10, 28, 28, 0x502636 if key == "collapse" else 0x293657, 8)
    c.glyph(key, x, 10, 28, 29, 14 if key == "settings" else 12, ICE if hover == key else FAINT)


def _settings(c, layout, hover, notice, saving):
    v, w = layout.view, layout.width
    tr = v.language
    exiting = layout.mode == "exit"
    _icon(c, "back", 8, hover)
    _icon(c, "collapse", w - 34, hover)
    c.text(tr("确认退出？") if exiting else tr("悬浮球设置"), 43, 0, w - 86, HEADER, 15, ICE, True)
    if exiting:
        c.text(tr("退出后将停止接收提醒，"), 17, 56, w - 34, 23, 13, FAINT)
        c.text(tr(notice) or tr("未发送的草稿将清空。"), 17, 80, w - 34, 23, 13, 0xFFB28D)
        c.box(14, 122, 100, 36, 0x283B59 if hover == "back" else 0x19253C, 8)
        c.text(tr("取消"), 14, 122, 100, 36, 13, ICE, False, 1)
        c.box(126, 122, 108, 36, 0xCC476C if hover == "quit" else 0x9A3457, 8)
        c.text(tr("确认退出"), 126, 122, 108, 36, 13, ICE, True, 1)
        return
    opts = v.options or (False,) * len(OPTIONS)
    c.box(14, EXTRAS_TOP, w - 28, 1, EDGE)
    heading = tr("始终只亮灯，以下也不弹窗") if "always" in opts else tr("全屏时也弹窗")
    c.text(heading, 19, EXTRAS_TOP + 3, w - 38, EXTRAS_GAP - 2, 11, LILAC)
    for i, (key, label) in enumerate(OPTIONS):
        y = OPTIONS_TOP + i * OPTION_HEIGHT
        if y >= EXTRAS_TOP:
            y += EXTRAS_GAP
        active = v.owner and (not i or opts[0])
        if hover == key and active:
            c.box(10, y + 1, w - 20, OPTION_HEIGHT - 2, 0x1A263D, 8)
        c.text(tr(label), 19, y, 104 if key == "quiet" else w - 83, OPTION_HEIGHT, 13, ICE if active else FAINT)
        if key == "quiet":
            choice = QUIET_LABELS.get(opts[i], "全屏时") if i < len(opts) else "全屏时"
            c.text(tr(choice) + "  ›", 122, y, w - 142, OPTION_HEIGHT, 13,
                   AQUA if active and key not in saving else FAINT, True, 2)
            continue
        if i == 0 and v.owner:
            detail = ("含进度" if opts[1] else "已开启") if opts[0] else "已关闭"
            c.text(tr(detail), 123, y, 56, OPTION_HEIGHT, 11, LILAC, False, 2)
        on = active and i < len(opts) and opts[i]
        c.box(w - 54, y + 9, 35, 19, 0x455278 if key in saving else AQUA if on else 0x35415C, 9.5)
        c.dot(w - 35 if on else w - 51, y + 12, 13, 13, NIGHT if on else ICE)
    c.box(14, LANGUAGE_TOP, w - 28, 1, EDGE)
    # Always show both language names in their own scripts, even while signed out.
    labels = {"auto": tr("跟随系统"), "zh-CN": "简体中文", "en": "English"}
    for mode, left, width in LANGUAGE_BUTTONS:
        chosen = tr.mode == mode
        hot = hover == "language:" + mode
        c.box(left, LANGUAGE_TOP + 7, width, 32,
              0x234760 if chosen else 0x293657 if hot else 0x161F31, 7)
        c.text(labels[mode], left, LANGUAGE_TOP + 7, width, 32, 12,
               AQUA if chosen else ICE if hot else FAINT, chosen, 1)
    face = reading_face(v.font)
    can_switch = v.owner and len(installed_faces()) > 1
    if can_switch and hover == "font":
        c.box(10, TYPE_TOP, w - 20, 36, 0x272E3B, 8)
    c.text(tr("正文字体"), 19, TYPE_TOP, 82, 36, 13, ICE if v.owner else FAINT)
    family = tr("微软雅黑") if face == FACES[-1] else face
    c.text(family, 98, TYPE_TOP, 115, 36, 13, AQUA if can_switch else FAINT, False, 2, face=face)
    if can_switch:
        c.glyph("next", 214, TYPE_TOP, 20, 36, 10, AQUA)
    y = TYPE_TOP + 36
    c.text(tr("正文字号"), 19, y, 96, 32, 13, ICE if v.owner else FAINT)
    c.text(str(v.font_size), 159, y, 39, 32, 14, ICE, True, 1)
    for key, icon, x, active in (("smaller", "minus", 123, v.font_size > MIN_FONT),
                                 ("bigger", "plus", 198, v.font_size < MAX_FONT)):
        c.box(x, y + 2, 36, 28, 0x344158 if hover == key and active else 0x232938, 7)
        c.glyph(icon, x, y + 2, 36, 28, 12, AQUA if active and v.owner else 0x64728A)
    c.box(14, OPTIONS_END, w - 28, 1, EDGE)
    y = OPTIONS_END + 5
    if notice or not v.owner:
        c.text(tr(notice) or tr("连接后可更改提醒选项"), 15, y, w - 30, 32, 11, 0xFFB28D, False, 1)
    else:
        c.text(tr("本次已完成 {count} 项", count=v.total or v.completed), 19, y, w - 96, 32, 12, FAINT)
        c.text(tr("清零"), w - 68, y, 54, 32, 12,
               (ICE if hover == "clearCount" else AQUA) if v.total or v.completed else 0x667490, False, 1)
    c.box(14, OPTIONS_END + 53, w - 28, 36, 0x542939 if hover == "exit" else 0x2D1E2C, 8)
    c.text(tr("完全退出"), 14, OPTIONS_END + 53, w - 28, 36, 13, 0xFFABB8, True, 1)


def _question_lines(text):
    """Prefer a clause boundary when a short Chinese question needs two lines."""
    if 16 <= len(text) <= 30:
        breaks = [i for i, char in enumerate(text, 1)
                  if char in "，。？！；：" and 4 <= i <= 15 and 4 <= len(text) - i <= 15]
        if breaks:
            split = min(breaks, key=lambda i: abs(len(text) - 2 * i))
            return text[:split] + "\n" + text[split:]
    return text


def _alert(c, art, layout, hover, alert, queued):
    if not alert:
        return
    tr = layout.view.language
    note, prefs = alert
    w, h = layout.width, layout.height
    bottom = layout.card_height
    if not art.paint(c.dc, "mark", c.px(14), c.px(18), c.px(34), c.px(34)):
        c.logo(14, 18, 34)
    recap = isinstance(note, notices.Recap)
    title = tr("全屏汇总") if recap else tr(note.title) if note.demo else note.title
    preview = not recap and prefs["preview"] and note.kind not in activity.UPDATES
    detail = note.label(tr) if recap else tr(note.kind)
    if preview:
        detail = (tr(note.text) if note.demo else note.excerpt)[:140] or tr("新消息")
    if queued and preview and not layout.question:
        detail = tr(note.kind) + " · " + detail
    done = note.kind in notices.COMPLETIONS
    ink = AMBER if recap and note.pinned else MINT if done else accent(note.kind)
    c.text(title, 60, 6 if preview else 10, w - 106, 23, 15, ICE, True)
    if hover == "collapse":
        c.box(w - 31, 6, 24, 24, 0x502636, 7)
    c.glyph("collapse", w - 31, 6, 24, 24, 10, ICE if hover == "collapse" else FAINT)
    if layout.question and prefs["preview"] and note.kind == activity.QUESTION and note.text:
        c.text(_question_lines(note.text), 60, 30, w - 77, 36, 12, ICE, wrap=True, preview=True)
    elif preview:
        c.text(detail, 60, 27, w - 79, 19, 12, FAINT)
    else:
        if done:
            c.glyph("done", 59, 35, 16, 22, 12, ink)
        x = 80 if done else 60
        c.text(detail, x, 35, w - x - (100 if queued and not layout.upcoming else 63), 22, 13, ink)
        c.glyph("next", w - 62, 22, 24, 24, 12, AQUA if hover == "read" else FAINT)
    if layout.upcoming:
        title, kind = layout.upcoming
        summary = kind == notices.Recap.kind
        c.box(12, bottom - 1, w - 24, 1, EDGE)
        if hover == "nextAlert":
            c.box(8, bottom + 2, w - 16, 24, 0x1B2843, 7)
        if summary:
            c.text(tr(kind), 14, bottom + 2, w - 108, 23, 11, LILAC, True)
        else:
            c.text(tr(kind), 14, bottom + 2, 60, 23, 11, accent(kind), True)
            c.text(title, 76, bottom + 2, w - 170, 23, 11, ICE)
        more = tr("下一条 ({count})  ›", count=queued) if queued > 1 else tr("下一条  ›")
        c.text(more, w - 94, bottom + 2, 78, 23, 11, ICE if hover == "nextAlert" else AQUA, True, 2)
    elif queued:
        c.text(tr("下一条 ({count})  ›", count=queued), w - 99, 45, 82, 19, 11,
               ICE if hover == "nextAlert" else AQUA, True, 2)
    if preview or layout.question:
        if not queued or layout.question:
            c.text(tr(note.kind), w - 103, bottom - 24, 86, 19, 11, ink, False, 2)
        link = tr("原会话  ↗") if note.kind in activity.REQUESTS else tr("查看对话  ›")
        c.text(tr("查看示例") if note.demo else link, 60, bottom - 24, w - 168, 19, 11,
               ICE if hover == "read" else AQUA, True)


def _quota(c, layout, windows):
    tr = layout.view.language
    y = layout.height - FOOTER - layout.quota_height
    w = layout.width
    c.box(18, y, w - 36, 1, EDGE)
    if not windows:
        label = tr("正在读取额度…") if windows is None else tr("额度暂不可用")
        c.text(label, 18, y, w - 36, layout.quota_height, 12, FAINT)
        return
    dual = len(windows) == 2
    width = (w - 56) / 2 if dual else w - 36
    for i, item in enumerate(windows):
        x = 18 + i * (width + 20)
        left = item.remaining
        tint = ROSE if left <= 10 else AMBER if left <= 25 else AQUA
        title = quota.period(item.minutes, tr)
        remaining = tr("剩余 {n}%", n=left)
        reset = ""
        if item.reset:
            local = time.strftime("%m/%d %H:%M", time.localtime(item.reset))
            reset = tr("{when} 重置", when=local)
        if dual:
            label_width = c.measure(remaining, 12, True) + 2
            c.text(title, x, y + 3, width - label_width - 3, 21, 12, ICE)
            c.text(remaining, x, y + 3, width, 21, 12, tint, True, 2)
            c.text(reset, x, y + 32, width, 19, 11, FAINT)
            bar_y = y + 25
        else:
            label_width = c.measure(title, 12) + 9
            c.text(title, x, y + 5, label_width, 24, 12, ICE)
            c.text(remaining, x + label_width, y + 5, 85, 24, 13, tint, True)
            c.text(reset, x + label_width + 85, y + 5, width - label_width - 85, 24, 11, FAINT, align=2)
            bar_y = y + 34
        c.box(x, bar_y, width, 5, 0x343D50, 2.5)
        if left:
            c.box(x, bar_y, width * left / 100, 5, tint, 2.5)


def draw(c, art, layout, hover="", notice="", alert=None, chat=None, saving=(), queued=0, glow="",
         windows=None):
    """Paint one static frame for the current surface of the orb window."""
    v, w, h = layout.view, layout.width, layout.height
    tr = v.language
    if layout.mode == "orb":
        _orb(c, art, v, notice, glow)
        return
    c.box(0, 0, w, h, 0x475471)
    c.box(0, 0, w, h, 0x596084, 18)
    c.box(1, 1, w - 2, h - 2, NIGHT, 17)
    if layout.mode != "alert":
        top = 54 if layout.mode == "chat" else HEADER
        c.box(1, 1, w - 2, top - 1, 0x1C1F29, 17)
        c.box(1, 23, w - 2, top - 23, 0x1C1F29)
        c.box(1, top, w - 2, 1, EDGE)
    if layout.mode == "alert":
        _alert(c, art, layout, hover, alert, queued)
        return
    if layout.mode in ("settings", "exit"):
        _settings(c, layout, hover, notice, saving)
        return
    if layout.mode == "chat":
        chat.draw(c, hover)
        return
    if not art.paint(c.dc, "mark", c.px(17), c.px(13), c.px(24), c.px(24)):
        c.logo(17, 13, 24)
    title = tr("会话") if v.owner else tr("本机会话")
    c.text(title, 50, 0, 165, HEADER, 15, ICE, True)
    if v.owner:
        tracked = sum(it.status != "untracked" for it in v.items)
        c.text(str(tracked or len(v.items)), 59 + c.measure(title, 15, True), 1, 76, HEADER, 13, FAINT)
    _icon(c, "settings", w - 66, hover)
    _icon(c, "collapse", w - 34, hover)

    if not layout.items:
        title = tr("正在读取对话…") if v.compact else tr("当前账号暂无可用对话")
        if not v.owner:
            title = tr("请检查 Codex 登录后重新核验") if v.problem else tr("正在核对本机 Codex 账号…")
        c.text(title, 10, HEADER, w - 20, ROW, 12, FAINT, False, 1)
    selected = None
    for i, item in enumerate(layout.items):
        top = HEADER + i * ROW
        pending = item.activity in activity.REQUESTS
        link = pending and hover == "request:" + item.tid
        hot = hover == item.tid or link
        if hot:
            selected = item
            c.box(8, top + 3, w - 16, ROW - 6, 0x252C39, 9)
        elapsed = layout.elapsed[i] if layout.elapsed else ""
        label, _, fg = COLORS.get(item.status, COLORS["unknown"])
        label = tr(label)
        if item.status == "completed":
            label, fg = tr("已完成"), AQUA if item.completed else FAINT
        if chat and item.tid in chat.drafts:
            label, fg = tr("发送中") if item.tid in chat.sending else tr("有草稿"), LILAC
        elif v.problem and item.status != "untracked":
            label, fg = tr("状态未知"), FAINT
        elif item.status == "running" and elapsed:
            label = elapsed
        if pending:
            label, fg = tr(item.activity), AMBER
            if item.activity == activity.QUESTION and elapsed:
                label = elapsed.replace("等待", "待答") if tr.locale == "zh-CN" else elapsed
                if tr.locale == "zh-CN" and not label.startswith("待答"):
                    label = tr("待答") + " " + label
            label += " ↗"
        c.dot(18, top + (ROW - 6) / 2, 6, 6, fg)
        count = count_label(item.completed)
        width = (0, 15, 19, 25)[len(count)]
        label_width = min(112, max(57, c.measure(label, 12) + 2))
        title_width = w - 66 - width - label_width
        c.text(item.title, 33, top, title_width, ROW, 14, AQUA if hot else ICE, True)
        if count:
            left = 41 + min(title_width, c.measure(item.title, 14, True))
            c.box(left, top + 13, width, 17, 0x304667, 5)
            c.text(count, left, top + 12, width, 18, 11, 0xBEDAFF, True, 1)
        c.text(label, w - 18 - label_width, top, label_width, ROW, 12, ICE if link else fg, False, 2)

    if layout.quota_height:
        _quota(c, layout, windows)
    y = h - FOOTER
    c.box(1, y, w - 2, 1, EDGE)
    if hover == "board":
        c.box(8, y + 6, 93, 32, 0x263143, 8)
    for dx in (0, 7):
        for dy in (0, 7):
            c.box(18 + dx, y + 16 + dy, 5.5, 5.5, AQUA, 1.5)
            c.box(19 + dx, y + 17 + dy, 3.5, 3.5, NIGHT, 1)
    c.text(tr("打开看板"), 37, y, 65, FOOTER, 12, AQUA)
    if not v.owner:
        c.text(tr("未连接") if v.problem else tr("正在连接"), 104, y, w - 120, FOOTER, 11, FAINT, False, 2)
        return
    if notice or v.problem:
        c.text(tr(notice) or tr("同步暂时中断"), 100, y, w - 115, FOOTER, 11, AMBER, False, 2)
        return
    if selected:
        label = "  ·  ".join(filter(None, (selected.model or tr("模型未记录"), selected.combo)))
    else:
        models = {i.model for i in layout.items}
        label = models.pop() if len(models) == 1 else tr("多个模型") if models else ""
    if layout.pages > 1 and not selected:
        c.text(label, 103, y, w - 220, FOOTER, 11, FAINT, False, 2)
        for key, x, ok in (("prev", w - 108, layout.page > 0),
                           ("next", w - 34, layout.page + 1 < layout.pages)):
            if hover == key and ok:
                c.box(x, y + 8, 28, 28, 0x263143, 7)
            c.glyph("back" if key == "prev" else "next", x, y, 28, FOOTER, 11,
                    AQUA if ok else 0x50586B)
        c.text(f"{layout.page + 1} / {layout.pages}", w - 81, y, 48, FOOTER, 11, ICE, False, 1)
    else:
        c.text(label or tr("模型未记录"), 104, y, w - 122, FOOTER, 11, FAINT, False, 2)
