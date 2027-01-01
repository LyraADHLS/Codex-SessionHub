"""In-place conversation editor for the single Codex SessionHub orb HWND."""
import ctypes as C
from ctypes import wintypes as W
from dataclasses import replace
import threading
import uuid

import notices
from engine import Invalid
import nativeinput
import nativereader
import pictures
import thumbnails
from floatpaint import (AQUA, FAINT, ICE, MINT, NIGHT, LILAC, AMBER, EDGE, COLORS,
                        bind, color, graphics, reading_face)
from switcher import resize_edge
import tray
import typography

PAPER, FIELD = NIGHT, 0x232731
GUIDE = "Enter 发送   ·   Shift + Enter 换行"


class ChatBoxes:
    """Use the same logical coordinates for drawing, child HWNDs and clicks."""

    def __init__(self, width, height, images, scale=1, edit_line=0, rows=1, side=0):
        self.width, self.height = width, height
        line = (edit_line / scale) if edit_line else 23
        self.rows = min(4, max(1, rows))
        self.footer = height - 16
        self.field = self.footer - max(48, line + 15) - (self.rows - 1) * line
        self.toolbar = self.field - 8
        self.thumbnails = self.toolbar - 44
        bottom = self.thumbnails - 12 if images else self.toolbar
        margin = 26 if width >= 440 else 18
        self.reader = (margin, 107, width - 2 * margin, max(42, bottom - 107))
        self.editor = (64, self.field + (self.footer - self.field - self.rows * line) / 2,
                       width - 131 - side, self.rows * line)
        self.step = min(59, (width - 82) // 5)


def theme_control(hwnd):
    try:
        theme = C.WinDLL("uxtheme.dll", winmode=0x800)
        bind(theme.SetWindowTheme, W.LONG, W.HWND, W.LPCWSTR, W.LPCWSTR)
        theme.SetWindowTheme(hwnd, "DarkMode_Explorer", None)
    except (AttributeError, OSError):
        pass


def setup(user):
    g = graphics()[0]
    bind(g.SetBkColor, W.COLORREF, W.HDC, W.COLORREF)
    bind(g.GetTextExtentPoint32W, W.BOOL, W.HDC, W.LPCWSTR, C.c_int, C.POINTER(W.SIZE))
    bind(user.GetDC, W.HDC, W.HWND)
    bind(user.ReleaseDC, C.c_int, W.HWND, W.HDC)
    bind(user.SetWindowLongW, W.LONG, W.HWND, C.c_int, W.LONG)
    bind(user.SetFocus, W.HWND, W.HWND)
    bind(user.EnableWindow, W.BOOL, W.HWND, W.BOOL)
    bind(user.GetActiveWindow, W.HWND)
    bind(user.GetForegroundWindow, W.HWND)
    bind(user.IsWindowVisible, W.BOOL, W.HWND)
    bind(user.IsIconic, W.BOOL, W.HWND)
    bind(user.SetWindowTextW, W.BOOL, W.HWND, W.LPCWSTR)
    bind(user.GetWindowTextLengthW, C.c_int, W.HWND)
    bind(user.GetWindowTextW, C.c_int, W.HWND, W.LPWSTR, C.c_int)
    bind(user.MoveWindow, W.BOOL, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.BOOL)
    bind(user.UpdateWindow, W.BOOL, W.HWND)
    bind(user.ShowScrollBar, W.BOOL, W.HWND, C.c_int, W.BOOL)
    if hasattr(user, "GetDpiForWindow"):
        bind(user.GetDpiForWindow, W.UINT, W.HWND)
    nativeinput.setup(user)
    nativereader.setup(user)


def windows_text(text):
    return text.replace("\0", "").replace("\r\n", "\n").replace("\n", "\r\n")


def with_queued_reply(data, body):
    """Keep the local echo in both layouts without interpreting sent text as Markdown."""
    text, refs, styles = data
    label = "你 · 已入队"
    start = typography.units(text) + 1
    runs, paragraphs = styles or ([], [])
    return (text + "\n" + label + "\n" + body, refs,
            (runs + [(start, start + typography.units(label), "user")],
             paragraphs + [(start, 14, 0, 0, (), "user")]))


def dispose(images):
    for _, preview, _ in images:
        thumbnails.dispose(preview)
    images.clear()


class Conversation:
    """Own only child controls. Folded drafts are in memory, scoped to the account."""

    def __init__(self, panel):
        self.panel = panel
        self.text_services = None
        self.reader = self.editor = self.font = self.input_proc = None
        self.font_scale = None
        self.edit_line = 0
        self.rich_editor = self.composing = self.layout_pending = False
        self.editor_scroll = self.reflowing = self.expanded_context = False
        self.edit_rows, self.jump, self.side = 1, "", 0
        self.face = ""
        self.document = self.opening = None
        self.note = self.view = self.pending = self.token = None
        self.busy = self.hint = self.title = self.model = ""
        self.images, self.drafts, self.sending, self.results = [], {}, {}, {}
        self.bookmarks = {}
        self.content = ""
        self.source_refs, self.source_styles = (), None
        self.previous_window = None
        self.resume_input = False

    @property
    def u(self):
        return self.panel.u

    @property
    def hwnd(self):
        return self.panel.hwnd

    @property
    def scale(self):
        return self.panel.scale

    @property
    def boxes(self):
        frame = self.panel.layout
        return ChatBoxes(frame.width, frame.height, bool(self.images), self.scale, self.edit_line,
                         self.edit_rows, self.side)

    def redraw(self):
        self.panel.frame_key = None
        self.panel.redraw()

    def clear(self, keep=lambda tid: False):
        if self.note and not keep(self.note.tid):
            self.panel.enter("orb")
        for tid in list(self.drafts):
            if not keep(tid):
                dispose(self.drafts.pop(tid)[1])
        for mapping in (self.sending, self.results, self.bookmarks):
            for tid in list(mapping):
                if not keep(tid):
                    mapping.pop(tid)

    def start(self, note):
        self.note = note
        self.title, self.model = note.title, note.model
        self.token = uuid.uuid4().hex
        self.busy = "send" if note.tid in self.sending else ""
        body, self.images = self.drafts.pop(note.tid, ("", []))
        self.u.SetWindowLongW(self.hwnd, -20, 0x88)
        try:
            self.controls()
        except Exception:
            self.drafts[note.tid] = (body, self.images)
            self.images = []
            self.detach(save=False)
            raise
        if body:
            self.u.SetWindowTextW(self.editor, windows_text(body))
            self.update_editor_scroll()
            end = self.u.GetWindowTextLengthW(self.editor)
            self.u.SendMessageW(self.editor, 0xB1, end, end)
            self.u.SendMessageW(self.editor, 0x115, 7, 0)  # WM_VSCROLL, SB_BOTTOM
        self.previous_window = self.u.GetForegroundWindow()
        self.u.SetForegroundWindow(self.hwnd)
        self.u.SetFocus(self.editor)
        if self.busy:
            self.lock_input()
            self.hint = "正在发送…"
            self.set_text("正在等待入队结果…")
        elif note.demo:
            self._display()
            self.u.SendMessageW(self.editor, 0xCF, 1, 0)
            self.u.ShowWindow(self.editor, 0)
            self.u.SetFocus(self.reader)
            self.hint = "这是模拟消息，不会发送。"
        else:
            self.refresh()
        self.redraw()

    def detach(self, save=True):
        if not self.note:
            return
        text = self.body()
        if save:
            self.remember()
        if save and not self.note.demo and (text or self.images):
            self.drafts[self.note.tid] = (text, self.images)
        else:
            dispose(self.images)
        self.images = []
        for child in (self.reader, self.editor):
            if child:
                self.u.DestroyWindow(child)
        if self.document:
            self.document.release()
        if self.text_services:
            self.text_services.CoUninitialize()
            self.text_services = None
        if self.font:
            self.panel.g.DeleteObject(self.font)
        self.reader = self.editor = self.font = self.input_proc = None
        self.font_scale = None
        self.edit_line = 0
        self.rich_editor = self.composing = self.layout_pending = False
        self.editor_scroll = self.reflowing = self.expanded_context = False
        self.edit_rows, self.jump, self.side = 1, "", 0
        self.face = ""
        self.document = self.opening = None
        self.view = self.note = self.pending = self.token = None
        self.content = self.title = self.model = self.busy = self.hint = ""
        self.source_refs, self.source_styles = (), None
        self.resume_input = False
        self.u.SetWindowLongW(self.hwnd, -20, 0x08000088)
        target, self.previous_window = self.previous_window, None
        if (target and target != self.hwnd and self.u.GetForegroundWindow() == self.hwnd
                and self.u.IsWindowVisible(target)):
            self.u.SetForegroundWindow(target)

    def controls(self):
        u = self.u
        first = not self.editor
        mark = self.document.reading_position() if not first else None
        if not self.editor:
            self.text_services = nativeinput.start_text_services()
            common = 0x40000000 | 0x0004 | 0x0040
            self.document = nativereader.Reader(self, common | 0x00200000 | 0x0800, PAPER)
            self.reader = self.document.hwnd
            self.editor, self.rich_editor = nativeinput.create(self, common | 0x1000 | 0x10000,
                                                               color(FIELD))
            if not self.reader or not self.editor:
                raise OSError("无法创建回复框")
            self.input_proc = nativeinput.attach(self)
            for child in (self.reader, self.editor):
                theme_control(child)
        font = self.font
        self.face = reading_face(self.panel.view.font)
        size = self.panel.view.font_size
        metrics = (self.scale, size, self.face)
        new_font = self.font_scale != metrics
        if new_font:
            self.font_scale = metrics
            self.font = graphics()[0].CreateFontW(-round(size * self.scale), 0, 0, 0, 400,
                                                 0, 0, 0, 1, 0, 0, 4, 0, self.face)
            for child in (self.reader, self.editor):
                u.SendMessageW(child, 0x30, self.font, 1)
            self.edit_line = self.line_height()
            if self.rich_editor:
                nativereader.format_editor(self, ICE)
        self.resize_reader()
        if new_font and font and self.content:
            self._display()
        self.arrange_editor(force=True)
        if first:
            for child in (self.reader, self.editor):
                u.ShowWindow(child, 4)
        else:
            self.document.restore_position(mark)
        if new_font and font:
            self.panel.g.DeleteObject(font)
        self.update_jump()

    def line_height(self):
        g = graphics()[0]
        dc = self.u.GetDC(self.editor)
        if not dc:
            return 0
        old = g.SelectObject(dc, self.font)
        try:
            size = W.SIZE()
            if g.GetTextExtentPoint32W(dc, "字", 1, C.byref(size)):
                return size.cy
            return 0
        finally:
            g.SelectObject(dc, old)
            self.u.ReleaseDC(self.editor, dc)

    def draw_placeholder(self, hwnd, dc):
        # Multiline EDIT does not support EM_SETCUEBANNER. This hint never
        # becomes part of the draft, selection, IME composition or clipboard.
        if not self.font or not self.note or self.note.demo or self.u.GetFocus() == hwnd:
            return
        own = not dc
        dc = dc or self.u.GetDC(hwnd)
        if not dc:
            return
        g, u = graphics()
        old = g.SelectObject(dc, self.font)
        bk = g.SetBkMode(dc, 1)
        ink = g.SetTextColor(dc, color(FAINT))
        try:
            rect = W.RECT(round(2 * self.scale), 0, round(self.boxes.editor[2] * self.scale), self.edit_line)
            u.DrawTextW(dc, self.panel.view.language("回复…"), -1, C.byref(rect), 0x824)
        finally:
            g.SetTextColor(dc, ink)
            g.SetBkMode(dc, bk)
            g.SelectObject(dc, old)
            if own:
                self.u.ReleaseDC(hwnd, dc)

    def arrange_editor(self, force=False):
        # While choosing a word, let the control scroll its preedit in place.
        # Resizing can strand the candidate list one line above the caret.
        if not self.editor or self.reflowing or (self.composing and not force):
            return
        self.reflowing = True
        try:
            # Keep the textarea a single line at rest. Width changes can rewrap
            # drafts, so obtain the actual row count from EDIT after moving it.
            if force:
                self.u.MoveWindow(self.editor, *(round(v * self.scale) for v in self.boxes.editor), False)
            count = self.u.SendMessageW(self.editor, 0xBA, 0, 0)
            limit = 4
            if self.boxes.height < 414:
                limit = 2 if self.images else 3
            rows = min(max(1, count), limit)
            resized = rows != self.edit_rows
            if resized:
                mark = self.document.reading_position()
                self.edit_rows = rows
                self.u.MoveWindow(self.editor, *(round(v * self.scale) for v in self.boxes.editor), False)
                self.move_reader()
                self.document.restore_position(mark)
                self.redraw()
            show = count > limit
            if show != self.editor_scroll:
                self.editor_scroll = show
                if not self.rich_editor:
                    self.u.ShowScrollBar(self.editor, 1, show)
            if resized or force:
                if not self.composing:
                    self.u.SendMessageW(self.editor, 0xB7, 0, 0)  # EM_SCROLLCARET
                # Repaint once at the final size. Otherwise a copy of the old
                # last line can stay visible until the next idle WM_PAINT.
                self.u.InvalidateRect(self.editor, None, True)
                self.u.UpdateWindow(self.editor)
        finally:
            self.reflowing = False

    def defer_editor(self):
        # EN_CHANGE can fire inside composition or painting. Move child windows
        # only after the native control has finished updating its text and caret.
        if self.editor and not self.layout_pending:
            self.layout_pending = bool(self.u.PostMessageW(self.editor, nativeinput.REFLOW, 0, 0))

    def update_editor_scroll(self):
        self.arrange_editor()
        self.update_jump()

    def update_jump(self):
        # A new reply may add a button beside the draft. Reserve its width
        # after WM_IME_ENDCOMPOSITION so live pinyin stays under its candidates.
        if self.composing or self.reflowing or not self.document or not self.editor:
            return
        pos, limit = self.document.scroll_info()
        jump = ("end" if pos < limit * .52 else "top") if limit > 1 else ""
        retry = self.note and not self.note.demo and (self.pending or (not self.view and not self.busy))
        side = 62 if retry else 60 if jump else 0
        if (jump, side) != (self.jump, self.side):
            resize = side != self.side
            self.jump, self.side = jump, side
            if resize:
                self.arrange_editor(force=True)
            self.redraw()

    def field_color(self, dc, child):
        g = graphics()[0]
        bg = color(FIELD if self.editor == child else PAPER)
        g.SetTextColor(dc, color(ICE))
        g.SetBkColor(dc, bg)
        g.SetDCBrushColor(dc, bg)
        return g.GetStockObject(18)

    def resize_reader(self):
        mark = self.document.reading_position()
        self.move_reader()
        self.arrange_editor(force=True)
        self.document.restore_position(mark)
        self.update_jump()

    def move_reader(self):
        box = self.boxes.reader
        self.u.MoveWindow(self.reader, *(round(v * self.scale) for v in box), True)
        self.document.rewrap()

    def set_text(self, text, refs=(), styles=None):
        self.content, self.source_refs, self.source_styles = text, refs, styles
        self._display()

    def _display(self):
        tr = self.panel.view.language
        if self.note and self.note.demo:
            intro = "你\n" + tr("请比较两版封面。") + "\n\n"
            self.content, self.source_refs, self.source_styles = typography.orb(
                intro + "Codex\n" + tr(self.note.text), [],
                [(0, True), (typography.units(intro), True)])
        text, refs, styles = typography.localize_labels(
            self.content, self.source_refs, self.source_styles, tr)
        if text in ("正在等待入队结果…", "暂无公开回复，可以在下方输入消息。"):
            text = tr(text)
        self.document.display(windows_text(text), refs, styles)
        self.update_jump()

    def remember(self):
        if self.document and self.view and self.note and not self.note.demo and self.content:
            key = self.note.tid
            positions = self.bookmarks.setdefault(key, {})
            positions[self.expanded_context] = (
                self.view.get("turn"), hash(self.content), self.document.reading_position())

    def show_reply(self, context=False):
        view = self.view
        self.expanded_context = context
        data = None if context else view.get("reading")
        if not data:
            data = view["content"], view.get("refs", ()), view.get("styles")
        self.set_text(*data)
        mark = self.bookmarks.get(self.note.tid, {}).get(context)
        if mark and mark[:2] == (view.get("turn"), hash(self.content)):
            self.document.restore_position(mark[2])
        self.update_jump()

    def relabel(self):
        if self.document and self.content:
            mark = self.document.reading_position()
            self._display()
            self.document.restore_position(mark)

    def acknowledge(self):
        """Consume a receipt once, after drawing the open result in the foreground."""
        if (self.view and self.view.get("receipt") and self.note and not self.note.demo
                and self.note.owner == self.panel.view.owner and self.reader
                and not self.pending and not self.busy and self.u.GetForegroundWindow() == self.hwnd
                and self.u.IsWindowVisible(self.reader) and not self.u.IsIconic(self.hwnd)):
            self.panel._submit("seen", tid=self.note.tid, receipt=self.view.pop("receipt"))

    def open_ref(self, ref):
        if self.note and not self.note.demo and self.view and not self.opening:
            # Opening the target must not hold up typing, sending or switching.
            self.opening = self.view
            self.work("link", ref)

    def body(self):
        if not self.editor:
            return ""
        buf = C.create_unicode_buffer(self.u.GetWindowTextLengthW(self.editor) + 1)
        self.u.GetWindowTextW(self.editor, buf, len(buf))
        return buf.value.replace("\r\n", "\n").replace("\r", "\n")

    def work(self, operation, *args):
        note, token, engine = self.note, self.token, self.panel.engine
        if operation == "send":
            self.sending[note.tid] = token

        def run():
            result, error = None, ""
            try:
                if operation == "view":
                    result = engine.quick_view(note)
                elif operation == "native":
                    result = engine.switch_thread(note.owner, note.tid)
                elif operation == "link":
                    result = engine.quick_follow(note, *args)
                elif operation == "send":
                    result = engine.quick_send(note, *args)
            except Invalid as exc:
                error = str(exc)
            except Exception:
                error = ("入队未确认，请先查看原会话。" if operation == "send"
                         else "对话暂时不可用，请刷新。")
            tray.post_notice("result", (token, note, operation, result, error))

        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        if self.busy or not self.note or self.note.demo:
            return
        if self.pending:
            self.note, self.pending = self.pending, None
        self.remember()
        self.view = None
        self.busy = "view"
        self.hint = "正在读取最近一轮…"
        self.work("view")
        self.redraw()

    def incoming(self, note):
        """Never replace a reply in progress, even when the same thread updates."""
        if not self.note or note.demo or self.note.tid != note.tid:
            return
        self.pending = note
        if (not self.busy and not self.composing and not self.body().strip() and not self.images
                and not self.expanded_context and not self.jump):
            self.refresh()
        elif self.busy != "send":
            self.hint = "有新消息，点「查看更新」后继续回复。"
            self.update_jump()
            self.redraw()

    def finish(self, token, note, operation, result, error):
        if operation == "send":
            if self.sending.get(note.tid) != token:
                return
            self.sending.pop(note.tid)
            ok = not error and result.startswith("已入队")
            hint = "已入队，等待 Codex 处理。" if ok else error or result
            if not self.note or self.note.tid != note.tid or self.note.owner != note.owner:
                if ok and note.tid in self.drafts:
                    dispose(self.drafts.pop(note.tid)[1])
                self.results[note.tid] = hint
                self.panel.redraw()
                return
            self.busy, self.hint = "", hint
            self.u.EnableWindow(self.editor, True)
            if (self.resume_input and self.u.GetActiveWindow() == self.hwnd
                    and self.u.GetFocus() in (None, self.hwnd)):
                self.u.SetFocus(self.editor)
            self.resume_input = False
            if ok:
                body = self.body().strip()
                if self.images:
                    body += (" " if body else "") + self.panel.view.language("[{count} 张图片]", count=len(self.images))
                if self.view:
                    full = (self.view["content"], self.view.get("refs", ()), self.view.get("styles"))
                    text, refs, styles = with_queued_reply(full, body)
                    self.view.update(content=text, refs=refs, styles=styles)
                    if self.view.get("reading"):
                        self.view["reading"] = with_queued_reply(self.view["reading"], body)
                    self.show_reply(self.expanded_context)
                self.u.SetWindowTextW(self.editor, "")
                self.update_editor_scroll()
                dispose(self.images)
                self.resize_reader()
                self.document.send(0x115, 7)
            elif error or "对话已更新" in hint:
                self.view = None
            if token != self.token:
                self.results[note.tid] = hint
                self.refresh()
        elif token != self.token or not self.note:
            return
        elif operation == "link":
            opened, self.opening = self.opening, None
            if (opened is self.view and not self.busy and not self.pending
                    and (error or not self.hint.startswith("已入队"))):
                self.hint = error or result
                self.redraw()
            return
        elif operation == "view":
            if error:
                self.hint = error
            else:
                self.title = result["title"]
                self.model = result.get("model") or self.model
                self.view = result
                self.show_reply()
                self.hint = self.results.pop(note.tid, GUIDE)
                if result.get("refs") and not self.document.rich:
                    self.hint = "链接显示不可用，请从看板打开。"
            self.busy = ""
        elif operation == "native":
            self.busy = ""
            if not error:
                self.panel.enter("orb")
                return
            self.hint = error
        if self.pending and not self.busy:
            self.incoming(self.pending)
        self.update_jump()
        self.redraw()

    def add_pictures(self, blobs):
        if not self.note or self.note.demo or self.busy == "send" or not blobs:
            return
        if (len(self.images) + len(blobs) > pictures.MAX_COUNT
                or sum(i[2] for i in self.images) + sum(map(len, blobs)) > pictures.MAX_BYTES):
            raise ValueError(pictures.LIMIT)
        batch = []
        try:
            for data in blobs:
                batch.append((pictures.inline(data), thumbnails.load(data), len(data)))
        except Exception:
            for _, preview, _ in batch:
                thumbnails.dispose(preview)
            raise
        self.images.extend(batch)
        self.resize_reader()
        if not self.pending:
            self.hint = GUIDE
        self.redraw()

    def choose_pictures(self):
        token, self.busy = self.token, "pick"
        try:
            paths = nativeinput.choose(self.hwnd, self.panel.view.language)
            if token != self.token:
                return
            blobs = nativeinput.read_files(paths, len(self.images), sum(i[2] for i in self.images))
            self.add_pictures(blobs)
        except (ValueError, OSError) as exc:
            self.hint = str(exc) if isinstance(exc, ValueError) else "无法读取图片，请重新选择。"
        finally:
            if self.token == token:
                self.busy = ""
                self.u.SetFocus(self.editor)
                if self.pending:
                    self.incoming(self.pending)
                self.redraw()

    def lock_input(self):
        # Toggling EM_SETREADONLY can detach the IME for the next reply.
        self.resume_input = self.u.GetFocus() == self.editor
        self.u.EnableWindow(self.editor, False)

    def send(self):
        if not self.note or self.note.demo or self.busy or self.composing:
            return
        if self.view is None or self.pending:
            self.refresh()
            return
        body = self.body()
        if not body.strip() and not self.images:
            self.hint = "请输入回复或添加图片。"
        else:
            self.busy = "send"
            self.lock_input()
            self.hint = "发送中…"
            self.work("send", dict(self.view), body, tuple(i[0] for i in self.images))
        self.redraw()

    def actions(self):
        box = self.boxes
        w = box.width
        tr = self.panel.view.language
        yield "back", "back", (13, 10, 34, 34), "icon"
        yield "collapse", "collapse", (w - 47, 10, 34, 34), "icon"
        yield "grow", "restore" if self.panel.enlarged else "expand", (w - 83, 10, 34, 34), "icon"
        if not self.note or self.note.demo:
            return
        yield "native", tr("原会话 ↗"), (w - 159, 10, 74, 34), "link"
        if self.view and not self.pending and not self.busy and self.hint == GUIDE:
            yield "refresh", tr("刷新"), (18, 68, 98, 32), "status"
        if self.can_toggle():
            width = 172 if tr.locale == "en" else 114
            label = tr("只看回复") if self.expanded_context else tr("提问与进度")
            yield "context", label, (w - width - 22, 68, width, 32), "disclosure"
        others = sum(it.completed for it in self.panel.view.items if it.tid != self.note.tid)
        if others and w >= 400 and self.hint == GUIDE:
            yield "others", tr("其他 {n}", n=others), (126, 68, 82, 32), "link"
        for i in range(len(self.images)):
            yield "omit" + str(i), "collapse", (52 + box.step * i, box.thumbnails - 5, 17, 17), "remove"
        y = box.footer - 40
        yield "image", "image", (25, y, 34, 32), "icon"
        if self.pending or (not self.view and not self.busy):
            if self.composing and self.side != 62:
                return
            label = tr("查看更新") if self.pending else tr("重新读取")
            yield "refresh", label, (w - 117, y, 90, 32), "solid"
        else:
            if self.jump:
                label = tr("开头") if self.jump == "top" else tr("末尾")
                yield "jump", label, (w - 119, y, 55, 32), "jump"
            yield "send", "send", (w - 58, y, 32, 32), "send"

    def hit(self, x, y):
        box = self.boxes
        edge = resize_edge(box.width, box.height, x, y)
        if edge:
            return "size:" + edge
        for key, _, (left, top, width, height), _ in self.actions():
            if left <= x < left + width and top <= y < top + height:
                return key
        if (self.note and not self.note.demo and box.field <= y < box.footer
                and 18 <= x < box.width - 18):
            return "focus"
        return "drag" if 0 <= x < box.width and 0 <= y < 51 else ""

    def can_toggle(self):
        if not self.view or not self.view.get("context") or self.busy == "send":
            return False
        return not self.pending or self.boxes.width >= 500

    def click(self, key):
        if key == "focus" and self.editor:
            self.u.SetFocus(self.editor)
            return
        if key == "grow":
            self.panel.toggle_reading()
            return
        if key == "others":
            self.panel.enter("list")
            return
        if not self.note or self.busy or self.note.demo:
            return
        if key == "context" and self.view and self.view.get("context"):
            self.remember()
            self.show_reply(not self.expanded_context)
            self.redraw()
        elif key == "jump" and self.jump:
            self.document.send(0x115, 6 if self.jump == "top" else 7)
        elif key == "native":
            self.busy = "native"
            self.work("native")
        elif key == "refresh":
            if not self.pending and self.view:
                self.note = replace(self.note, kind="最近一轮", text="", turn_id="")
            self.refresh()
        elif key == "image":
            self.choose_pictures()
        elif key.startswith("omit"):
            index = int(key[4:])
            if index < len(self.images):
                thumbnails.dispose(self.images.pop(index)[1])
                self.resize_reader()
                self.u.SetFocus(self.editor)
                self.redraw()
        elif key == "send":
            self.send()

    def status(self, c, hover, box):
        tr = self.panel.view.language
        if self.document and self.document.preview:
            c.text(self.document.preview, 26, 68, box.width - 52, 32, 12, AQUA)
            return
        context = self.can_toggle()
        width = box.width - 48 - ((182 if tr.locale == "en" else 124) if context else 0)
        if self.hint and self.hint != GUIDE:
            success = self.hint.startswith(("已入队", "已请求", "已在文件夹"))
            text = tr(self.hint)
            wrap = c.measure(text, 12) > width
            c.text(text, 26, 66 if wrap else 68, width, 36 if wrap else 32,
                   11 if wrap else 12, MINT if success else FAINT if self.busy else AMBER, wrap=wrap)
            return
        state = (self.view or {}).get("status")
        if self.note.kind in (notices.PROGRESS, notices.LINK, notices.STAGE):
            text, ink = self.note.kind, AQUA
        elif self.note.kind in notices.COMPLETIONS or state == "completed":
            text, ink = "已完成", MINT
        else:
            text, _, ink = COLORS.get(state, COLORS["unknown"])
        if hover == "refresh":
            c.glyph("refresh", 26, 68, 18, 32, 13, AQUA)
            c.text(tr("刷新"), 50, 68, 88, 32, 13, AQUA)
        else:
            if text == "已完成":
                c.glyph("done", 26, 68, 18, 32, 14, ink)
            else:
                c.dot(31, 81, 6, 6, ink)
            c.text(tr(text), 50, 68, min(103, width - 26), 32, 13, ink, True)

    def draw(self, c, hover):
        if not self.note:
            return
        box = self.boxes
        w, h = box.width, box.height
        tr = self.panel.view.language
        title = tr(self.title) if self.note.demo else self.title
        model = self.model.replace("gpt-", "GPT-").replace("-astra", " Astra")
        model = tr(model) if self.note.demo else model or tr("模型未记录")
        available = w - 216
        reserve = min(135, c.measure(model, 12) + 29) if available >= 218 else 0
        tw = min(available - reserve, c.measure(title, 15, True) + 1)
        c.text(title, 50, 0, tw, 54, 15, ICE, True)
        if available - tw >= 92:
            c.box(62 + tw, 21, 1, 13, 0x3B414C)
            c.text(model, 75 + tw, 0, available - tw - 25, 54, 12, FAINT)
        self.status(c, hover, box)
        if self.note.demo:
            for key, icon, (x, y, width, height), _ in self.actions():
                c.glyph(icon, x, y, width, height, 13, ICE if hover == key else FAINT)
            c.text(tr("点右上角 × 收回悬浮球"), 16, box.field, w - 32, 48, 12, AQUA, False, 1)
            return
        for i, (url, preview, _) in enumerate(self.images):
            x, y = 18 + box.step * i, box.thumbnails
            c.box(x, y, 46, 36, FIELD, 6)
            if not thumbnails.paint(c, preview, x + 2, y + 2, 42, 32):
                c.text(url[11:url.index(";")].upper(), x, y, 46, 36, 10, ICE, True, 1)
        field_height = box.footer - box.field
        c.box(17, box.field, w - 34, field_height, 0x3A404E, 15)
        c.box(18, box.field + 1, w - 36, field_height - 2, FIELD, 14)
        if hover == "size:se":
            for i, j in ((0, 0), (1, 0), (0, 1)):
                c.dot(w - 9 - 3 * i, h - 9 - 3 * j, 1.5, 1.5, AQUA)
        preview = self.document and self.document.preview
        for key, label, (x, y, width, height), kind in self.actions():
            if kind == "status" or (preview and y == 68):
                continue
            hot = hover == key
            fg = ICE if hot else 0xADB7C9
            if kind in ("solid", "send"):
                c.box(x, y, width, height, 0x4B586C if self.busy else 0xB5D4FF if hot else 0x99BAF1, 11)
                fg = 0x1A2C45
            elif kind == "remove":
                c.dot(x, y, width, height, 0x9C3655 if hot else 0x35415E)
                fg = ICE
            elif hot:
                c.box(x, y, width, height, 0x502636 if key == "collapse" else 0x2D3543, 9)
            if kind in ("icon", "send", "remove"):
                size = 9 if kind == "remove" else 16 if key in ("image", "send") else 13
                c.glyph(label, x, y, width, height, size, fg)
            elif kind == "disclosure":
                icon = "up" if self.expanded_context else "down"
                c.glyph("history", x + 4, y, 18, height, 13, fg)
                c.text(label, x + 23, y, width - 45, height, 13, fg, False, 1)
                c.glyph(icon, x + width - 19, y, 17, height, 10, fg)
            elif kind == "jump":
                c.glyph("up" if self.jump == "top" else "down", x, y, 18, height, 11, AQUA)
                c.text(label, x + 18, y, width - 18, height, 12, AQUA, False, 1)
            else:
                c.text(label, x, y, width, height, 13, LILAC if key == "others" else fg, kind == "solid", 1)
