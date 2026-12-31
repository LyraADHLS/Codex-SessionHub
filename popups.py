"""In-place conversation editor for the single Codex SessionHub orb HWND."""
import ctypes as C
from ctypes import wintypes as W
import threading
import uuid

from engine import Invalid
import nativeinput
import nativereader
import pictures
import thumbnails
from floatpaint import AQUA, FAINT, ICE, MINT, NIGHT, LILAC, bind, color, graphics
from switcher import resize_edge
import tray
import typography

PAPER, FIELD = 0x111B2E, 0x19253C
GUIDE = "Enter 发送   ·   Shift + Enter 换行"


class ChatBoxes:
    """Use the same logical coordinates for drawing, child HWNDs and clicks."""

    def __init__(self, width, height, images, scale=1, edit_line=0):
        self.width, self.height = width, height
        self.footer = height - 46
        self.field = self.footer - 68
        self.toolbar = self.field - 32
        self.thumbnails = self.toolbar - 44
        # End a long response on whole rows. A fractional Windows scale can
        # make the natural paragraph height differ by one or two pixels.
        room = self.toolbar - 54 - (46 if images else 0)
        line = max(1, round(round(15 * scale) * nativereader.LEADING))
        visible = max(1, round((room - 12) * scale) // line) * line / scale
        self.reader = (24, 54 + (room - visible) / 2, width - 48, visible)
        edit = 2 * edit_line / scale if edit_line else 44
        self.editor = (24, self.field + (60 - edit) / 2, width - 48, edit)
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
    bind(user.GetForegroundWindow, W.HWND)
    bind(user.IsWindowVisible, W.BOOL, W.HWND)
    bind(user.IsIconic, W.BOOL, W.HWND)
    bind(user.SetWindowTextW, W.BOOL, W.HWND, W.LPCWSTR)
    bind(user.GetWindowTextLengthW, C.c_int, W.HWND)
    bind(user.GetWindowTextW, C.c_int, W.HWND, W.LPWSTR, C.c_int)
    bind(user.MoveWindow, W.BOOL, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.BOOL)
    bind(user.ShowScrollBar, W.BOOL, W.HWND, C.c_int, W.BOOL)
    nativereader.setup(user)


def windows_text(text):
    return text.replace("\0", "").replace("\r\n", "\n").replace("\n", "\r\n")


def dispose(images):
    for _, preview, _ in images:
        thumbnails.dispose(preview)
    images.clear()


class Conversation:
    """Own only child controls. Folded drafts are in memory, scoped to the account."""

    def __init__(self, panel):
        self.panel = panel
        self.reader = self.editor = self.font = self.input_proc = None
        self.font_scale = None
        self.edit_line = 0
        self.editor_scroll = False
        self.document = self.opening = None
        self.note = self.view = self.pending = self.token = None
        self.busy = self.hint = self.title = self.model = ""
        self.images, self.drafts, self.sending, self.results = [], {}, {}, {}
        self.content = ""
        self.source_refs, self.source_styles = (), None
        self.previous_window = None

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
        return ChatBoxes(frame.width, frame.height, bool(self.images), self.scale, self.edit_line)

    def redraw(self):
        self.panel.frame_key = None
        self.panel.redraw()

    def clear(self, keep=lambda tid: False):
        if self.note and not keep(self.note.tid):
            self.panel.enter("orb")
        for tid in list(self.drafts):
            if not keep(tid):
                dispose(self.drafts.pop(tid)[1])
        for mapping in (self.sending, self.results):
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
            self.u.SendMessageW(self.editor, 0xCF, 1, 0)
            self.hint = "正在发送…"
            self.set_text("正在等待入队结果…")
        elif note.demo:
            self._display()
            self.u.SendMessageW(self.editor, 0xCF, 1, 0)
            self.hint = "这是模拟消息，不会发送。"
        else:
            self.refresh()
        self.redraw()

    def detach(self, save=True):
        if not self.note:
            return
        text = self.body()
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
        if self.font:
            self.panel.g.DeleteObject(self.font)
        self.reader = self.editor = self.font = self.input_proc = None
        self.font_scale = None
        self.edit_line = 0
        self.editor_scroll = False
        self.document = self.opening = None
        self.view = self.note = self.pending = self.token = None
        self.content = self.title = self.model = self.busy = self.hint = ""
        self.source_refs, self.source_styles = (), None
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
            common = 0x40000000 | 0x0004 | 0x0040
            self.document = nativereader.Reader(self, common | 0x00200000 | 0x0800, PAPER)
            self.reader = self.document.hwnd
            self.editor = u.CreateWindowExW(0, "EDIT", "", common | 0x1000 | 0x10000,
                                            0, 0, 1, 1, self.hwnd, None, self.panel.module, None)
            if not self.reader or not self.editor:
                raise OSError("无法创建回复框")
            u.SendMessageW(self.editor, 0xC5, 6000, 0)
            self.input_proc = nativeinput.attach(self)
            for child in (self.reader, self.editor):
                theme_control(child)
        font = self.font
        new_font = self.font_scale != self.scale
        if new_font:
            self.font_scale = self.scale
            self.font = graphics()[0].CreateFontW(-round(15 * self.scale), 0, 0, 0, 400,
                                                 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            for child in (self.reader, self.editor):
                u.SendMessageW(child, 0x30, self.font, 1)
            self.edit_line = self.line_height()
        self.resize_reader()
        if new_font and font and self.content:
            self._display()
        u.MoveWindow(self.editor, *(round(v * self.scale) for v in self.boxes.editor), True)
        self.update_editor_scroll()
        if first:
            for child in (self.reader, self.editor):
                u.ShowWindow(child, 4)
        else:
            self.document.restore_position(mark)
        if new_font and font:
            self.panel.g.DeleteObject(font)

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

    def update_editor_scroll(self):
        if self.editor:
            show = self.u.SendMessageW(self.editor, 0xBA, 0, 0) > 2  # EM_GETLINECOUNT
            if show != self.editor_scroll:
                self.editor_scroll = show
                self.u.ShowScrollBar(self.editor, 1, show)

    def field_color(self, dc, child):
        g = graphics()[0]
        bg = color(FIELD if self.editor == child else PAPER)
        g.SetTextColor(dc, color(ICE))
        g.SetBkColor(dc, bg)
        g.SetDCBrushColor(dc, bg)
        return g.GetStockObject(18)

    def resize_reader(self):
        box = self.boxes.reader
        self.u.MoveWindow(self.reader, *(round(v * self.scale) for v in box), True)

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
        return buf.value.replace("\r\n", "\n")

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
        if not self.busy and not self.body().strip() and not self.images:
            self.refresh()
        elif self.busy != "send":
            self.hint = "有新消息，点「查看更新」后继续回复。"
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
            self.u.SendMessageW(self.editor, 0xCF, 0, 0)
            if ok:
                body = self.body().strip()
                if self.images:
                    body += (" " if body else "") + self.panel.view.language("[{count} 张图片]", count=len(self.images))
                label = "你 · 已入队"
                start = typography.units(self.content) + 1
                runs, paragraphs = self.source_styles or ([], [])
                styles = (runs + [(start, start + typography.units(label), "user")],
                          paragraphs + [(start, 14, 0, 0, (), "user")])
                self.set_text(self.content + "\n" + label + "\n" + body,
                              self.source_refs, styles)
                self.u.SetWindowTextW(self.editor, "")
                self.update_editor_scroll()
                dispose(self.images)
                self.resize_reader()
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
            self.busy = ""
            if error:
                self.hint = error
            else:
                self.title = result["title"]
                self.model = result.get("model") or self.model
                self.set_text(result["content"], result.get("refs", ()), result.get("styles"))
                self.view = result
                self.hint = self.results.pop(note.tid, GUIDE)
                if result.get("refs") and not self.document.rich:
                    self.hint = "链接显示不可用，请从看板打开。"
        elif operation == "native":
            self.busy = ""
            if not error:
                self.panel.enter("orb")
                return
            self.hint = error
        if self.pending and not self.busy:
            self.incoming(self.pending)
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
        self.u.SendMessageW(self.reader, 0x115, 7, 0)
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

    def send(self):
        if not self.note or self.note.demo or self.busy:
            return
        if self.view is None or self.pending:
            self.refresh()
            return
        body = self.body()
        if not body.strip() and not self.images:
            self.hint = "请输入回复或添加图片。"
        else:
            self.busy = "send"
            self.u.SendMessageW(self.editor, 0x00CF, 1, 0)  # EM_SETREADONLY
            self.hint = "发送中…"
            self.work("send", dict(self.view), body, tuple(i[0] for i in self.images))
        self.redraw()

    def actions(self):
        box = self.boxes
        w = box.width
        yield "back", "‹", (7, 7, 30, 35), "icon"
        yield "collapse", "×", (w - 42, 7, 30, 35), "icon"
        if not self.note or self.note.demo:
            return
        yield "native", "原会话 ↗", (11, box.toolbar + 2, 76, 28), "link"
        others = sum(it.completed for it in self.panel.view.items if it.tid != self.note.tid)
        if others:
            yield "others", self.panel.view.language("其他对话待看 {count} 项 ›", count=others), (90, box.toolbar + 2, w - 180, 28), "link"
        if self.view and not self.pending:
            yield "refresh", "刷新", (w - 79, box.toolbar + 2, 66, 28), "link"
        for i in range(len(self.images)):
            yield "omit" + str(i), "×", (52 + box.step * i, box.thumbnails - 5, 17, 17), "remove"
        yield "image", "＋ 图片", (14, box.footer, 74, 32), "subtle"
        send_box = (w - 105, box.footer, 85, 32)
        if self.pending or (not self.view and not self.busy):
            yield "refresh", "查看更新" if self.pending else "重新读取", send_box, "solid"
        else:
            yield "send", "发送中…" if self.busy == "send" else "发送", send_box, "solid"

    def hit(self, x, y):
        box = self.boxes
        edge = resize_edge(box.width, box.height, x, y)
        if edge:
            return "size:" + edge
        for key, _, (left, top, width, height), _ in self.actions():
            if left <= x < left + width and top <= y < top + height:
                return key
        return "drag" if 0 <= x < box.width and 0 <= y < 51 else ""

    def click(self, key):
        if key == "others":
            self.panel.enter("list")
            return
        if not self.note or self.busy or self.note.demo:
            return
        if key == "native":
            self.busy = "native"
            self.work("native")
        elif key == "refresh":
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

    def draw(self, c, hover):
        if not self.note:
            return
        box = self.boxes
        w, h = box.width, box.height
        tr = self.panel.view.language
        model = self.model.replace("gpt-", "GPT-").replace("-astra", " Astra")
        c.text(tr(self.title) if self.note.demo else self.title, 44, 4, w - 96, 24, 15, ICE, True)
        c.text(tr(model) if self.note.demo else model or tr("模型未记录"), 44, 27, w - 96, 19, 11, FAINT)
        c.box(12, 54, w - 24, box.toolbar - 54, PAPER, 10)
        for i, (url, preview, _) in enumerate(self.images):
            x, y = 18 + box.step * i, box.thumbnails
            c.box(x, y, 46, 36, FIELD, 6)
            if not thumbnails.paint(c, preview, x + 2, y + 2, 42, 32):
                c.text(url[11:url.index(";")].upper(), x, y, 46, 36, 10, ICE, True, 1)
        c.box(12, box.field, w - 24, 60, 0x415884, 9)
        c.box(13, box.field + 1, w - 26, 58, FIELD, 8)
        preview = self.document.preview if self.document else ""
        flag = self.hint.startswith(("已入队", "已请求", "已在文件夹"))
        fg = MINT if flag else FAINT if self.hint == GUIDE or self.busy else 0xFFD19E
        if preview:
            c.text(preview, 16, box.toolbar, w - 32, 32, 12, AQUA)
        if self.note.demo:
            c.text(tr("点右上角 × 收回悬浮球"), 16, box.footer, w - 32, 32, 12, AQUA, False, 1)
        else:
            hint = self.hint
            if self.hint == GUIDE:
                hint = "Enter 发送" if w < 388 else GUIDE
                if self.images:
                    hint = tr("已选 {count} / 6 张图片", count=len(self.images))
            hint = tr(hint)
            wrap = len(hint) * 5.7 > w - 205 and self.hint != GUIDE
            c.text(hint, 92, box.footer + int(wrap), w - 201, 32, 11, fg, False, 1, wrap=wrap)
        grip = AQUA if hover == "size:se" else 0x667EA6
        for i, j in ((0, 0), (1, 0), (0, 1), (2, 0), (1, 1), (0, 2)):
            c.dot(w - 9 - 3 * i, h - 9 - 3 * j, 1.5, 1.5, grip)
        for key, label, (x, y, width, height), kind in self.actions():
            if preview and kind == "link":
                continue
            hot = hover == key
            fg = ICE if kind == "icon" else AQUA
            if key == "others":
                fg = LILAC
            if kind == "solid":
                c.box(x, y, width, height, 0x415878 if self.busy else 0xBCEDFF if hot else AQUA, 8)
                fg = NIGHT
            elif kind == "remove":
                c.dot(x, y, width, height, 0x9C3655 if hot else 0x35415E)
                fg = ICE
            elif hot or kind == "subtle":
                c.box(x, y, width, height, 0x273858 if hot else FIELD, 8)
            c.text(tr(label), x, y - int(kind == "icon"), width, height,
                   19 if kind == "icon" else 12, fg, kind == "solid", 1)
