"""Selectable, read-only Win32 text. Only app-formatted ranges are links."""
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache

from floatpaint import bind, color
import nativeinput
import typography


CONTROL_ID = 0x51
LEADING = 1.70
_BOLD, _SIZE, _FACE, _BACKGROUND = 1, 0x80000000, 0x20000000, 0x04000000
# Ink, relative point size, bold, fixed-width face, optional background.
_BODY = (0xD4D8E2, 1., False, False, None)
_STYLES = {
    "assistant": (0x95BDFA, .86, True, False, None),
    "user": (0xBAAFFE, .85, True, False, None),
    "progress": (0x8FAACA, .83, True, False, None),
    "notice": (0x82DBBB, .85, True, False, None),
    "plain": (0xD4D8E2, .97, False, False, None),
    "update": (0xB7C0D3, .94, False, False, None),
    "title": (0xF1F3F9, 1.31, True, False, None),
    "heading": (0xEEF0F5, 1.06, True, False, None),
    "strong": (0xEEF0F5, 1., True, False, None),
    "marker": (0x95A8C9, 1., True, False, None),
    "symbol": (0x8FBEFF, .98, False, False, None),
    "code": (0xB7E7D9, .96, False, True, 0x1D3245),
    "language": (0x8FD7C6, .85, True, True, None),
    "pre": (0xCBE6E2, .94, False, True, 0x16263A),
    "quote": (0xB8C6DF, .96, False, False, None),
    "rule": (0x3D5270, .92, False, False, None),
    "headrow": (0xAEC4E7, .93, True, False, None),
    "separator": (0x6982A2, .95, False, False, None),
}
_EN_LINK = 0x70B
_COLOR, _UNDERLINE, _LINK = 0x40000000, 4, 32
_MOVE, _DOWN, _UP, _LEAVE = 0x200, 0x201, 0x202, 0x2A3


class _Scroll(C.Structure):
    _fields_ = [("size", W.UINT), ("mask", W.UINT), ("minimum", C.c_int), ("maximum", C.c_int),
                ("page", W.UINT), ("position", C.c_int), ("tracking", C.c_int)]


def setup(user):
    bind(user.SystemParametersInfoW, W.BOOL, W.UINT, W.UINT, W.LPVOID, W.UINT)
    bind(user.GetClientRect, W.BOOL, W.HWND, C.POINTER(W.RECT))
    bind(user.GetWindowLongW, W.LONG, W.HWND, C.c_int)
    bind(user.GetScrollInfo, W.BOOL, W.HWND, C.c_int, C.POINTER(_Scroll))


class _Range(C.Structure):
    _fields_ = [("start", W.LONG), ("end", W.LONG)]


class _Format(C.Structure):
    _fields_ = [("size", W.UINT), ("mask", W.DWORD), ("effects", W.DWORD),
                ("height", W.LONG), ("offset", W.LONG), ("color", W.COLORREF),
                ("charset", C.c_ubyte), ("pitch", C.c_ubyte), ("name", W.WCHAR * 32)]


class _Format2(_Format):
    _fields_ = [("weight", W.WORD), ("spacing", C.c_short), ("background", W.COLORREF),
                ("locale", W.DWORD), ("reserved", W.DWORD), ("style", C.c_short),
                ("kerning", W.WORD), ("flags", W.BYTE * 4)]


class _Paragraph(C.Structure):
    # PARAFORMAT2. Lengths are twips, independently of display scaling.
    _fields_ = [("size", W.UINT), ("mask", W.DWORD), ("numbering", W.WORD), ("flags", W.WORD),
                ("left", W.LONG), ("right", W.LONG), ("hanging", W.LONG),
                ("alignment", W.WORD), ("count", C.c_short), ("tabs", W.LONG * 32),
                ("before", W.LONG), ("after", W.LONG), ("line", W.LONG),
                ("style", C.c_short), ("rule", C.c_ubyte),
                ("level", C.c_ubyte), ("shading_borders", W.WORD * 8)]


class _Header(C.Structure):
    _fields_ = [("hwnd", W.HWND), ("id", C.c_size_t), ("code", W.UINT)]


