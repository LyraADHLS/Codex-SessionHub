"""Synthetic foreground rectangles. Never put a real window in front of the user."""
from ctypes import wintypes as W
import os
import unittest
from unittest.mock import Mock, patch

import displaymode


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.u = Mock()
        self.u.GetForegroundWindow.return_value = 77
        self.u.GetShellWindow.return_value = 9
        self.u.MonitorFromWindow.return_value = 33
        self.kind, self.pid = "ExampleWindow", os.getpid()+1
        self.origin, self.size = (-2560, -160), (2560, 1440)

        def process(hwnd, pid):
            pid._obj.value = self.pid
            return 11

        def window_class(hwnd, chars, limit):
            chars.value = self.kind
            return len(self.kind)

        def monitor(handle, info):
            info._obj.screen = W.RECT(-2560, -160, 0, 1280)
            info._obj.work = W.RECT(-2560, -160, 0, 1240)
            return True

        def client(hwnd, rect):
            rect._obj.right, rect._obj.bottom = self.size
            return True

        def origin(hwnd, point):
            point._obj.x, point._obj.y = self.origin
            return True

        self.u.GetWindowThreadProcessId.side_effect = process
        self.u.GetClassNameW.side_effect = window_class
        self.u.GetMonitorInfoW.side_effect = monitor
        self.u.GetClientRect.side_effect = client
        self.u.ClientToScreen.side_effect = origin

    def test_borderless_negative_screen_and_ordinary_maximized_window(self):
        self.assertTrue(displaymode._covers_monitor(self.u))
        self.size = (2560, 1400)
        self.assertFalse(displaymode._covers_monitor(self.u))
        self.origin = (-2560, -129)
        self.size = (2560, 1440)
        self.assertFalse(displaymode._covers_monitor(self.u))
        self.u.GetWindowTextW.assert_not_called()

    def test_shell_desktop_and_our_own_window_are_excluded(self):
        for self.kind in ("WorkerW", "Progman", "Shell_TrayWnd"):
            self.assertFalse(displaymode._covers_monitor(self.u))
        self.kind, self.pid = "ExampleWindow", os.getpid()
        self.assertFalse(displaymode._covers_monitor(self.u))
        self.u.GetForegroundWindow.return_value = None
        self.assertFalse(displaymode._covers_monitor(self.u))
        self.u.GetClientRect.assert_not_called()

    def test_dpi_context_restored_when_window_disappears(self):
        self.u.SetThreadDpiAwarenessContext.return_value = 8
        self.u.GetClientRect.side_effect = OSError("gone")
        with patch.object(displaymode, "_user", return_value=self.u), patch.object(displaymode.os, "name", "nt"):
            self.assertFalse(displaymode.fullscreen())
        self.u.SetThreadDpiAwarenessContext.assert_called_with(8)
