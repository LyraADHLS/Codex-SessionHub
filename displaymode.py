"""Read foreground geometry on demand, without inspecting titles or window content."""
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
import os

from winpaint import bind


class Monitor(C.Structure):
    _fields_ = [("size", W.DWORD), ("screen", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


@lru_cache(maxsize=1)
def _user():
    u = C.WinDLL("user32")
    bind(u.GetForegroundWindow, W.HWND)
    bind(u.GetShellWindow, W.HWND)
    bind(u.GetWindowThreadProcessId, W.DWORD, W.HWND, C.POINTER(W.DWORD))
    bind(u.GetClassNameW, C.c_int, W.HWND, W.LPWSTR, C.c_int)
    bind(u.GetClientRect, W.BOOL, W.HWND, C.POINTER(W.RECT))
    bind(u.ClientToScreen, W.BOOL, W.HWND, C.POINTER(W.POINT))
    bind(u.MonitorFromWindow, W.HMONITOR, W.HWND, W.DWORD)
    bind(u.GetMonitorInfoW, W.BOOL, W.HMONITOR, C.POINTER(Monitor))
    bind(u.SetThreadDpiAwarenessContext, W.HANDLE, W.HANDLE)
    return u


def _covers_monitor(u):
    hwnd = u.GetForegroundWindow()
    if not hwnd or hwnd == u.GetShellWindow():
        return False
    pid = W.DWORD()
    name = C.create_unicode_buffer(128)
    if (not u.GetWindowThreadProcessId(hwnd, C.byref(pid)) or pid.value == os.getpid()
            or not u.GetClassNameW(hwnd, name, len(name))
            or name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}):
        return False
    rect, origin = W.RECT(), W.POINT()
    info = Monitor(size=C.sizeof(Monitor))
    monitor = u.MonitorFromWindow(hwnd, 0)
    if (not monitor or not u.GetMonitorInfoW(monitor, C.byref(info))
            or not u.GetClientRect(hwnd, C.byref(rect)) or not u.ClientToScreen(hwnd, C.byref(origin))):
        return False
    screen = info.screen
    return (rect.right > 0 and rect.bottom > 0 and origin.x <= screen.left + 1
            and origin.y <= screen.top + 1 and origin.x + rect.right >= screen.right - 1
            and origin.y + rect.bottom >= screen.bottom - 1)


def fullscreen():
    if os.name != "nt":
        return False
    try:
        u = _user()
        previous = u.SetThreadDpiAwarenessContext(-4)
        try:
            return _covers_monitor(u)
        finally:
            if previous:
                u.SetThreadDpiAwarenessContext(previous)
    except (OSError, AttributeError, C.ArgumentError):
        return False
