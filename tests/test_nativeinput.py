"""Quick reply regressions. No live account, global keystrokes or clipboard."""
import ctypes as C
from ctypes import wintypes as W
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

import floatwindow
import localization
import nativeinput
import nativereader
import notices
import popups
import tray


class InputTests(unittest.TestCase):
    def test_widen_only_the_focused_native_insertion_point(self):
        u = Mock()
        u.GetFocus.return_value = 23
        u.SendMessageW.return_value = 0x00030003
        card = SimpleNamespace(u=u, editor=23, scale=2)

        def fill(thread, data):
            info = C.cast(data, C.POINTER(nativeinput._GuiThread)).contents
            info.caret, info.flags = 23, 1
            info.rect = W.RECT(106, 46, 107, 92)
            return True

        u.GetGUIThreadInfo.side_effect = fill
        nativeinput.fit_caret(card)
        u.CreateCaret.assert_called_once_with(23, None, 4, 46)
        u.SetCaretPos.assert_called_once_with(106, 46)
        u.ShowCaret.assert_called_once_with(23)
        u.SendMessageW.return_value = 0x00030001  # selection, no insertion point
        nativeinput.fit_caret(card)
        u.SendMessageW.return_value = 0
        u.GetFocus.return_value = 22
        nativeinput.fit_caret(card)
        u.CreateCaret.assert_called_once()

    def test_touchpad_deltas_do_not_scroll_the_reader_and_draft_together(self):
        u = Mock()
        delta = 0
        for _ in range(3):
            delta, action = nativeinput.wheel(u, delta, 30 << 16)
            self.assertIsNone(action)
        self.assertEqual(nativeinput.wheel(u, delta, 30 << 16), (0, (0xB6, 0, -3)))
        self.assertEqual(nativeinput.wheel(u, 0, -120 << 16), (0, (0xB6, 0, 3)))

    def test_composition_keeps_geometry_and_prevents_refresh_and_send(self):
        panel = Mock(scale=2)
        panel.view.items = ()
        panel.layout.width, panel.layout.height = 540, 588
        q = popups.Conversation(panel)
        q.note = notices.make("owner", dict(id="thread", title="A"), notices.COMPLETE, "one")
        q.view, q.editor, q.composing = {"content": "one"}, 23, True
        q.document, q.work, q.body = Mock(), Mock(), Mock(return_value="")
        q.incoming(q.note)
        q.arrange_editor()
        self.assertEqual(q.side, 0)
        self.assertNotIn("refresh", [item[0] for item in q.actions()])
        panel.u.MoveWindow.assert_not_called()
        q.send()
        q.work.assert_not_called()
        q.defer_editor()
        q.defer_editor()
        panel.u.PostMessageW.assert_called_once_with(23, nativeinput.REFLOW, 0, 0)

    def test_no_focus_theft_if_reading_during_a_failed_send(self):
        panel = Mock(hwnd=50)
        q = popups.Conversation(panel)
        q.editor, q.token = 23, "token"
        q.note = notices.make("owner", dict(id="thread", title="A"), notices.COMPLETE, "one")
        q.sending[q.note.tid] = q.token
        panel.u.GetFocus.return_value = 23
        q.lock_input()
        panel.u.EnableWindow.assert_called_once_with(23, False)
        panel.u.GetActiveWindow.return_value = 50
        panel.u.GetFocus.return_value = 24
        q.finish(q.token, q.note, "send", "retry", "")
        panel.u.EnableWindow.assert_called_with(23, True)
        panel.u.SetFocus.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Native controls need Windows")
class WindowsInputTests(unittest.TestCase):
    def setUp(self):
        # ctypes otherwise prints exceptions raised by window callbacks while
        # unittest still reports a pass, including during DestroyWindow.
        errors = []
        self.enterContext(patch.object(sys, "unraisablehook", lambda e: errors.append(str(e.exc_value))))
        self.addCleanup(self.assertEqual, errors, [])
        u, _, module = tray._apis()
        floatwindow.native(u)
        popups.setup(u)
        parent = u.CreateWindowExW(0, "STATIC", "", 0x80000000, 0, 0, 540, 588,
                                   None, None, module, None)
        self.assertTrue(parent)
        self.addCleanup(u.DestroyWindow, parent)
        panel = SimpleNamespace(u=u, g=popups.graphics()[0], module=module, hwnd=parent,
                                layout=SimpleNamespace(width=540, height=588), scale=1,
                                view=SimpleNamespace(font="Microsoft YaHei UI", font_size=16,
                                                     language=localization.DEFAULT, items=()),
                                enlarged=False, redraw=Mock())
        self.q = q = popups.Conversation(panel)
        q.note = notices.make("owner", dict(id="thread", title="A"), notices.COMPLETE, "one")
        q.view, q.work = {"content": "one"}, Mock()
        self.addCleanup(q.detach, save=False)

    def test_plain_text_and_growth_with_rich_edit(self):
        q = self.q
        q.controls()
        self.assertTrue(q.rich_editor)
        self.assertTrue(q.u.SendMessageW(q.editor, 0x400 + 90, 0, 0) & 1)  # TM_PLAINTEXT
        self.assertEqual(q.u.SendMessageW(q.editor, 0xD5, 0, 0), 6000)
        self.check_draft()

    def test_classic_editor_fallback(self):
        with patch.object(nativereader, "library", side_effect=OSError):
            self.q.controls()
        self.assertFalse(self.q.rich_editor)
        self.check_draft()

    def check_draft(self):
        q = self.q
        draft = "{\\rtf1 test}\n插入，A📎B\n三\n四\n五"
        self.assertTrue(q.u.SetWindowTextW(q.editor, popups.windows_text(draft)))
        self.assertEqual(q.body(), draft)
        self.assertEqual((q.edit_rows, q.editor_scroll), (4, True))
        q.u.SetWindowTextW(q.editor, "")
        self.assertEqual((q.edit_rows, q.editor_scroll), (1, False))
        self.assertEqual(q.hit(140, q.boxes.field + 3), "focus")

    def test_enter_send_guard_and_one_image_per_shortcut(self):
        q = self.q
        q.controls()
        def send(msg, key=0):
            return q.u.SendMessageW(q.editor, msg, key, 0)

        q.u.SetWindowTextW(q.editor, "中文，test")
        with patch.object(q, "send") as submit, patch.object(nativeinput, "_pressed", return_value=False):
            send(0x10D)  # IME composing
            send(0x100, 13)
            send(0x102, 13)
            submit.assert_not_called()
            with patch.object(nativeinput.time, "monotonic", return_value=100):
                send(0x10E)
                send(0x100, 13)
                submit.assert_not_called()
            with patch.object(nativeinput.time, "monotonic", return_value=101):
                send(0x100, 13)
                send(0x102, 13)
                submit.assert_called_once()
        with patch.object(nativeinput, "pasted_image", return_value=b"image") as read, \
                patch.object(q, "add_pictures") as add, \
                patch.object(nativeinput, "_pressed", side_effect=lambda u, k: k == 0x11):
            send(0x100, 0x56)
            send(0x102, 22)
            read.assert_called_once_with(q.editor)
            add.assert_called_once_with([b"image"])
        self.assertEqual(q.body(), "中文，test")
        q.work.assert_not_called()
