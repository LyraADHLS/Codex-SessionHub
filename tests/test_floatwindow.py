"""Exercise the floating window's event handling without touching the desktop."""
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import floatwindow as fw
import activity
import switcher as sw
import notices
import popups


class IconTests(unittest.TestCase):
    def test_windows_icons_and_native_mark_are_consistent(self):
        root = Path(__file__).resolve().parents[1]
        data = (root / "sessionhub.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data)
        self.assertEqual((reserved, kind), (0, 1))
        icons = {}
        for index in range(count):
            w, h, _, _, _, bits, length, offset = struct.unpack_from(
                "<BBBBHHII", data, 6 + index * 16)
            size = w or 256
            self.assertEqual(size, h or 256)
            self.assertEqual(bits, 32)
            image = data[offset:offset + length]
            self.assertEqual(len(image), length)
            self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(struct.unpack_from(">II", image, 16), (size, size))
            icons[size] = image
        self.assertEqual(sorted(icons), [16, 20, 24, 32, 40, 48, 64, 96, 128, 256])
        self.assertEqual(icons[256], (root / "art/mark.png").read_bytes())


class OrbTests(unittest.TestCase):
    def setUp(self):
        p = self.panel = fw.Panel(Mock())
        p.u, p.g, p.hwnd = Mock(), Mock(), 1
        p.size = sw.COMPACT
        p.view = p.engine.floating_view = sw.View("demo", True, True, counts=(0, 1))
        p.owner = "demo"
        p.layout = sw.Layout(p.view)
        p.frame_key = p._key()
        p.shape = p.size, True, 0
        p.motion_allowed = Mock(return_value=True)

    def update(self, completion_count, running):
        self.panel.engine.floating_view = sw.View("demo", True, True, counts=(completion_count, running))
        self.panel.refresh()

    def test_chat_receipt_requires_a_visible_foreground_reader_and_is_sent_once(self):
        p, q = self.panel, self.panel.chat
        p.mode, q.reader = "chat", 7
        q.note = notices.make("demo", dict(id="a", title="A"), "最近一轮", "")
        q.view = {"receipt": ("epoch", "turn")}
        p.u.IsIconic.return_value = False
        with patch.object(p, "_submit") as submit:
            p.u.GetForegroundWindow.return_value = 2
            q.acknowledge()
            p.u.GetForegroundWindow.return_value = p.hwnd
            p.u.IsWindowVisible.return_value = False
            q.acknowledge()
            p.u.IsWindowVisible.return_value = True
            q.pending = q.note
            q.acknowledge()
            submit.assert_not_called()
            q.pending = None
            q.acknowledge()
            q.acknowledge()
            submit.assert_called_once_with("seen", tid="a", receipt=("epoch", "turn"))

    def test_chat_size_prioritizes_full_lines_and_allows_picture_replies(self):
        box = popups.ChatBoxes(*sw.CHAT_DEFAULT, False, scale=2)
        self.assertGreaterEqual(box.reader[2], 480)
        self.assertGreaterEqual(box.reader[3], 400)
        for width, height in (sw.CHAT_MIN, sw.CHAT_DEFAULT, (800, 700)):
            for scale in (1, 1.25, 1.5, 1.75, 2, 2.5):
                for images in (True, False):
                    box = popups.ChatBoxes(width, height, images, scale)
                    x, y, w, h = box.reader
                    self.assertGreaterEqual(y, 54)
                    self.assertGreater(h, 0)
                    self.assertLessEqual(x+w, width-12)
                    self.assertLessEqual(y+h, box.thumbnails if images else box.toolbar)
                    self.assertLess(52+5*box.step+17, width-6)
                    ex, ey, ew, eh = box.editor
                    self.assertGreaterEqual(ey, box.field)
                    self.assertLess(ey+eh, box.footer)
                    self.assertLess(ex+ew, width)
                    self.assertLessEqual(box.footer, height-12)
                    self.assertEqual(box.footer - box.field, 48)

    def test_compact_composer_and_thumbnail_actions_do_not_overlap_on_small_screens(self):
        for scale in (1, 1.25, 1.5, 1.75, 2, 2.5):
            for width, height in (sw.CHAT_MIN, sw.CHAT_DEFAULT):
                for rows in (1, 2) if height < 414 else (1, 2, 3, 4):
                    box = popups.ChatBoxes(width, height, True, scale, round(30*scale), rows, side=62)
                    self.assertGreaterEqual(box.editor[2], 150)
                    self.assertGreaterEqual(box.reader[3], 80)
                    self.assertLess(box.reader[1] + box.reader[3], box.thumbnails - 5)
                    self.assertLess(box.thumbnails + 36, box.field)
                    self.assertLess(box.editor[1] + box.editor[3], box.footer)
                    self.assertLess(box.editor[0] + box.editor[2], width - 117)

    def test_incoming_updates_leave_a_long_reply_and_draft_in_place(self):
        q = self.panel.chat
        q.note = notices.make("demo", dict(id="a", title="A"), notices.COMPLETE, "Visible")
        q.view = {"content": "Visible"}
        q.content, q.jump = "Visible", "end"
        newer = notices.make("demo", dict(id="a", title="A"), notices.COMPLETE, "Next")
        with patch.object(q, "refresh") as refresh, patch.object(q, "work") as work:
            q.incoming(newer)
            self.assertEqual(q.content, "Visible")
            self.assertIs(q.pending, newer)
            refresh.assert_not_called()
            q.send()
            refresh.assert_called_once()
            work.assert_not_called()

    def test_chat_resizing_keeps_the_orb_anchor_and_saves_once_when_released(self):
        p = self.panel
        p.work = (0, 0, 1920, 1080)
        p.mode, p.xy, p.pin = "chat", (300, 120), (300, 120)
        p.layout = sw.Layout(p.view, mode="chat")
        p.size = sw.CHAT_DEFAULT
        p.chat.note = notices.make("demo", dict(id="demo", title="demo"), "更新", "test")
        p.chat.editor = 23
        with patch.object(p, "_submit") as submit, patch.object(p.chat, "controls") as layout:
            p.mouse(fw._DOWN, (580 << 16) | 532)
            self.assertEqual(p.resize.edge, "se")
            p.mouse(fw._MOVE, (620 << 16) | 591)
            p.mouse(fw._MOVE, (666 << 16) | 634)
            submit.assert_not_called()
            p.mouse(fw._UP, (666 << 16) | 634)
            self.assertEqual(p.size, (642, 674))
            self.assertEqual(p.pin, (300, 120))
            self.assertEqual(layout.call_count, 2)
            submit.assert_called_once_with(chatSize=[642, 674])
            self.assertIsNone(p.resize)
            self.assertFalse(p.dragged)
            self.assertEqual(p.chat.hit(617, 24), "collapse")
            self.assertEqual(p.chat.hit(578, 646), "refresh")
            self.assertEqual(p.chat.hit(150, 23), "drag")
            p.u.DestroyWindow.assert_not_called()
            p.engine.quick_send.assert_not_called()

    def test_idle_and_nonvisual_changes_never_request_draws(self):
        p = self.panel
        for _ in range(50):
            self.update(0, 1)
            self.update(0, 2)
        p.u.InvalidateRect.assert_not_called()
        p.u.SetTimer.assert_not_called()
        p.u.SetWindowRgn.assert_not_called()
        self.update(0, 0)
        p.u.InvalidateRect.assert_called_once()
        p.u.SetTimer.assert_not_called()

    def test_badge_removed_before_next_paint_restores_circle(self):
        p = self.panel
        p.motion_allowed.return_value = False
        self.update(1, 1)
        self.assertEqual(p.shape, (sw.COMPACT, True, 18))
        self.update(0, 1)
        self.assertEqual(p.shape, (sw.COMPACT, True, 0))
        self.assertEqual(p.u.SetWindowRgn.call_count, 2)
        p.g.CombineRgn.assert_called_once()
        p.u.SetTimer.assert_not_called()

    def test_badge_caps_at_99_plus_without_resizing_the_orb(self):
        p = self.panel
        p.motion_allowed.return_value = False
        for n, text, width in [(0, "", 0), (1, "1", 18), (99, "99", 18),
                               (100, "99+", 25), (777, "99+", 25), (0, "", 0)]:
            self.update(n, 1)
            self.assertEqual(fw.badge(p.view), text)
            self.assertEqual(p.shape, (sw.COMPACT, True, width))
            self.assertEqual(p.size, (44, 44))

    def test_completion_count_spark_stops_and_cannot_loop(self):
        p = self.panel
        with patch.object(fw.time, "monotonic", return_value=30.) as now:
            self.update(1, 1)
            self.update(2, 1)
            self.assertTrue(p.spark)
            p.u.SetTimer.assert_called_once()
            now.return_value += fw.SPARK_SECONDS + .02
            p.handle(fw._TIMER, fw._SPARK_TIMER, 0)
            p.u.KillTimer.assert_called_once_with(p.hwnd, fw._SPARK_TIMER)
            self.assertFalse(p.spark)
            p.flash()
            self.assertFalse(p.spark)
            now.return_value += 2
            p.dragged = True
            p.flash()
            p.u.SetTimer.assert_called_once()

    def test_minimize_is_available_while_signing_in(self):
        p = self.panel
        p.view = p.engine.floating_view = sw.View(enabled=True, compact=True)
        with patch.object(p, "_bounds"):
            p.click("expand")
            self.assertEqual(p.mode, "list")
            p.click(sw.Layout(p.view, mode=p.mode).hit(sw.WIDTH - 20, 21))
            self.assertEqual(p.mode, "orb")
            self.assertTrue(p.hwnd)
        p.engine.set_floating.assert_not_called()

    def test_exit_is_reachable_only_after_settings_and_confirmation(self):
        p = self.panel
        with patch.object(p, "_bounds"), patch.object(p, "_submit"), \
                patch.object(fw.tray, "close") as quit_app:
            p.click("expand")
            p.click("quit")
            p.handle(fw._WM_CLOSE, 0, 0)
            self.assertEqual((p.hwnd, p.mode), (1, "orb"))
            p.handle(0x205, 0, 0)
            self.assertEqual(p.mode, "settings")
            p.click("exit")
            p.click("back")
            self.assertEqual(p.mode, "settings")
            p.click("exit")
            p.chat.sending["a"] = "token"
            p.click("quit")
            quit_app.assert_not_called()
            p.engine.stop.set.assert_not_called()
            p.chat.sending.clear()
            p.click("quit")
            quit_app.assert_called_once()
            p.engine.stop.set.assert_called_once()
        p.u.DestroyWindow.assert_not_called()

    def test_several_completions_queue_without_progress_stealing_the_screen(self):
        p = self.panel
        cfg = notices.settings({"mode": "A"})
        def post(tid, kind):
            note = notices.make("demo", dict(id=tid, title=tid), kind, tid)
            p.receive("show", (note, cfg, False))
        with patch.object(p, "_bounds"), patch.object(p, "_submit"), \
                patch.object(fw.time, "monotonic", return_value=60.) as clock:
            post("a", notices.PROGRESS)
            post("a", notices.COMPLETE)
            post("b", notices.COMPLETE)
            post("x", notices.PROGRESS)
            post("c", notices.COMPLETE)
            self.assertEqual(p.alert[0].tid, "a")
            self.assertEqual([n.tid for n, _ in p.alerts], ["b", "c"])
            for expected in ("b", "c", None):
                clock.return_value += 7
                p.handle(fw._TIMER, fw._ALERT_TIMER, 0)
                self.assertEqual(p.alert[0].tid if p.alert else None, expected)
            self.assertEqual(p.mode, "orb")
            p.u.SetForegroundWindow.assert_not_called()

    def test_next_completion_also_works_with_manual_dismissal(self):
        p = self.panel
        cfg = notices.settings(dict(seconds=0, preview=True))
        with patch.object(p, "_bounds"), patch.object(p, "_submit"):
            for key in ("first", "second"):
                note = notices.make("demo", dict(id=key, title=key), notices.COMPLETE, "ok")
                p.receive("show", (note, cfg, False))
            self.assertEqual(p.alert[0].tid, "first")
            self.assertFalse(p.expires)
            p.layout = sw.Layout(p.view, mode="alert")
            p.scale = 1
            p.xy = (0, 0)
            p.mouse(fw._DOWN, (55 << 16) | 215)
            p.mouse(fw._UP, (55 << 16) | 215)
            self.assertEqual(p.alert[0].tid, "second")
            self.assertFalse(p.alerts)
            p.click("collapse")
            self.assertEqual(p.mode, "orb")
            p.engine.quick_send.assert_not_called()

    def test_native_read_withdraws_active_and_queued_cards_by_turn_only(self):
        p = self.panel
        cfg = notices.settings(dict(seconds=0))
        p.chat.drafts["a"] = ("keep this draft", [])
        with patch.object(p, "_bounds"), patch.object(p, "_submit"):
            for tid, turn in (("a", "first"), ("b", "first"), ("a", "second"), ("a", "third")):
                note = notices.make("demo", dict(id=tid, title=tid), notices.COMPLETE, "ok", turn)
                p.receive("show", (note, cfg, False))
            p.receive("read", ("foreign", ("a", {"first", "third"})))
            self.assertEqual(p.alert[0].tid, "a")
            self.assertEqual(len(p.alerts), 3)
            p.receive("read", ("demo", ("a", {"first", "third"})))
            self.assertEqual(p.alert[0].tid, "b")
            self.assertEqual([n.turn_id for n, _ in p.alerts], ["second"])
            p.receive("read", ("demo", ("b", {"first"})))
            self.assertEqual(p.alert[0].turn_id, "second")
            p.receive("read", ("demo", ("a", {"second"})))
            self.assertEqual(p.mode, "orb")
            self.assertFalse(p.alerts)
            self.assertIsNone(p.alert)
            self.assertEqual(p.chat.drafts["a"][0], "keep this draft")
            p.u.SetForegroundWindow.assert_not_called()
            p.engine.quick_send.assert_not_called()

    def test_switch_off_progress_and_mute_flush_only_matching_cards(self):
        p = self.panel
        note = notices.make("demo", dict(id="a", title="test"), notices.PROGRESS, "text")
        done = notices.make("demo", dict(id="b", title="test"), notices.COMPLETE, "ok")
        with patch.object(p, "_bounds"), patch.object(p, "_submit"):
            p.receive("show", (note, notices.settings({"mode":"A"}), False))
            p.hover = "read"
            p.receive("show", (done, notices.settings(), False))
            p.receive("settings", ("demo", notices.settings()))
            self.assertEqual(p.alert[0], done)
            p.receive("settings", ("demo", notices.settings({"enabled":False})))
            self.assertIsNone(p.alert)
            self.assertFalse(p.alerts)

    def test_progress_and_clear_buttons_have_different_targets(self):
        p = self.panel
        p.view = sw.View("demo", True, True, counts=(17, 0), options=(True, False, False, True))
        with patch.object(p, "_bounds"), patch.object(p, "_submit") as submit:
            p.enter("settings")
            layout = sw.Layout(p.view, mode="settings")
            p.click(layout.hit(211, 115))
            submit.assert_called_with("option", key="progress", value=True)
            p.click(layout.hit(211, sw.OPTIONS_END + 20))
            submit.assert_called_with("clearCount")
        muted = sw.View("demo", True, True, counts=(1, 0), options=(False, True, False, True))
        self.assertEqual(sw.Layout(muted, mode="settings").hit(211, 115), "")

    def test_light_only_does_not_expand_or_focus_and_restores_the_frame(self):
        p = self.panel
        prefs = dict(notices.settings(), lightOnly=True)
        row = dict(id="a", title="example")
        before = p._key()
        p.motion_allowed.return_value = False
        with patch.object(fw.time, "monotonic", return_value=60.) as now:
            p.receive("show", (notices.make("demo", row, notices.PROGRESS, "ok"), prefs, False))
            self.assertIsNone(p.glow)
            note = notices.make("demo", row, activity.QUESTION, "", "one")
            p.receive("show", (note, prefs, False))
            self.assertEqual((p.mode, p.glow, p.alert), ("orb", note, None))
            self.assertNotEqual(p._key(), before)
            p.receive("settled", ("demo", ("a", "one")))
            self.assertEqual(p._key(), before)
            done = notices.make("demo", row, notices.COMPLETE, "ok", "one")
            p.receive("show", (done, prefs, False))
            p.receive("settled", ("demo", ("a", "one")))
            self.assertIs(p.glow, done)
            now.return_value += 4.1
            p.handle(fw._TIMER, fw._GLOW_TIMER, 0)
            self.assertEqual(p._key(), before)
        p.u.SetForegroundWindow.assert_not_called()
        p.u.SetWindowPos.assert_not_called()
        p.engine.switch_thread.assert_not_called()
        p.engine.quick_send.assert_not_called()

    def test_requests_have_no_deadline_but_an_error_still_fades(self):
        p = self.panel
        cfg = notices.settings(dict(seconds=0))
        note = notices.make("demo", dict(id="a", title="A"), activity.QUESTION, "", "q")
        with patch.object(p, "_bounds"), patch.object(p, "_submit") as submit, \
                patch.object(fw.time, "monotonic", return_value=60.) as now:
            for kind in activity.REQUESTS:
                for seconds in (3, 6, 10, 0):
                    request = notices.make("demo", dict(id="a", title="A"), kind, "", "q")
                    p.receive("show", (request, dict(cfg, seconds=seconds), False))
                    p.handle(fw._LEAVE, 0, 0)
                    p.handle(fw._CAPTURECHANGED, 0, 0)
                    now.return_value += 3600
                    p.handle(fw._TIMER, fw._ALERT_TIMER, 0)
                    self.assertEqual((p.mode, p.remaining, p.expires), ("alert", 0, 0))
                    p.receive("read", ("demo", ("a", {"q"})))
                    self.assertIs(p.alert[0], request)
                    p.receive("settled", ("demo", ("a", "q")))
                    self.assertEqual(p.mode, "orb")
            p.u.SetTimer.assert_not_called()
            now.return_value = 60.
            failure = notices.make("demo", dict(id="b", title="B"), activity.FAILED, "", "fail")
            p.receive("show", (failure, cfg, False))
            self.assertEqual(p.expires, 63.)
            now.return_value += 3.1
            p.handle(fw._TIMER, fw._ALERT_TIMER, 0)
            self.assertEqual(p.mode, "orb")
            submit.assert_not_called()
            p.receive("show", (note, cfg, False))
            p.click("read")
            submit.assert_called_once_with("original", key=note.key)
            self.assertEqual(p.mode, "orb")

    def test_pinned_card_reveals_queued_completion_and_removes_only_the_right_one(self):
        p = self.panel
        p.monitor = Mock(return_value=((0, 0, 1920, 1040), 1))
        p.xy = (0, 0)
        cfg = notices.settings()
        a = notices.make("demo", dict(id="a", title="A"), activity.QUESTION, "", "one")
        b = notices.make("demo", dict(id="b", title="B"), notices.COMPLETE, "", "two")
        c = notices.make("demo", dict(id="c", title="C"), activity.PERMISSION, "", "three")
        with patch.object(p, "_submit") as submit:
            for n in (b, a, c):
                p.receive("show", (n, cfg, False))
            self.assertIs(p.alert[0], a)
            self.assertEqual(p.layout.upcoming, ("B", notices.COMPLETE))
            self.assertEqual(p.layout.hit(125, 83), "nextAlert")
            self.assertEqual(p.layout.hit(120, 43), "read")
            p.receive("read", ("demo", ("b", {"two"})))
            self.assertEqual(p.layout.upcoming, ("C", activity.PERMISSION))
            p.receive("settled", ("demo", ("a", "one")))
            self.assertIs(p.alert[0], c)
            self.assertIsNone(p.layout.upcoming)
            self.assertEqual(p.size, sw.PAGES["alert"])
            p.click("collapse")
            self.assertEqual(p.mode, "orb")
            submit.assert_not_called()
            p.u.SetForegroundWindow.assert_not_called()

    def test_dragging_a_pinned_question_never_activates_the_link(self):
        p = self.panel
        p.xy = 0, 0
        p.monitor = Mock(return_value=((0, 0, 1920, 1040), 1))
        a = notices.make("demo", dict(id="a", title="A"), activity.QUESTION, "", "one")
        with patch.object(p, "_submit") as submit:
            p.receive("show", (a, notices.settings(), False))
            start = p.xy
            p.mouse(fw._DOWN, (22 << 16) | 54)
            p.mouse(fw._MOVE, (52 << 16) | 24)
            p.mouse(fw._UP, (22 << 16) | 54)
            self.assertNotEqual(p.xy, start)
            self.assertEqual((p.alert[0], p.mode, p.expires), (a, "alert", 0))
            submit.assert_called_once_with(position=list(p.pin))
            p.engine.switch_thread.assert_not_called()

    def test_expanding_finds_a_request_on_page_two_without_reordering_the_list(self):
        p = self.panel
        entries = tuple(sw.Item(str(i), "thread", "model", "", "running", 0,
                                activity=activity.QUESTION if i == 6 else "") for i in range(7))
        p.xy = 0, 0
        p.monitor = Mock(return_value=((0, 0, 1920, 1040), 1))
        with patch.object(p, "_submit") as submit:
            p.click("expand")
            p.engine.floating_view = sw.View("demo", True, False, items=entries, waiting=True)
            p.refresh()
            self.assertEqual((p.layout.page, p.layout.items), (1, (entries[6],)))
            self.assertEqual(p.layout.hit(48, 60), "6")
            self.assertEqual(p.layout.hit(sw.WIDTH - 53, 60), "request:6")
            p.click(p.layout.hit(sw.WIDTH - 53, 60))
            submit.assert_called_with("switch", tid="6")
            p.flip(-1)
            p.engine.floating_view = sw.View("demo", True, False, items=entries, waiting=True, total=2)
            p.refresh()
            self.assertEqual(p.layout.page, 0)
            self.assertEqual(p.layout.items, entries[:6])

    def test_light_only_and_status_events_do_not_interrupt_a_draft(self):
        p, q = self.panel, self.panel.chat
        p.mode = "chat"
        q.note = notices.make("demo", dict(id="a", title="A"), notices.PROGRESS, "old")
        q.drafts["a"] = ("unsent", [])
        with patch.object(q, "work") as work, patch.object(q, "body", return_value="draft"):
            for kind in activity.UPDATES:
                note = notices.make("demo", dict(id="a", title="A"), kind, "", "turn")
                p.receive("show", (note, dict(notices.settings(), lightOnly=True), False))
                p.receive("settled", ("demo", ("a", "turn")))
            self.assertEqual(q.drafts["a"][0], "unsent")
            self.assertIsNone(q.pending)
            self.assertIsNone(p.glow)
            self.assertEqual((p.mode, q.note.text), ("chat", "old"))
            work.assert_not_called()

    def test_notices_use_the_orb_without_focus_or_opening_a_board(self):
        p = self.panel
        note = notices.make("demo", dict(id="abc", title="title"), "任务完成", "example")
        show = (note, notices.settings(), False)
        with patch.object(p, "_bounds"), patch.object(p, "_submit"), \
                patch.object(fw.time, "monotonic", return_value=60.) as clock:
            p.receive("show", show)
            self.assertEqual((p.mode, p.hwnd, p.expires), ("alert", 1, 66.))
            p.pause_alert()
            clock.return_value = 87.
            p.handle(fw._TIMER, fw._ALERT_TIMER, 0)
            self.assertEqual(p.mode, "alert")
            p.resume_alert()
            clock.return_value += 6
            p.handle(fw._TIMER, fw._ALERT_TIMER, 0)
            self.assertEqual((p.mode, p.hwnd, p.alert), ("orb", 1, None))
            p.receive("show", show)
            p.click("collapse")
            self.assertIsNone(p.alert)
            p.click("expand")
            p.receive("show", show)
            self.assertEqual(p.mode, "list")
        p.u.CreateWindowExW.assert_not_called()
        p.u.SetForegroundWindow.assert_not_called()
        p.engine.quick_seen.assert_not_called()
        p.engine.quick_send.assert_not_called()

    def test_new_message_does_not_replace_another_chat_or_a_draft(self):
        p, q = self.panel, self.panel.chat
        one = notices.make("demo", dict(id="abc", title="first"), "回复", "one")
        two = notices.make("demo", dict(id="xyz", title="second"), "回复", "two")
        newer = notices.make("demo", dict(id="abc", title="first"), "回复", "new")
        p.mode, q.note, q.view = "chat", one, {"expected": "first"}
        with patch.object(q, "body", return_value="unsent"), patch.object(q, "work") as work:
            p.receive("show", (two, notices.settings(), False))
            self.assertEqual(q.note, one)
            self.assertIsNone(q.pending)
            p.receive("show", (newer, notices.settings(), False))
            self.assertEqual(q.pending, newer)
            self.assertEqual(q.note, one)
            work.assert_not_called()
            q.send()
            work.assert_called_once_with("view")
            self.assertEqual(q.note, newer)
            self.assertFalse(q.sending)

    def test_late_results_cannot_touch_another_editor(self):
        p, q = self.panel, self.panel.chat
        first = notices.make("demo", dict(id="abc", title="first"), "回复", "one")
        second = notices.make("demo", dict(id="xyz", title="second"), "回复", "two")
        p.mode, q.note, q.token = "chat", second, "other"
        q.sending["abc"] = "sent"
        q.drafts = {"abc": ("submitted", []), "xyz": ("in progress", [])}
        q.finish("old", first, "view", {"content": "never show"}, "")
        q.finish("sent", first, "send", "已入队", "")
        self.assertEqual(q.note, second)
        self.assertEqual(q.drafts, {"xyz": ("in progress", [])})
        self.assertEqual(q.content, "")
        p.u.SetWindowTextW.assert_not_called()


if __name__ == "__main__":
    unittest.main()
