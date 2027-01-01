"""Native Windows text input and file chooser, scoped to the current quick reply."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import time

from floatpaint import bind
import pictures
import localization

ESCAPE = 0x8000 + 0x51
REFLOW = 0x8000 + 0x52


class _GuiThread(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("active", W.HWND),
                ("focus", W.HWND), ("capture", W.HWND), ("menu", W.HWND),
                ("move", W.HWND), ("caret", W.HWND), ("rect", W.RECT)]


def setup(user):
    bind(user.GetFocus, W.HWND)
    bind(user.GetWindowThreadProcessId, W.DWORD, W.HWND, C.POINTER(W.DWORD))
    bind(user.GetGUIThreadInfo, W.BOOL, W.DWORD, C.POINTER(_GuiThread))
    bind(user.CreateCaret, W.BOOL, W.HWND, W.HBITMAP, C.c_int, C.c_int)
    bind(user.SetCaretPos, W.BOOL, C.c_int, C.c_int)
    bind(user.ShowCaret, W.BOOL, W.HWND)


def start_text_services():
    # Rich Edit uses COM for font fallback and input services. Keep the
    # apartment alive until both controls have finished WM_NCDESTROY.
    ole = C.WinDLL("ole32.dll", winmode=0x800)
    bind(ole.CoInitializeEx, W.LONG, W.LPVOID, W.DWORD)
    bind(ole.CoUninitialize, None)
    if ole.CoInitializeEx(None, 0x2 | 0x4) >= 0:  # STA, disable OLE1 DDE
        return ole
    return None  # Never uninitialize a different apartment owned by the host.


def create(card, style, background):
    """Use the system's inline IME and shaping, with a plain text draft only."""
    u = card.u
    args = ("", style, 0, 0, 1, 1, card.hwnd, None, card.panel.module, None)
    if card.document.rich:  # Reader already loaded the system Msftedit.dll.
        hwnd = u.CreateWindowExW(0, "RICHEDIT50W", *args)
        if hwnd:
            send = u.SendMessageW
            if send(hwnd, 0x400 + 89, 1, 0) == 0:  # EM_SETTEXTMODE / TM_PLAINTEXT
                send(hwnd, 0x400 + 53, 0, 6000)  # EM_EXLIMITTEXT
                send(hwnd, 0x400 + 67, 0, background)
                send(hwnd, 0x400 + 69, 0, 1)  # ENM_CHANGE
                send(hwnd, 0x400 + 91, 0, 0)  # no URL formatting in drafts
                # Avoid keyboard/size switches. Keep font fallback for emoji.
                options = send(hwnd, 0x400 + 121, 0, 0)
                send(hwnd, 0x400 + 120, 0, (options & ~0x91) | 0x02)
                send(hwnd, 0x400 + 204, 0x20000000, 0x20000000)  # SES_NOEALINEHEIGHTADJUST
                return hwnd, True
            u.DestroyWindow(hwnd)
    hwnd = u.CreateWindowExW(0, "EDIT", *args)
    if hwnd:
        u.SendMessageW(hwnd, 0xC5, 6000, 0)
    return hwnd, False


def fit_caret(card):
    """Keep the native insertion point and blink rate. Only widen thin carets."""
    u, hwnd = card.u, card.editor
    if not hwnd or u.GetFocus() != hwnd:
        return
    info = _GuiThread(size=C.sizeof(_GuiThread))
    thread = u.GetWindowThreadProcessId(hwnd, None)
    if (not thread or not u.GetGUIThreadInfo(thread, C.byref(info))
            or info.caret != hwnd or not info.flags & 1):
        return
    rect = info.rect
    width, height = max(2, round(2 * card.scale)), rect.bottom - rect.top
    if rect.right - rect.left >= width or height <= 0 or rect.bottom <= 0:
        return
    selection = u.SendMessageW(hwnd, 0xB0, 0, 0)  # EM_GETSEL, at most 6000 units
    if (selection & 0xffff) == (selection >> 16) and u.CreateCaret(hwnd, None, width, height):
        u.SetCaretPos(rect.left, rect.top)
        u.ShowCaret(hwnd)


class _OpenFile(C.Structure):
    _fields_ = [
        ("lStructSize", W.DWORD), ("hwndOwner", W.HWND), ("hInstance", W.HINSTANCE),
        ("lpstrFilter", W.LPCWSTR), ("lpstrCustomFilter", W.LPWSTR),
        ("nMaxCustFilter", W.DWORD), ("nFilterIndex", W.DWORD),
        ("lpstrFile", W.LPWSTR), ("nMaxFile", W.DWORD), ("lpstrFileTitle", W.LPWSTR),
        ("nMaxFileTitle", W.DWORD), ("lpstrInitialDir", W.LPCWSTR),
        ("lpstrTitle", W.LPCWSTR), ("Flags", W.DWORD), ("nFileOffset", W.WORD),
        ("nFileExtension", W.WORD), ("lpstrDefExt", W.LPCWSTR), ("lCustData", W.LPARAM),
        ("lpfnHook", C.c_void_p), ("lpTemplateName", W.LPCWSTR), ("pvReserved", C.c_void_p),
        ("dwReserved", W.DWORD), ("FlagsEx", W.DWORD)]


