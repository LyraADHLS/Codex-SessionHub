"""Double-buffered Win32 painting for the Codex SessionHub conversation switcher."""
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache

import activity
import notices
from switcher import (OPTIONS, OPTIONS_TOP, OPTION_HEIGHT, OPTIONS_END, QUIET_LABELS, EXTRAS_TOP, EXTRAS_GAP,
                      LANGUAGE_TOP, LANGUAGE_BUTTONS, HEADER, ROW, FOOTER)
from winpaint import Artwork, bind

INK, MUTED, VIOLET = 0x1A2540, 0x64728A, 0x5444D6
WASH, DIVIDER = 0xF3F2FF, 0xE9ECF4
NIGHT, EDGE, ICE, FAINT = 0x0D111C, 0x282F47, 0xEDF4FF, 0xA1B1CF
AQUA, LILAC, MINT = 0x87DEFF, 0xC1ADFF, 0x6BF1C6
AMBER, ROSE = 0xFFD092, 0xFFA4AD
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
    bind(g.BitBlt, W.BOOL, dc, n, n, n, n, dc, n, n, W.DWORD)
    bind(u.DrawTextW, n, dc, W.LPCWSTR, n, C.POINTER(W.RECT), W.UINT)
    bind(u.DrawIconEx, W.BOOL, dc, n, n, W.HICON, n, n, W.UINT, W.HBRUSH, W.UINT)
    return g, u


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

    def text(self, value, x, y, w, h, size, rgb, bold=False, align=0, wrap=False, face=None,
             preview=False):
        if not value:
            return
        p, g = self.px, self.g
        face = face or ("Segoe UI" if value.isascii() else "Microsoft YaHei UI")
        key = (size, bold, face)
        if key not in self.fonts:
            self.fonts[key] = g.CreateFontW(-p(size), 0, 0, 0, 600 if bold else 400,
                                            0, 0, 0, 1, 0, 0, 5, 0, face)
        g.SelectObject(self.dc, self.fonts[key])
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


def _icon(c, key, glyph, x, hover):
    if hover == key:
        c.box(x, 10, 28, 28, 0x502636 if key == "collapse" else 0x293657, 8)
    c.text(glyph, x, 7, 28, 32, 17 if key == "settings" else 19,
           ICE if hover == key else 0xB8C7E6, False, 1, face="Segoe UI Symbol")


def _settings(c, layout, hover, notice, saving):
    v, w = layout.view, layout.width
    tr = v.language
    exiting = layout.mode == "exit"
    _icon(c, "back", "‹", 8, hover)
    _icon(c, "collapse", "×", w - 34, hover)
    c.text(tr("确认退出？") if exiting else tr("悬浮球设置"), 43, 0, w - 86, HEADER, 15, ICE, True)
    c.box(13, 47, w - 26, 1, EDGE)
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
    if not art.paint(c.dc, "mark", c.px(10), c.px(14), c.px(42), c.px(42)):
        c.logo(14, 18, 34)
    recap = isinstance(note, notices.Recap)
    title = tr("全屏汇总") if recap else tr(note.title) if note.demo else note.title
    c.text(title, 61, 7, w - 102, 22, 14, ICE, True)
    _icon(c, "collapse", "×", w - 34, hover)
    preview = not recap and prefs["preview"] and note.kind not in activity.UPDATES
    detail = note.label(tr) if recap else tr(note.kind)
    if preview:
        detail = (tr(note.text) if note.demo else note.excerpt)[:140]
    if not detail:
        detail = tr("新消息")
    if queued and preview and not layout.question:
        detail = tr(note.kind) + " · " + detail
    ink = AMBER if recap and note.pinned else accent(note.kind)
    bottom = layout.card_height
    if layout.question and prefs["preview"] and note.kind == activity.QUESTION and note.text:
        c.text(_question_lines(note.text), 61, 30, w - 77, 35, 12, ICE, wrap=True, preview=True)
    else:
        c.text(detail, 61, 29, w - 83, 17, 11, FAINT if preview else ink)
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
    if (preview and not queued) or layout.question:
        c.text(tr(note.kind), w - 86, bottom - 25, 68, 19, 11, ink, False, 2)
    link = tr("原会话  ↗") if note.kind in activity.REQUESTS else tr("查看对话  ›")
    if recap:
        link = tr("查看列表  ›")
    c.text(tr("查看示例") if note.demo else link, 61, bottom - 25, w - 83, 19, 11,
           ICE if hover == "read" else AQUA, True)


