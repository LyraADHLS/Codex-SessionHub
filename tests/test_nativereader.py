"""Real link hits on a private, hidden Win32 parent. Never open or send anything."""
import ctypes as C
from ctypes import wintypes as W
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import floatwindow
import nativeinput
import nativereader
import popups
import references
import tray
import typography


@unittest.skipUnless(sys.platform == "win32", "Native control needs Windows")
class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.u, _, module = tray._apis()
        floatwindow.native(self.u)
        popups.setup(self.u)
        parent = self.u.CreateWindowExW(0, "STATIC", "", 0x80000000, 0, 0, 650, 300,
                                        None, None, module, None)
        self.assertTrue(parent)
        self.addCleanup(self.u.DestroyWindow, parent)
        self.panel = SimpleNamespace(module=module, track_leave=Mock())
        self.card = SimpleNamespace(u=self.u, panel=self.panel, hwnd=parent, scale=1,
                                    open_ref=Mock(), redraw=Mock())
        self.reader = None

        def parent_proc(hwnd, msg, w, l):
            if msg == 0x4E and w == nativereader.CONTROL_ID and l and self.reader:
                return self.reader.notify(l)

        self.proc = nativeinput.subclass(parent, parent_proc)

    def display(self, text):
        if not self.reader:
            self.reader = nativereader.Reader(self.card, 0x40200844, popups.PAPER)
            g = popups.graphics()[0]
            font = g.CreateFontW(-18, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            self.addCleanup(g.DeleteObject, font)
            self.addCleanup(self.reader.release)
            self.addCleanup(self.u.DestroyWindow, self.reader.hwnd)
            self.reader.send(0x30, font, 1)
            self.u.MoveWindow(self.reader.hwnd, 0, 0, 620, 280, True)
            self.u.ShowWindow(self.reader.hwnd, 4)  # Parent remains hidden.
        body, refs, _ = references.orb_text([(text, False)], "D:/sample")
        self.reader.display(popups.windows_text(body), refs)
        return refs

    def at(self, ref):
        point = W.POINT()
        self.reader.send(0x400 + 38, C.addressof(point), ref["start"])
        return ((point.y + 6) << 16) | (point.x + 2)

    def test_native_click_uses_exact_adjacent_ranges_and_ignores_drag(self):
        a, b = self.display("你\r\n🧭\n\nCodex\n请看[本机文件](./报告.pdf)[网页说明](https://example.org/)。")
        doc = self.reader
        self.assertTrue(doc.rich)
        self.card.open_ref.assert_not_called()
        for ref in (a, b):
            point = self.at(ref)
            doc.send(0x200, 0, point)
            self.assertEqual(doc.preview, ref["target"])
            doc.send(0x201, 1, point)
            self.card.open_ref.assert_not_called()
            doc.send(0x202, 0, point)
            self.card.open_ref.assert_called_once_with(ref)
            self.card.open_ref.reset_mock()
            doc.send(0x202, 0, point)
            doc.send(0x201, 1, point)
            doc.send(0x200, 1, point + 14)
            doc.send(0x202, 0, point)
            self.card.open_ref.assert_not_called()
        doc.send(0x200, 0, self.at(a))
        doc.send(0x2A3)
        self.assertFalse(doc.preview)

    def test_native_refresh_between_press_and_release_never_opens_a_replacement(self):
        old, = self.display("[文件](D:/old.pdf)")
        doc = self.reader
        point = self.at(old)
        doc.send(0x201, 1, point)
        self.assertTrue(doc.pressed)
        new, = self.display("[文件](D:/new.pdf)")
        doc.send(0x202, 0, point)
        self.card.open_ref.assert_not_called()
        doc.send(0x201, 1, point)
        doc.send(0x202, 0, point)
        self.card.open_ref.assert_called_once_with(new)
        self.display("普通文本")
        self.assertFalse(doc.refs)
        self.assertFalse(doc.preview)

    def test_styled_native_reflow_preserves_links_and_resets_ink(self):
        self.display("旧消息")
        doc = self.reader
        marks = []
        text, refs, _ = references.orb_text([
            ("你\n🧭 检查", False),
            ("Codex\n## 检查完毕\n- **重点** [文件](./说明.pdf)\n"
             "- **[网页](https://example.org/)**[附件](./test.md)", False)
        ], "D:/sample", sections=marks)
        text, refs, styles = typography.orb(text, refs, marks)
        for width in (620, 285, 520):
            self.u.MoveWindow(doc.hwnd, 0, 0, width, 280, True)
            doc.display(popups.windows_text(text), refs, styles)
            self.assertEqual(len(doc.refs), 3)
            for ref in refs:
                point = self.at(ref)
                doc.send(0x200, 0, point)
                self.assertEqual(doc.preview, ref["target"])
                doc.send(0x201, 1, point)
                doc.send(0x202, 0, point)
                self.card.open_ref.assert_called_once_with(ref)
                self.card.open_ref.reset_mock()
        self.display("新消息")
        self.assertFalse(doc.refs or doc.styles)
        doc.select(0, 1)
        fmt = nativereader._Format2(size=C.sizeof(nativereader._Format2))
        doc.send(0x400 + 58, 1, C.addressof(fmt))
        self.assertFalse(fmt.effects & (nativereader._LINK | nativereader._BOLD))
        self.assertEqual(fmt.height, doc.em)

    def test_reading_starts_at_top_and_end_reaches_the_real_bottom_without_a_second_click(self):
        self.display("Short")
        doc = self.reader
        self.assertEqual(doc.reading_position(), 0)
        doc.display("Line with enough words to reflow. " * 1100, [])
        self.assertEqual(doc.reading_position(), 0)
        doc.send(0x115, 3)
        mark = doc.reading_position()
        self.assertGreater(mark, 0)
        doc.send(0x115, 7)
        self.assertIsNone(doc.reading_position())
        doc.restore_position(mark)
        self.assertEqual(doc.reading_position(), mark)
        doc.restore_position(0)
        self.assertEqual(doc.send(0xCE), 0)

    def test_standalone_resource_row_points_to_the_correct_destinations(self):
        self.display("Start")
        marks = []
        text, refs, _ = references.orb_text(
            [("Codex\n## Done\n\n[Report](D:/report.pdf) [Web](https://example.org/)", False)],
            "D:/sample", sections=marks)
        text, refs, styles = typography.orb(text, refs, marks, standalone=True)
        doc = self.reader
        doc.display(popups.windows_text(text), refs, styles)
        for ref in refs:
            point = self.at(ref)
            doc.send(0x201, 1, point)
            doc.send(0x202, 0, point)
            self.card.open_ref.assert_called_once_with(ref)
            self.card.open_ref.reset_mock()

    def test_rich_control_unavailable_still_allows_plain_reading(self):
        with patch.object(nativereader, "library", side_effect=OSError):
            self.display("查看[文件](D:/sample.pdf)。")
        self.assertFalse(self.reader.rich)
        self.assertFalse(self.reader.refs)
        self.assertEqual(self.u.GetWindowTextLengthW(self.reader.hwnd), len("查看文件。"))
        self.card.open_ref.assert_not_called()