def choose(hwnd, tr=localization.DEFAULT):
    dialog = C.WinDLL("comdlg32")
    bind(dialog.GetOpenFileNameW, W.BOOL, C.POINTER(_OpenFile))
    buf = C.create_unicode_buffer(32768)
    params = _OpenFile(lStructSize=C.sizeof(_OpenFile), hwndOwner=hwnd,
                       lpstrTitle=tr("添加图片"), lpstrFilter=tr("图片") + "\0*.png;*.jpg;*.jpeg;*.webp\0\0",
                       lpstrFile=C.cast(buf, W.LPWSTR), nMaxFile=len(buf), nFilterIndex=1,
                       Flags=0x80000 | 0x1000 | 0x800 | 0x200 | 0x8 | 0x4)
    if not dialog.GetOpenFileNameW(C.byref(params)):
        if dialog.CommDlgExtendedError():
            raise ValueError("无法打开选图窗口，请重试。")
        return []
    parts = buf[:].split("\0\0", 1)[0].split("\0")
    base = Path(parts[0])
    return [base / name for name in parts[1:]] if len(parts) > 1 else [base]


def read_files(paths, count, size):
    if count + len(paths) > pictures.MAX_COUNT:
        raise ValueError(pictures.LIMIT)
    blobs = []
    for path in paths:
        with path.open("rb") as fp:
            data = fp.read(pictures.MAX_BYTES - size + 1)
        size += len(data)
        if size > pictures.MAX_BYTES:
            raise ValueError(pictures.LIMIT)
        blobs.append(data)
    return blobs


def pasted_image(hwnd):
    """Only called by a paste in our own EDIT. Leave ordinary text to Windows."""
    u, kernel = C.WinDLL("user32"), C.WinDLL("kernel32")
    bind(u.RegisterClipboardFormatW, W.UINT, W.LPCWSTR)
    bind(u.IsClipboardFormatAvailable, W.BOOL, W.UINT)
    bind(u.OpenClipboard, W.BOOL, W.HWND)
    bind(u.GetClipboardData, W.HANDLE, W.UINT)
    bind(kernel.GlobalLock, C.c_void_p, W.HANDLE)
    bind(kernel.GlobalUnlock, W.BOOL, W.HANDLE)
    bind(kernel.GlobalSize, C.c_size_t, W.HANDLE)
    png = u.RegisterClipboardFormatW("PNG")
    formats = [i for i in (png, 8, 17) if i and u.IsClipboardFormatAvailable(i)]
    if not formats:
        return None
    if not u.OpenClipboard(hwnd):
        raise ValueError("剪贴板正忙，请再粘贴一次。")
    try:
        for fmt in formats:
            handle = u.GetClipboardData(fmt)
            size = kernel.GlobalSize(handle) if handle else 0
            if not size:
                continue
            if size > (pictures.MAX_BYTES + 1024 if fmt == png else 128_001_024):
                raise ValueError(pictures.LIMIT)
            ptr = kernel.GlobalLock(handle)
            if not ptr:
                continue
            try:
                data = C.string_at(ptr, size)
            finally:
                kernel.GlobalUnlock(handle)
            if fmt == png:
                # HGLOBAL capacity can include a few alignment bytes.
                end = data.rfind(b"IEND\xaeB\x60\x82")
                if data.startswith(pictures.PNG) and end > 0:
                    return data[:end + 8]
                continue
            break
        else:
            raise ValueError("无法读取剪贴板里的图片。")
    finally:
        u.CloseClipboard()
    return pictures.dib_png(data)


def _pressed(user, code):
    return user.GetKeyState(code) < 0


def wheel(user, delta, w):
    """Return leftover trackpad motion and a scroll command for this control."""
    delta -= C.c_short(w >> 16).value
    steps = int(delta / 120)
    if not steps:
        return delta, None
    delta -= steps * 120
    lines = W.UINT(3)
    user.SystemParametersInfoW(0x68, 0, C.byref(lines), 0)
    if lines.value == 0xFFFFFFFF:
        return delta, (0x115, 3 if steps > 0 else 2, 0)
    if lines.value:
        return delta, (0xB6, 0, steps * min(100, lines.value))
    return delta, None