def draw(c, art, layout, hover="", notice="", alert=None, chat=None, saving=(), queued=0, glow=""):
    """Paint one static frame for the current surface of the orb window."""
    v, w, h = layout.view, layout.width, layout.height
    tr = v.language
    if layout.mode == "orb":
        _orb(c, art, v, notice, glow)
        return
    c.box(0, 0, w, h, 0x03050D)
    c.box(1, 1, w - 2, h - 2, 0x455278, 13)
    c.box(2, 2, w - 4, h - 4, NIGHT, 12)
    art.paint(c.dc, "horizon", 0, 0, c.width, c.px(HEADER))
    if layout.mode == "alert":
        _alert(c, art, layout, hover, alert, queued)
        return
    if layout.mode in ("settings", "exit"):
        _settings(c, layout, hover, notice, saving)
        return
    if layout.mode == "chat":
        chat.draw(c, hover)
        return
    if not art.paint(c.dc, "mark", c.px(11), c.px(9), c.px(30), c.px(30)):
        c.logo(13, 11, 26)
    c.text("Codex SessionHub", 48, 3, w - 116, 24, 13, ICE, True)
    c.text(tr("{count} 个对话", count=len(v.items)) if v.owner else tr("本机会话"), 48, 24, w - 116, 20, 11, FAINT)
    _icon(c, "settings", "⚙", w - 66, hover)
    _icon(c, "collapse", "×", w - 34, hover)

    c.box(13, HEADER - 1, w - 26, 1, EDGE)
    if not layout.items:
        title = tr("正在读取对话…") if v.compact else tr("当前账号暂无可用对话")
        if not v.owner:
            title = tr("请检查 Codex 登录后重新核验") if v.problem else tr("正在核对本机 Codex 账号…")
        c.text(title, 10, HEADER, w - 20, ROW, 12, FAINT, False, 1)
    for i, item in enumerate(layout.items):
        top = HEADER + i * ROW
        pending = item.activity in activity.REQUESTS
        link = pending and hover == "request:" + item.tid
        hot = hover == item.tid or link
        if hot:
            c.box(7, top + 1, w - 14, ROW - 2, 0x1B2843, 8)
        if item.completed:
            label = count_label(item.completed)
            width = (15, 19, 24)[len(label) - 1]
            c.box(6, top + 7, width, 15, 0x153653, 7)
            c.text(label, 6, top + 6, width, 16, 10, AQUA, True, 1)
        c.text(item.title, 34, top + 3, w - (122 if pending else 111), 20, 13, AQUA if hot else ICE, True)
        elapsed = layout.elapsed[i] if layout.elapsed else ""
        show_key = item.combo and (hot or not elapsed)
        detail = item.combo if show_key else elapsed
        c.text(item.model or tr("模型未记录"), 34, top + 23, 98 if detail else w - 50, 16, 11, FAINT)
        if detail:
            color = LILAC if show_key else AMBER if pending else FAINT
            c.text(detail, 136, top + 23, w - 152, 16, 11, color, False, 2)
        label, bg, fg = COLORS.get(item.status, COLORS["unknown"])
        if chat and item.tid in chat.drafts:
            label = "发送中" if item.tid in chat.sending else "有草稿"
            bg, fg = 0x31294D, LILAC
        if v.problem and item.status != "untracked":
            label, bg, fg = COLORS["unknown"]
        label = tr(label)
        if pending:
            label, bg, fg = tr(item.activity) + " ↗", 0x55402B if link else 0x36291F, AMBER
        width = 70 if pending else 58
        c.box(w - 14 - width, top + 4, width, 19, bg, 6)
        c.text(label, w - 14 - width, top + 4, width, 19, 11, fg, False, 1)

    y = h - FOOTER
    c.box(13, y, w - 26, 1, EDGE)
    if hover == "board":
        c.box(8, y + 4, 88, 27, 0x1C2B43, 7)
    for dx in (0, 6.5):
        for dy in (0, 6.5):
            c.box(16 + dx, y + 12 + dy, 5, 5, AQUA, 1)
    c.text(tr("打开看板"), 34, y, 68, FOOTER, 12, AQUA, True)
    if not v.owner:
        c.text(tr("未连接") if v.problem else tr("正在连接"), 104, y, w - 120, FOOTER, 11, FAINT, False, 2)
    elif notice:
        c.text(tr(notice), 100, y, w - 115, FOOTER, 11, 0xFFB28D, False, 2)
    elif v.problem and layout.pages == 1:
        c.text(tr("同步暂时中断"), 105, y, w - 120, FOOTER, 11, 0xFFB28D, False, 2)
    elif layout.pages > 1:
        for key, x, glyph, ok in (("prev", w - 108, "‹", layout.page > 0),
                                  ("next", w - 34, "›", layout.page + 1 < layout.pages)):
            if hover == key and ok:
                c.box(x, y + 4, 28, 27, 0x1C2B43, 7)
            c.text(glyph, x, y - 2, 28, FOOTER, 21, AQUA if ok else 0x465574, False, 1)
        c.text(f"{layout.page + 1} / {layout.pages}", w - 81, y, 48, FOOTER, 11, ICE, True, 1)
    else:
        labels = [tr("执行中 {count}", count=v.running)]
        if v.waiting:
            labels.append(tr("待回应 {n}", n=sum(i.activity in activity.REQUESTS for i in v.items)))
        if v.completed:
            labels.append(tr("待看 {count}", count=v.completed))
        label = "  ·  ".join(labels[-2:])
        c.text(label if v.items else tr("等待同步"), 100, y, w - 115, FOOTER, 11, FAINT, False, 2)
