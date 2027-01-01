"""Windows EDIT input and file chooser, scoped to the current quick reply."""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import time

from floatpaint import bind
import pictures
import localization

ESCAPE = 0x8000 + 0x51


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
    composing = False
    last_commit = 0.0

    def editor(hwnd, msg, w, l):
        nonlocal composing, last_commit
        try:
            if msg == 0x010D:  # WM_IME_STARTCOMPOSITION
                composing = True
            elif msg == 0x010E:  # WM_IME_ENDCOMPOSITION
                composing = False
                last_commit = time.monotonic()
            elif msg == 0x0100 and w == 27 and not composing:
                # Let this callback finish before the parent releases its child controls.
                card.u.PostMessageW(card.hwnd, ESCAPE, 0, 0)
                return 0
            elif msg == 0x20A and not card.editor_scroll:
                return card.document.send(msg, w, l)
            elif msg == 0x0100 and w == 0x74 and not composing:  # F5
                card.click("refresh")
                return 0
            elif (msg == 0x100 and not composing and not _pressed(u, 0x10)
                  and w in (33, 34, 35, 36) and not card.u.GetWindowTextLengthW(hwnd)):
                card.document.send(0x115, {33: 2, 34: 3, 35: 7, 36: 6}[w])
                return 0
            elif msg == 0x0100 and w == 13:  # WM_KEYDOWN / VK_RETURN
                if not composing and not _pressed(u, 0x10):
                    if (not (l & (1 << 30)) and not _pressed(u, 0x11)
                            and time.monotonic() - last_commit >= .065):
                        card.send()
                    return 0
            elif msg == 0x0102 and w in (10, 13) and not _pressed(u, 0x10):
                return 0  # TranslateMessage also posts WM_CHAR.
            elif msg == 0x0302 or (msg == 0x0102 and w == 22):  # Menu / Ctrl+V
                if card.busy == "send":
                    return 0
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

    def placeholder(hwnd, msg, w, l):
        if msg == 0x0C:  # Multiline EDIT omits EN_CHANGE for WM_SETTEXT.
            card.update_editor_scroll()
        if msg in (0x0F, 0x317, 0x318) and not composing and not card.u.GetWindowTextLengthW(hwnd):
            card.draw_placeholder(hwnd, w)

    return subclass(card.editor, editor, placeholder)