def subclass(control, handle, after=None):
    """Keep the returned callback alive until the child receives WM_NCDESTROY."""
    common = C.WinDLL("comctl32")
    result, number = C.c_ssize_t, C.c_size_t
    msg_args = (W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    proc = C.WINFUNCTYPE(result, *msg_args, number, number)
    bind(common.SetWindowSubclass, W.BOOL, W.HWND, proc, number, number)
    bind(common.RemoveWindowSubclass, W.BOOL, W.HWND, proc, number)
    bind(common.DefSubclassProc, result, *msg_args)

    @proc
    def dispatch(hwnd, msg, w, l, subclass_id, ref):
        if msg == 0x0082:
            common.RemoveWindowSubclass(hwnd, dispatch, subclass_id)
        else:
            result = handle(hwnd, msg, w, l)
            if result is not None:
                return result
        result = common.DefSubclassProc(hwnd, msg, w, l)
        if after and msg != 0x0082:
            after(hwnd, msg, w, l)
        return result

    if not common.SetWindowSubclass(control, dispatch, 1, 0):
        raise OSError("无法连接对话控件。")
    return dispatch


def attach(card):
    """Handle only this reply control. No global keyboard or clipboard listener."""
    u = C.WinDLL("user32")
    bind(u.GetKeyState, C.c_short, C.c_int)
    last_commit = 0.0
    wheel_delta = 0

    def editor(hwnd, msg, w, l):
        nonlocal last_commit, wheel_delta
        try:
            # Ignore keystrokes already in the queue when the field was disabled.
            if card.busy == "send" and msg in (0x100, 0x102, 0x286, 0x302):
                return 0
            if msg == REFLOW:
                card.layout_pending = False
                if hwnd == card.editor:
                    card.update_editor_scroll()
                    fit_caret(card)
                return 0
            if msg == 0x010D:  # WM_IME_STARTCOMPOSITION
                card.composing = True
            elif msg == 0x010E:  # WM_IME_ENDCOMPOSITION
                card.composing = False
                last_commit = time.monotonic()
            elif msg == 0x0100 and w == 27 and not card.composing:
                # Let this callback finish before the parent releases its child controls.
                card.u.PostMessageW(card.hwnd, ESCAPE, 0, 0)
                return 0
            elif msg == 0x20A:
                if not card.editor_scroll:
                    wheel_delta = 0
                    return card.document.send(msg, w, l)
                if not w & 0x0C:
                    wheel_delta, command = wheel(card.u, wheel_delta, w)
                    if command:
                        card.u.SendMessageW(hwnd, *command)
                return 0
            elif msg == 0x0100 and w == 0x74 and not card.composing:  # F5
                card.click("refresh")
                return 0
            elif (msg == 0x100 and not card.composing and not _pressed(u, 0x10)
                  and w in (33, 34, 35, 36) and not card.u.GetWindowTextLengthW(hwnd)):
                card.document.send(0x115, {33: 2, 34: 3, 35: 7, 36: 6}[w])
                return 0
            elif msg == 0x0100 and w == 13:  # WM_KEYDOWN / VK_RETURN
                if card.composing:
                    return 0
                if not _pressed(u, 0x10):
                    if (not (l & (1 << 30)) and not _pressed(u, 0x11)
                            and time.monotonic() - last_commit >= .065):
                        card.send()
                    return 0
            elif msg == 0x0102 and w in (10, 13) and (card.composing or not _pressed(u, 0x10)):
                return 0  # TranslateMessage also posts WM_CHAR.
            elif (msg == 0x100 and card.rich_editor and
                  ((w == 0x56 and _pressed(u, 0x11) and not _pressed(u, 0x12))
                   or (w == 0x2D and _pressed(u, 0x10)))):
                # Rich Edit pastes on keydown, before the translated Ctrl+V
                # character arrives. Route both shortcuts through WM_PASTE once.
                return card.u.SendMessageW(hwnd, 0x0302, 0, 0)
            elif msg == 0x102 and w == 22 and card.rich_editor:
                return 0
            elif msg == 0x0302 or (msg == 0x0102 and w == 22):  # Menu / classic EDIT
                blob = pasted_image(hwnd)
                if blob is not None:
                    card.add_pictures([blob])
                    return 0
        except (ValueError, OSError) as exc:
            card.hint = str(exc) if isinstance(exc, ValueError) else "无法读取图片，请重试。"
            card.redraw()
            return 0
        except Exception:
            card.hint = "输入未完成，请重试。"
            card.redraw()
            return 0

    def after(hwnd, msg, w, l):
        if msg == 0x0C:  # Multiline EDIT omits EN_CHANGE for WM_SETTEXT.
            card.update_editor_scroll()
        if msg in (7, 8, 0x010D, 0x010E, 0x010F):  # focus or IME composition
            card.u.InvalidateRect(hwnd, None, True)
        if msg in (5, 7, 0x0C, 0xB1, 0x100, 0x102, 0x10D, 0x10E, 0x10F, 0x202):
            card.defer_editor()
        if msg in (0x0F, 0x317, 0x318) and not card.composing and not card.u.GetWindowTextLengthW(hwnd):
            card.draw_placeholder(hwnd, w)
        if msg == 0x0F:  # Rich Edit recreates the caret while painting after a resize.
            fit_caret(card)

    return subclass(card.editor, editor, after)
