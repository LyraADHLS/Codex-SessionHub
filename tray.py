"""Windows notification-area host for Codex SessionHub. No extra packages needed."""

import ctypes as C
import logging
import os
import threading
from collections import deque
from ctypes import wintypes as W

import keymap
import localization


_lock = threading.Lock()
_change_lock = threading.Lock()
_current = None

_TRAY = 0x8001
_EXIT = 0x8002
_BIND = 0x8003
_FLOAT = 0x8004
_SHOW = 0x8006
_NOTICE = 0x8007
_CLASS = "CodexSessionHub.Tray.1"
_WM_HOTKEY = 0x0312
_NOREPEAT = 0x4000
_WM_TIMER = 0x0113
_WM_CLOSE = 0x0010
_WM_CANCELMODE = 0x001F
_DBLCLICK = 0x0203
_RIGHTUP = 0x0205
_ADD, _MODIFY, _DELETE = 0, 1, 2


class _Icon(C.Structure):
    # NOTIFYICONDATAW, including the full tooltip, balloon and GUID fields.
    _fields_ = [
        ("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT),
        ("uFlags", W.UINT), ("uCallbackMessage", W.UINT), ("hIcon", W.HICON),
        ("szTip", W.WCHAR * 128), ("dwState", W.DWORD), ("dwStateMask", W.DWORD),
        ("szInfo", W.WCHAR * 256), ("uTimeout", W.UINT),
        ("szInfoTitle", W.WCHAR * 64), ("dwInfoFlags", W.DWORD),
        ("guidItem", W.BYTE * 16), ("hBalloonIcon", W.HICON)
    ]


def _apis():
    user = C.WinDLL("user32", use_last_error=True)
    shell = C.WinDLL("shell32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    result = C.c_ssize_t
    message = (W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    def bind(fn, out, *args):
        fn.restype = out
        fn.argtypes = args

    bind(kernel.GetModuleHandleW, W.HMODULE, W.LPCWSTR)
    bind(shell.Shell_NotifyIconW, W.BOOL, W.DWORD, C.POINTER(_Icon))
    bind(user.DefWindowProcW, result, *message)
    bind(user.PostMessageW, W.BOOL, *message)
    bind(user.SendMessageW, result, *message)
    bind(user.RegisterHotKey, W.BOOL, W.HWND, C.c_int, W.UINT, W.UINT)
    bind(user.UnregisterHotKey, W.BOOL, W.HWND, C.c_int)
    bind(user.PostQuitMessage, None, C.c_int)
    bind(user.GetMessageW, W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
    bind(user.TranslateMessage, W.BOOL, C.POINTER(W.MSG))
    bind(user.DispatchMessageW, result, C.POINTER(W.MSG))
    bind(user.RegisterClassW, W.ATOM, W.LPVOID)
    bind(user.UnregisterClassW, W.BOOL, W.LPCWSTR, W.HINSTANCE)
    bind(user.RegisterWindowMessageW, W.UINT, W.LPCWSTR)
    bind(user.CreateWindowExW, W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
         C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
    bind(user.DestroyWindow, W.BOOL, W.HWND)
    bind(user.SetTimer, C.c_size_t, W.HWND, C.c_size_t, W.UINT, W.LPVOID)
    bind(user.KillTimer, W.BOOL, W.HWND, C.c_size_t)
    bind(user.LoadImageW, W.HANDLE, W.HINSTANCE, W.LPCWSTR, W.UINT, C.c_int,
         C.c_int, W.UINT)
    bind(user.LoadIconW, W.HICON, W.HINSTANCE, W.LPVOID)
    bind(user.DestroyIcon, W.BOOL, W.HICON)
    bind(user.GetSystemMetrics, C.c_int, C.c_int)
    bind(user.CreatePopupMenu, W.HMENU)
    bind(user.AppendMenuW, W.BOOL, W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR)
    bind(user.GetCursorPos, W.BOOL, C.POINTER(W.POINT))
    bind(user.SetForegroundWindow, W.BOOL, W.HWND)
    bind(user.TrackPopupMenu, W.UINT, W.HMENU, W.UINT, C.c_int, C.c_int,
         C.c_int, W.HWND, W.LPVOID)
    bind(user.DestroyMenu, W.BOOL, W.HMENU)
    return user, shell.Shell_NotifyIconW, kernel.GetModuleHandleW(None)


def _checked(value):
    if not value:
        raise RuntimeError(f"系统托盘不可用 ({C.get_last_error()})")
    return value


def _menu(user, hwnd, tr=localization.DEFAULT):
    menu = _checked(user.CreatePopupMenu())
    try:
        _checked(user.AppendMenuW(menu, 0, 1, tr("唤起悬浮球")))
        _checked(user.AppendMenuW(menu, 0, 3, tr("设置…")))
        point = W.POINT()
        _checked(user.GetCursorPos(C.byref(point)))
        user.SetForegroundWindow(hwnd)
        # Return the selected command directly. Posting WM_NULL afterwards
        # avoids Windows keeping the popup active on its next appearance.
        return user.TrackPopupMenu(menu, 0x102, point.x, point.y, 0, hwnd, None)
    finally:
        user.PostMessageW(hwnd, 0, 0, 0)
        user.DestroyMenu(menu)


def close():
    """Signal the pump from any thread. This does not invoke stop()."""
    with _lock:
        if _current is not None and not _current["closing"]:
            _current["closing"] = True
            if _current["window"]:
                user, hwnd = _current["window"]
                user.PostMessageW(hwnd, _WM_CANCELMODE, 0, 0)
                user.PostMessageW(hwnd, _EXIT, 0, 0)


def bind_hotkeys(routes):
    """Replace routes on the HWND thread. Return the first unavailable chord."""
    with _change_lock:
        with _lock:
            context = _current
            window = context and not context["closing"] and context["window"]
        if not window:
            return next(iter(routes), "")
        user, hwnd = window
        # Keep Python objects in this process. WM_APP only signals a pending change.
        context["pending"] = dict(routes)
        try:
            result = user.SendMessageW(hwnd, _BIND, 0, 0)
            if result < 0:
                return list(routes)[-result-1]
            return "" if result == 1 else next(iter(routes), "")
        finally:
            context.pop("pending", None)


def request_existing():
    """Ask the existing process to reveal its orb, preserving any draft."""
    user = C.WinDLL("user32")
    user.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    user.FindWindowW.restype = W.HWND
    user.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    hwnd = user.FindWindowW(_CLASS, "Codex SessionHub")
    return bool(hwnd and user.PostMessageW(hwnd, _SHOW, 1, 0))


def refresh_floating():
    """Queue a render on change. No polling timer and no lock inversion."""
    with _lock:
        window = _current and not _current["closing"] and _current["window"]
    if window:
        user, hwnd = window
        user.PostMessageW(hwnd, _FLOAT, 0, 0)


def post_notice(kind, value):
    """Move notifications and worker results to the orb thread, without pointers."""
    with _lock:
        if not _current or _current["closing"] or not _current["window"] or not _current["panel"]:
            return
        user, hwnd = _current["window"]
        _current["mail"].append((kind, value))
    user.PostMessageW(hwnd, _NOTICE, 0, 0)


def run(open_ui, stop, icon_path, ready=None, on_hotkey=None, panel=None):
    """Block on the Windows message loop. Only a user exit invokes stop()."""
    global _current
    if os.name != "nt":
        raise RuntimeError("系统托盘需要 Windows")
    context = {"closing": False, "window": None, "ready": ready,
               "on_hotkey": on_hotkey, "panel": panel, "mail": deque()}
    with _lock:
        if _current is not None:
            raise RuntimeError("系统托盘已启动")
        _current = context
    try:
        requested_exit = _pump(open_ui, context, str(icon_path))
    except (OSError, AttributeError) as exc:
        raise RuntimeError("系统托盘不可用") from exc
    finally:
        with _lock:
            _current = None
    if requested_exit:
        stop()


def _pump(open_ui, context, path):
    user, notify, module = _apis()
    panel = context["panel"]
    if panel and hasattr(user, "SetThreadDpiAwarenessContext"):
        # Coordinates are physical pixels across mixed-DPI displays.
        user.SetThreadDpiAwarenessContext.argtypes = [W.HANDLE]
        user.SetThreadDpiAwarenessContext.restype = W.HANDLE
        user.SetThreadDpiAwarenessContext(-4)
    taskbar = _checked(user.RegisterWindowMessageW("TaskbarCreated"))
    name = _CLASS
    callback = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class WindowClass(C.Structure):
        _fields_ = [
            ("style", W.UINT), ("proc", callback), ("clsBytes", C.c_int),
            ("wndBytes", C.c_int), ("instance", W.HINSTANCE), ("icon", W.HICON),
            ("cursor", W.HANDLE), ("background", W.HBRUSH),
            ("menu", W.LPCWSTR), ("name", W.LPCWSTR)
        ]

    def language():
        return panel.engine.floating_view.language if panel else localization.DEFAULT

    tip = "Codex SessionHub · 双击唤起悬浮球，右键打开设置"
    data = _Icon(cbSize=C.sizeof(_Icon), uID=1, uFlags=7,
                 uCallbackMessage=_TRAY, szTip=language()(tip))
    exit_requested = False
    restoring = False
    registered = {}
    next_id = 0

    def bind(hwnd, routes):
        nonlocal next_id, registered
        staged = {}
        taken = set(registered.values())
        # Keep all old registrations until the entire new set succeeds. Swapping
        # two conversations only changes their targets, never their OS ownership.
        for index, combo in enumerate(routes, 1):
            if combo in registered:
                continue
            mods, key = keymap.windows_pair(combo)
            while True:
                next_id = next_id % 0xBFFF + 1
                if next_id not in taken:
                    break
            if not user.RegisterHotKey(hwnd, next_id, mods | _NOREPEAT, key):
                for hot_id in staged.values():
                    user.UnregisterHotKey(hwnd, hot_id)
                return -index
            staged[combo] = next_id
            taken.add(next_id)
        for combo in registered.keys() - routes.keys():
            user.UnregisterHotKey(hwnd, registered.pop(combo))
        registered.update(staged)
        context["routes"] = routes
        return 1

    @callback
    def proc(hwnd, msg, w, l):
        nonlocal exit_requested, restoring
        try:
            if panel and msg == _NOTICE and not context["closing"]:
                if context["mail"]:
                    panel.receive(*context["mail"].popleft())
                return 0
            if panel and panel.hwnd == hwnd:
                return panel.handle(msg, w, l)
            if msg == _SHOW and not context["closing"]:
                if panel:
                    panel.reveal()
                return 0
            if msg == _FLOAT and panel and not context["closing"]:
                panel.refresh()
                label = language()(tip)
                if data.szTip != label:
                    data.szTip = label
                    notify(_MODIFY, C.byref(data))
                return 0
            if msg == _BIND:
                change = context.pop("pending", None)
                return bind(hwnd, change) if change is not None and not context["closing"] else 0
            if msg == _WM_HOTKEY and not context["closing"]:
                for combo, hot_id in registered.items():
                    if hot_id != w or keymap.windows_pair(combo) != (l & 0xFFFF & ~_NOREPEAT, l >> 16):
                        continue
                    # Never wait on the engine lock in this procedure. A concurrent
                    # settings save may be waiting for this very message pump.
                    handler = context["on_hotkey"]
                    if handler:
                        args = (combo, *context["routes"][combo])
                        threading.Thread(target=handler, args=args, daemon=True).start()
                    break
                return 0
            if msg == _TRAY and w == 1 and not context["closing"]:
                action = 1 if l == _DBLCLICK else _menu(user, hwnd, language()) if l == _RIGHTUP else 0
                if action == 1 and panel:
                    panel.reveal()
                elif action == 3 and panel:
                    panel.enter("settings")
                return 0
            if msg == taskbar:
                # Explorer was restarted. The icon may take a moment to reappear.
                restoring = True
            if msg in (taskbar, _WM_TIMER) and restoring and data.hWnd:
                restoring = not (notify(_ADD, C.byref(data)) or notify(_MODIFY, C.byref(data)))
                if restoring:
                    user.SetTimer(hwnd, 1, 1500, None)
                else:
                    user.KillTimer(hwnd, 1)
                return 0
            if msg in (_WM_CLOSE, _EXIT):
                exit_requested = msg == _WM_CLOSE
                user.PostQuitMessage(0)
                return 0
        except Exception:
            logging.exception("系统托盘操作失败")
            return 0
        return user.DefWindowProcW(hwnd, msg, w, l)

    wc = WindowClass(style=0x20000, proc=proc, instance=module, name=name)
    _checked(user.RegisterClassW(C.byref(wc)))
    icon = None
    try:
        # An invisible top-level window receives TaskbarCreated broadcasts.
        data.hWnd = _checked(user.CreateWindowExW(0, name, "Codex SessionHub", 0, 0, 0, 0, 0,
                                                 None, None, module, None))
        icon = user.LoadImageW(None, path, 1, user.GetSystemMetrics(49),
                               user.GetSystemMetrics(50), 0x10)
        data.hIcon = icon or _checked(user.LoadIconW(None, 32512))
        _checked(notify(_ADD, C.byref(data)))
        with _lock:
            if context["closing"]:
                return False
            context["window"] = (user, data.hWnd)
        if panel:
            panel.attach(user, module, name, path, open_ui)
            panel.refresh()
        if context.get("ready"):
            context["ready"]()
        msg = W.MSG()
        while True:
            code = user.GetMessageW(C.byref(msg), None, 0, 0)
            if code == -1:
                raise RuntimeError("系统托盘消息循环已中断")
            if code == 0:
                return exit_requested
            user.TranslateMessage(C.byref(msg))
            user.DispatchMessageW(C.byref(msg))
    finally:
        with _lock:
            context["window"] = None
        if panel:
            panel.shutdown()
        if data.hWnd:
            for hot_id in registered.values():
                user.UnregisterHotKey(data.hWnd, hot_id)
            user.KillTimer(data.hWnd, 1)
            notify(_DELETE, C.byref(data))
            user.DestroyWindow(data.hWnd)
        if icon:
            user.DestroyIcon(icon)
        user.UnregisterClassW(name, module)