class _Link(C.Structure):
    # richedit.h packs ENLINK at 4 bytes, including on 64-bit Windows.
    _pack_ = 4
    _fields_ = [("header", _Header), ("msg", W.UINT), ("w", W.WPARAM),
                ("l", W.LPARAM), ("range", _Range)]


@lru_cache(maxsize=1)
def library():
    # Load the system control only when first opening a conversation.
    return C.WinDLL("msftedit.dll", winmode=0x800)


def format_editor(card, ink):
    """Match the editor's native paragraph metrics to its measured pixel rows."""
    send, hwnd = card.u.SendMessageW, card.editor
    fmt = _Format2(size=C.sizeof(_Format2), mask=_COLOR, color=color(ink))
    send(hwnd, 0x400 + 68, 0, C.addressof(fmt))
    margin = max(3, round(3 * card.scale))
    send(hwnd, 0xD3, 3, margin | (margin << 16))  # EM_SETMARGINS
    if card.edit_line:
        dpi = card.u.GetDpiForWindow(hwnd) if hasattr(card.u, "GetDpiForWindow") else 0
        dpi = dpi or round(96 * card.scale)
        para = _Paragraph(size=C.sizeof(_Paragraph), mask=0x100 | 0x40 | 0x80,
                          line=round(card.edit_line * 1440 / dpi), rule=4)
        send(hwnd, 0x400 + 71, 0, C.addressof(para))


