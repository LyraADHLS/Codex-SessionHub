"""Exercise full-screen transitions without a game, live account or real popup."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

import activity
import floatpaint
import floatwindow as fw
import localization
import notices
import switcher as sw


class RecapTests(unittest.TestCase):
    def setUp(self):
        p = self.p = fw.Panel(Mock())
        p.u, p.g, p.hwnd = Mock(), Mock(), 1
        p.owner, p.xy, p.size = "demo", (0, 0), sw.COMPACT
        p.view = p.engine.floating_view = sw.View("demo", True, True, counts=(0, 1))
        p.layout = sw.Layout(p.view)
        p.monitor = Mock(return_value=((0, 0, 1920, 1040), 1))
        p.motion_allowed = Mock(return_value=False)
        p._submit = Mock()
        self.full = p.engine.inbox.fullscreen = Mock(return_value=True)
        self.post = self.enterContext(patch.object(fw.tray, "post_notice", side_effect=p.receive))

    def show(self, tid="a", kind=notices.COMPLETE, turn="t", *, quiet="auto", seconds=6):
        prefs = notices.settings(dict(preview=True, seconds=seconds, quiet=quiet))
        if quiet == "always" or quiet == "auto" and self.full.return_value:
            prefs["lightOnly"] = True
        note = notices.make("demo", dict(id=tid, title="private title"), kind, "private body", turn)
        self.p.receive("show", (note, prefs, False))
        return note

    def desktop(self):
        self.full.return_value = False
        self.p.check_display()
        self.p.check_display()

    def extra(self, tid="x", kind=notices.LINK, seconds=6):
        note = notices.make("demo", dict(id=tid, title=tid), kind, "summary", "turn")
        prefs = notices.settings(dict(links=True, stages=True, seconds=seconds))
        self.p.receive("show", (note, prefs, False))
        return note

    def test_selected_card_survives_fullscreen_polls_and_unrelated_quiet_messages(self):
        p = self.p
        self.show("a")
        link = self.extra()
        self.assertEqual(p.alert[0], link)
        deadline = p.expires
        self.assertTrue(deadline)
        for _ in range(5):
            p.check_display()
        self.show("b", activity.QUESTION)
        self.show("c", notices.PROGRESS)
        self.assertEqual((p.alert[0], p.expires), (link, deadline))
        self.assertEqual({s.tid for s in p.deferred}, {"a", "b"})
        p.u.SetForegroundWindow.assert_not_called()
        p._submit.assert_not_called()
        p.click("collapse")
        self.desktop()
        self.assertEqual(len(p.alert[0].signals), 2)
        self.assertEqual(p.alert[0].waiting, 1)

    def test_fullscreen_separates_queued_replies_from_a_pinned_desktop_question(self):
        p = self.p
        self.full.return_value = False
        question = self.show("q", activity.QUESTION)
        stage = self.extra("s", notices.STAGE)
        self.show("normal")
        self.assertEqual(p.alert[0], question)
        self.full.return_value = True
        p.check_display()
        self.assertEqual(p.alert[0], stage)
        self.assertFalse(p.alerts)
        self.assertEqual({n.tid for n in p.deferred}, {"q", "normal"})
        self.extra("result", notices.LINK_DONE)
        p.receive("read", ("demo", ("s", {"turn"})))
        self.assertEqual(p.alert[0].kind, notices.LINK_DONE)
        p.receive("read", ("demo", ("result", {"turn"})))
        self.assertEqual(p.mode, "orb")
        self.desktop()
        self.assertEqual(len(p.alert[0].signals), 2)

    def test_terminal_echo_updates_the_queue_label_and_preserves_active_timer(self):
        p = self.p
        self.full.return_value = False
        self.show("question", activity.QUESTION)
        link = self.extra()
        self.assertEqual(p.layout.upcoming, (link.title, notices.LINK))
        result = replace(link, kind=notices.LINK_DONE)
        p.receive("promote", result)
        self.assertEqual(p.layout.upcoming, (link.title, notices.LINK_DONE))
        p.advance_alert()
        self.assertEqual(p.alert[0], result)
        p.click("collapse")
        second = self.extra("next")
        expires = p.expires
        p.receive("promote", replace(second, kind=notices.LINK_DONE))
        self.assertEqual((p.alert[0].kind, p.expires), (notices.LINK_DONE, expires))
        self.assertFalse(p.alerts)

    def test_settings_filter_active_and_queued_exceptions_and_never_reopen(self):
        p = self.p
        link = self.extra("x", notices.LINK)
        self.extra("y", notices.STAGE)
        p.receive("settings", ("demo", notices.settings(dict(stages=True))))
        self.assertEqual(p.alert[0].kind, notices.STAGE)
        self.assertFalse(p.alerts)
        p.receive("settings", ("demo", notices.settings()))
        self.assertEqual(p.mode, "orb")
        p.receive("promote", replace(link, kind=notices.LINK_DONE))
        self.assertFalse(p.alert)
        self.extra("c", notices.LINK_DONE)
        p.receive("settings", ("demo", notices.settings()))
        p.check_display()
        self.assertEqual(p.mode, "orb")
        self.assertEqual({n.tid for n in p.deferred}, {"c"})

    def test_special_reply_replaces_only_ordinary_cards_on_entering_fullscreen(self):
        self.full.return_value = False
        p = self.p
        self.show("existing")
        self.full.return_value = True
        note = self.extra("s", notices.STAGE)
        self.assertEqual(p.alert[0], note)
        self.assertEqual({n.tid for n in p.deferred}, {"existing"})
        p.receive("settings", ("demo", notices.settings(dict(stages=True, quiet="always"))))
        self.assertEqual(p.mode, "orb")
        self.assertFalse(p.deferred)

    def test_question_preview_respects_privacy_and_keeps_next_card_clickable(self):
        p = self.p
        self.full.return_value = False
        note = self.show("q", activity.QUESTION)
        self.assertEqual((p.layout.question, p.layout.height, p.expires), (True, 92, 0))
        self.show("b", activity.QUESTION)
        self.assertEqual(p.layout.hit(185, 79), "read")
        self.assertEqual(p.layout.hit(185, 105), "nextAlert")
        canvas = Mock()
        floatpaint._alert(canvas, Mock(), p.layout, "", p.alert, 1)
        self.assertIn("private body", [c.args[0] for c in canvas.text.call_args_list])
        p.receive("settings", ("demo", notices.settings(dict(preview=False))))
        self.assertFalse(p.layout.question)
        self.assertEqual(p.layout.hit(185, 79), "nextAlert")
        p.receive("questionPreview", note)
        self.assertFalse(p.alert[0].text or p.alerts[0][0].text)
        self.assertEqual(p.expires, 0)

    def test_long_previews_end_visibly_at_a_word_or_character_boundary(self):
        fit = floatpaint._fit_preview
        self.assertEqual(fit("短问题？", lambda s: len(s) <= 4), "短问题？")
        self.assertEqual(fit("这句话放不下", lambda s: len(s) <= 4), "这句话…")
        self.assertEqual(fit("Keep the sidebar?", lambda s: len(s) <= 13), "Keep the…")
        self.assertEqual(fit("LongIdentifier", lambda s: len(s) <= 9), "LongIden…")
        self.assertEqual(floatpaint._question_lines("首页保留左侧栏，还是改成顶部导航？"),
                         "首页保留左侧栏，\n还是改成顶部导航？")

    def test_late_question_title_updates_only_the_matching_card_without_reopening(self):
        p = self.p
        self.full.return_value = False
        note = self.show("q", activity.QUESTION)
        second = self.show("b", activity.QUESTION)
        p.receive("questionPreview", replace(note, owner="someone-else", text="other"))
        self.assertEqual(p.alert[0], note)
        p.receive("questionPreview", replace(second, text="which file?"))
        self.assertEqual(p.alerts[0][0].text, "which file?")
        p.receive("questionPreview", replace(note, text=""))
        self.assertFalse(p.layout.question)
        p.receive("questionPreview", note)
        self.assertTrue(p.layout.question)
        p.click("collapse")
        p.receive("questionPreview", note)
        self.assertEqual((p.mode, p.alert), ("orb", None))

    def test_elapsed_refresh_only_when_displayed_minutes_change(self):
        p = self.p
        now = 1800000000
        rows = (sw.Item("a", "alpha", "m", "", "running", 0, since=now - 119),
                sw.Item("b", "beta", "m", "", "running", 0, activity=activity.QUESTION,
                        since=now - 3900))
        p.engine.floating_view = sw.View("demo", True, False, items=rows)
        with patch.object(sw.time, "time", return_value=now) as clock:
            p.click("expand")
            p.refresh()
            self.assertEqual(p.view.running, 1)
            self.assertEqual(p.layout.elapsed, ("运行 1 分钟", "1 小时 5 分"))
            self.assertEqual(p.layout.next_tick, now + 1)
            p.check_display()
            self.post.assert_not_called()
            clock.return_value += 1
            p.check_display()
            self.assertEqual(p.layout.elapsed[0], "运行 2 分钟")
            p.enter("orb")
            clock.return_value += 120
            p.check_display()
            self.post.assert_called_once()

    def test_just_one_silent_overview_of_pending_requests_and_distinct_turns(self):
        p = self.p
        p.check_display()
        self.full.assert_not_called()
        for kind in (notices.PROGRESS, activity.FAILED, activity.INTERRUPTED):
            self.show("other", kind)
        self.assertFalse(p.deferred)
        p.check_display()
        self.full.assert_not_called()
        self.show()
        self.show()
        self.show(turn="second")
        self.show("b", activity.QUESTION)
        self.show("c", activity.PERMISSION)
        self.assertEqual((p.mode, len(p.deferred)), ("orb", 4))
        self.assertNotIn("private", repr(p.deferred))
        self.full.return_value = False
        p.check_display()
        self.assertIsNone(p.alert)
        self.full.return_value = True
        p.check_display()
        self.desktop()
        recap = p.alert[0]
        self.assertIsInstance(recap, notices.Recap)
        self.assertEqual((recap.waiting, p.remaining, p.expires), (2, 0, 0))
        self.assertEqual(p.view.completed, 0)  # A recap never increments the orb.
        self.assertFalse(p.deferred or p.alerts)
        for locale, title, expected in (("zh-CN", "全屏汇总", "待回应 2  ·  已完成 2"),
                                        ("en", "Full-screen recap", "2 waiting  ·  2 done")):
            tr = localization.Language.resolve(locale)
            layout = sw.Layout(sw.View(language=tr), mode="alert")
            canvas = Mock()
            floatpaint._alert(canvas, Mock(), layout, "", p.alert, 0)
            labels = [call.args[0] for call in canvas.text.call_args_list]
            self.assertIn(title, labels)
            self.assertIn(expected, labels)
            self.assertNotIn("private", repr(labels))
        self.desktop()
        self.post.assert_called_once()
        p.u.SetForegroundWindow.assert_not_called()
        p._submit.assert_not_called()
        p.click("collapse")
        self.full.reset_mock()
        self.desktop()
        self.full.assert_not_called()
        self.assertEqual(p.mode, "orb")

    def test_native_reads_and_answers_before_return_leave_nothing_to_show(self):
        p = self.p
        self.show()
        self.show("b", activity.QUESTION)
        for tid in ("a", "b"):
            p.receive("read", ("demo", (tid, {"t"})))
        self.assertEqual(len(p.deferred), 1)  # Reading a question is not answering it.
        p.receive("settled", ("demo", ("b", "t")))
        self.desktop()
        self.assertEqual((p.mode, p.alert, p.recap_prefs), ("orb", None, None))
        self.post.assert_not_called()

    def test_recap_tracks_answers_and_read_boundaries_while_visible(self):
        p = self.p
        self.show("q", activity.QUESTION)
        self.show(turn="first")
        self.show(turn="second")
        self.desktop()
        p.receive("read", ("demo", ("a", {"first"})))
        p.receive("settled", ("demo", ("q", "old")))
        self.assertEqual((len(p.alert[0].signals), p.remaining), (2, 0))
        p.receive("settled", ("demo", ("q", "t")))
        self.assertEqual((p.alert[0].waiting, p.remaining), (0, 6))
        p.receive("read", ("demo", ("a", {"second"})))
        self.assertEqual(p.mode, "orb")

    def test_modes_and_settings_apply_to_hidden_and_visible_cards(self):
        p = self.p
        self.show(quiet="always")
        self.desktop()
        self.assertFalse(p.deferred or p.alert)
        self.full.return_value = True
        self.show(quiet="never")
        p.check_display()
        self.assertIsInstance(p.alert[0], notices.Notice)
        p.click("collapse")
        self.show("q", activity.PERMISSION)
        self.show()
        p.receive("settings", ("demo", notices.settings(dict(updates=False, seconds=10))))
        self.desktop()
        self.assertEqual((p.alert[0].waiting, p.remaining), (0, 10))
        p.receive("settings", ("demo", notices.settings(dict(quiet="always"))))
        self.assertEqual(p.mode, "orb")
        for config in (dict(enabled=False), dict(overrides={"a": "off"}), dict(quiet="never")):
            self.full.return_value = True
            self.show()
            p.receive("settings", ("demo", notices.settings(config)))
            self.desktop()
            self.assertIsNone(p.alert)

    def test_clear_count_leaves_questions_and_account_changes_cancel_pending_ui_work(self):
        p = self.p
        self.show()
        self.show("b", activity.PERMISSION)
        old_watch = p._watch
        p.receive("countsCleared", ("demo", None))
        self.assertEqual({s.tid for s in p.deferred}, {"b"})
        p.receive("reset", "demo")
        self.show("other")
        self.full.return_value = False
        p.receive("screen", old_watch)
        self.assertIsNone(p.alert)
        p.receive("restrict", ("another", set()))
        self.assertTrue(p.deferred)
        p.receive("restrict", ("demo", {"other"}))
        self.desktop()
        p.receive("countsCleared", ("demo", None))
        self.assertEqual(p.mode, "orb")

    def test_orb_visit_and_dismissal_do_not_replay(self):
        for action in ("forget", "restrict", "dismiss", "expand"):
            self.full.return_value = True
            self.show()
            if action == "expand":
                self.p.click("expand")
                self.p.click("collapse")
            elif action == "dismiss":
                self.p.receive("dismiss", "demo")
            else:
                self.p.receive(action, ("demo", {"b"} if action == "restrict" else "a"))
            self.desktop()
            self.assertFalse(self.p.deferred or self.p.alert)

    def test_full_screen_hides_open_card_and_preserves_still_pending_queue(self):
        p = self.p
        self.full.return_value = False
        self.show("q", activity.QUESTION)
        self.show("a")
        self.full.return_value = True
        p.check_display()
        self.assertEqual((p.mode, len(p.deferred)), ("orb", 2))
        self.full.return_value = False
        p.check_display()
        self.show("b")
        self.show("a", notices.PROGRESS)
        p.check_display()
        self.assertEqual(len(p.alert[0].signals), 3)
        self.assertFalse(p.alerts)

    def test_delayed_ui_event_cannot_interrupt_another_fullscreen_session_or_drag(self):
        p = self.p
        self.show()
        p.receive("screen", p._watch)
        self.assertIsNone(p.alert)
        p.dragged = True
        self.desktop()
        self.assertIsNone(p.alert)
        p.dragged = False
        p.check_display()
        self.assertIsInstance(p.alert[0], notices.Recap)
        p.click("read")
        p._submit.assert_called_once_with(compact=False)
        p.engine.floating_view = sw.View("demo", True, True, counts=(2, 0))
        p.refresh()  # An in-flight badge update must not consume the target page.
        entries = tuple(sw.Item(i, i, "", "", "completed", 1) for i in "bcdefga")
        p.engine.floating_view = sw.View("demo", True, False, items=entries)
        p.refresh()
        self.assertEqual((p.mode, p.layout.page), ("list", 1))

    def test_mouse_leave_promotes_question_behind_manual_card(self):
        p = self.p
        self.full.return_value = False
        done = self.show(seconds=0)
        p.hover = "read"
        question = self.show("b", activity.QUESTION)
        self.assertIs(p.alert[0], done)
        p.handle(fw._LEAVE, 0, 0)
        self.assertIs(p.alert[0], question)
        self.assertEqual(p.expires, 0)
        p.receive("settled", ("demo", ("b", "t")))
        self.assertIs(p.alert[0], done)

    def test_cancelled_drag_releases_waiting_request_without_activating_either_card(self):
        p = self.p
        self.full.return_value = False
        done = self.show(seconds=0)
        p.hover = p.pressed = "read"
        question = self.show("b", activity.PERMISSION)
        p.handle(fw._LEAVE, 0, 0)
        self.assertIs(p.alert[0], done)
        p.handle(fw._CANCEL, 0, 0)
        self.assertIs(p.alert[0], question)
        self.assertEqual(p.expires, 0)
        p._submit.assert_not_called()