class Reader:
    def __init__(self, card, style, paper):
        self.card = card
        self.refs = {}
        self.styles = None
        self.balance, self.indents = {}, {}
        self.resources, self.compact = (), False
        self.preview = ""
        self.pressed = self.released = None
        self.hwnd = None
        self.proc = None
        self.wheel_delta = 0
        try:
            library()
            self.hwnd = self.create("RICHEDIT50W", style)
        except OSError:
            pass
        self.rich = bool(self.hwnd)
        if not self.rich:
            self.hwnd = self.create("EDIT", style)
        if not self.hwnd:
            raise OSError("无法创建消息区域")
        try:
            if self.rich:
                self.send(0x400 + 67, 0, color(paper))       # EM_SETBKGNDCOLOR
                self.send(0x400 + 82, 0)                     # EM_SETUNDOLIMIT
                self.send(0x400 + 91, 0)                     # EM_AUTOURLDETECT
                self.send(0x400 + 53, 0, 100000)             # EM_EXLIMITTEXT
                self.send(0x400 + 69, 0, 0x04000000)         # ENM_LINK
            self.proc = nativeinput.subclass(self.hwnd, self.mouse, self.after_scroll)
        except Exception:
            card.u.DestroyWindow(self.hwnd)
            raise

    def create(self, name, style):
        return self.card.u.CreateWindowExW(0, name, "", style, 0, 0, 1, 1,
                                           self.card.hwnd, CONTROL_ID, self.card.panel.module, None)

    def release(self):
        # Drop targets immediately on fold or account change, even if Python
        # has not collected the subclass callback yet.
        self.refs.clear()
        self.styles = None
        self.balance, self.indents = {}, {}
        self.resources = ()
        self.preview = ""
        self.pressed = self.released = self.proc = self.card = None

    def send(self, msg, w=0, l=0):
        return self.card.u.SendMessageW(self.hwnd, msg, w, l)

    def scroll_info(self):
        # RichEdit retains the old range after removing its scroll bar.
        if not self.card.u.GetWindowLongW(self.hwnd, -16) & 0x00200000:  # GWL_STYLE / WS_VSCROLL
            return 0, 0
        bar = _Scroll(size=C.sizeof(_Scroll), mask=7)
        if not self.card.u.GetScrollInfo(self.hwnd, 1, C.byref(bar)) or not bar.page:
            return 0, 0
        return bar.position, max(0, bar.maximum + 1 - bar.page)

    def after_scroll(self, hwnd, msg, w, l):
        if (msg in (0x20A, 0x115, 0x100, 0xB6, 0x202) and self.card
                and hasattr(self.card, "update_jump")):
            self.card.update_jump()

    def reading_position(self):
        """Remember a character, not a line number that changes when text wraps."""
        pos, limit = self.scroll_info()
        if not limit or not pos:
            return 0
        if pos >= limit - 1:
            return None
        return self.send(0xBB, self.send(0xCE))  # EM_LINEINDEX, EM_GETFIRSTVISIBLELINE

    def restore_position(self, index):
        if index is None:
            self.send(0x115, 7)
        elif not index:
            self.send(0x115, 6)
        else:
            line = self.send(0xC9, max(index, 0))  # EM_LINEFROMCHAR
            delta = line - self.send(0xCE)
            if delta:
                self.send(0xB6, 0, delta)  # EM_LINESCROLL

    def select(self, start, end):
        span = _Range(start, end)
        self.send(0x400 + 55, 0, C.addressof(span))  # EM_EXSETSEL

    def format(self, start, end, style=""):
        self.select(start, end)
        if style == "link":
            # Link identity comes exclusively from signed reference spans.
            fmt = _Format(size=C.sizeof(_Format), mask=_COLOR | _LINK | _UNDERLINE,
                          effects=_LINK | _UNDERLINE, color=color(0x8FBEFF))
        else:
            ink, scale, bold, mono, paper = _STYLES.get(style, _BODY)
            fmt = _Format2(size=C.sizeof(_Format2),
                           mask=_COLOR | _LINK | _UNDERLINE | _BOLD | _SIZE | _FACE | _BACKGROUND,
                           effects=(_BOLD if bold else 0) | (_BACKGROUND if paper is None else 0),
                           color=color(ink), height=round(self.em * scale), background=color(paper or 0),
                           name="Consolas" if mono else "Segoe UI Symbol" if style == "symbol" else
                           getattr(self.card, "face", "Microsoft YaHei UI"))
        return self.send(0x400 + 68, 1, C.addressof(fmt))  # EM_SETCHARFORMAT

    def paragraph(self, start, gap=0, left=0, hanging=0, tabs=(), kind="", end=None):
        self.select(start, (start if end is None else end) if kind else -1)
        leading = LEADING + (.32 if kind == "title" else 0)
        para = _Paragraph(size=C.sizeof(_Paragraph), mask=0x100 | 0x40 | 0x80 | 1 | 2 | 4 | 16,
                          before=round(gap * self.em / 15), left=round(left * self.em),
                          hanging=round(hanging * self.em), line=round(self.em * leading),
                          rule=4, count=len(tabs))
        for k, tab in enumerate(tabs):
            para.tabs[k] = round(tab * self.em)
        self.send(0x400 + 71, 0, C.addressof(para))  # EM_SETPARAFORMAT

    def rewrap(self, retry=True):
        """Keep short CJK clauses intact and reclaim whitespace in a short viewport."""
        if not self.rich or not (self.balance or self.resources):
            return
        bounds = W.RECT()
        if not self.card.u.GetClientRect(self.hwnd, C.byref(bounds)):
            return
        em = self.em * self.card.scale / 15
        room = (bounds.right - bounds.left) / em
        original = None
        compact = (bounds.bottom - bounds.top) < 23 * em
        if self.resources and compact != self.compact:
            original = _Range()
            self.send(0x400 + 52, 0, C.addressof(original))
            for start, gap, *_, end in self.resources:
                self.select(start, end)
                before = round((12 if compact else gap) * self.em / 15)
                para = _Paragraph(size=C.sizeof(_Paragraph), mask=0x40, before=before)
                self.send(0x400 + 71, 0, C.addressof(para))
            self.compact = compact
        for start, (total, split) in self.balance.items():
            right = round((room - split - .55) * self.em) if split + .75 < room < total else 0
            if right != self.indents.get(start, 0):
                if original is None:
                    original = _Range()
                    self.send(0x400 + 52, 0, C.addressof(original))  # EM_EXGETSEL
                self.select(start, start)
                para = _Paragraph(size=C.sizeof(_Paragraph), mask=2, right=right)
                self.send(0x400 + 71, 0, C.addressof(para))
                self.indents[start] = right
        if original is not None:
            self.select(original.start, original.end)
            # A shorter paragraph can remove the native scroll bar. Rebalance
            # once against the newly available text width.
            old_width = bounds.right
            if retry and self.card.u.GetClientRect(self.hwnd, C.byref(bounds)) and bounds.right != old_width:
                self.rewrap(False)

    def display(self, text, refs, styles=None):
        self.preview, self.refs, self.styles = "", {}, styles
        self.pressed = self.released = None
        self.send(0x0B, 0)  # WM_SETREDRAW
        try:
            if not self.card.u.SetWindowTextW(self.hwnd, text):
                raise OSError("无法显示消息")
            if self.rich:
                font = _Format(size=C.sizeof(_Format))
                self.send(0x400 + 58, 0, C.addressof(font))  # EM_GETCHARFORMAT
                self.em = font.height if font.height > 0 else 225
                self.balance, self.indents = typography.clause_breaks(text), {}
                self.format(0, -1)
                self.paragraph(0)
                runs, paragraphs = styles or ((), ())
                self.resources = [p for p in paragraphs if p[5] == "resources"]
                self.compact = False
                for paragraph in paragraphs:
                    self.paragraph(*paragraph)
                for run in runs:
                    self.format(*run)
                for ref in refs:
                    span = (ref["start"], ref["end"])
                    if self.format(*span, "link"):
                        self.refs[span] = ref
                self.rewrap()
            self.send(0xB1, 0, 0)
            self.send(0x115, 6)  # WM_VSCROLL, SB_TOP
        finally:
            self.send(0x0B, 1)
            self.card.u.InvalidateRect(self.hwnd, None, True)

    def notify(self, address):
        """Use RichEdit's actual hit-tested range, never a URL supplied by a control."""
        header = _Header.from_address(address)
        if header.hwnd != self.hwnd or header.code != _EN_LINK:
            return 0
        event = _Link.from_address(address)
        ref = self.refs.get((event.range.start, event.range.end))
        if ref and event.msg == _DOWN:
            self.pressed = ref, C.c_short(event.l).value, C.c_short(event.l >> 16).value
        elif event.msg == _UP:
            clicked, self.released = self.released, None
            if ref and clicked is ref:
                self.card.open_ref(ref)
        return 0

    def hover_at(self, x, y):
        """EM_CHARFROMPOS returns the nearest caret, including after a glyph."""
        point = W.POINT(x, y)
        pos = self.send(0x400 + 39, 0, C.addressof(point))
        edge = W.POINT()
        self.send(0x400 + 38, C.addressof(edge), pos)  # EM_POSFROMCHAR
        if x < edge.x or y < edge.y:
            pos -= 1
        for (start, end), ref in self.refs.items():
            if start <= pos < end:
                return ref["target"]
        return ""

    def mouse(self, hwnd, msg, w, l):
        if msg == 0x100 and w == 0x74:
            self.card.click("refresh")
            return 0
        if msg == 0x100 and w == 27:
            self.card.u.PostMessageW(self.card.hwnd, nativeinput.ESCAPE, 0, 0)
            return 0
        if (msg == 0x115 and w == 7) or (msg == 0x100 and w == 35):
            # RichEdit estimates the height of an unvisited long document.
            # Measure it once before jumping so a single End reaches the last line.
            self.send(0xBA)
        if msg == 0x20A and not w & 0x0C:
            # The editor is normally focused. Route both children through the
            # same scroll path and accumulate high resolution trackpad deltas.
            self.wheel_delta, command = nativeinput.wheel(self.card.u, self.wheel_delta, w)
            if command:
                if self.preview:
                    self.preview = ""
                    self.card.redraw()
                self.send(*command)
            return 0
        if not self.refs:
            return
        if msg in (_DOWN, 0x203, 0x1F, _LEAVE):
            self.pressed = self.released = None
        elif msg == 0x215:  # RichEdit releases capture before sending EN_LINK.
            self.pressed = None
        if msg in (_MOVE, _UP) and self.pressed:
            _, px, py = self.pressed
            if max(abs(px - C.c_short(l).value), abs(py - C.c_short(l >> 16).value)) > 4 * self.card.scale:
                self.pressed = None
        if msg == _UP:
            self.released = self.pressed[0] if self.pressed else None
            self.pressed = None
        if msg in (_MOVE, _LEAVE, _DOWN, 0x20A, 0x115):
            target = (self.hover_at(C.c_short(l).value, C.c_short(l >> 16).value)
                      if msg == _MOVE and not w & 1 else "")
            if target != self.preview:
                self.preview = target
                if target:
                    self.card.panel.track_leave(hwnd)
                self.card.redraw()
            if target:
                u = self.card.u
                u.SetCursor(u.LoadCursorW(None, 32649))  # IDC_HAND
