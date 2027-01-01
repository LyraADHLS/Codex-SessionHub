"""Notification behavior with synthetic public events and no desktop or network."""
import unittest
from unittest.mock import Mock, patch

import notices


def item(key, text, phase="final_answer", turn="t1"):
    return dict(type="item_completed", turn_id=turn,
                item=dict(type="AgentMessage", id=key, phase=phase,
                          content=[dict(type="Text", text=text)]))


def complete(turn="t1", text="done"):
    return dict(type="task_complete", turn_id=turn, last_agent_message=text)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="room", title="Example", turn_id="t1", status="running")
        self.cursor = notices.Cursor(100, self.row)
        self.notify = Mock()
        self.box = notices.Inbox(self.notify)
        self.box.reset("account")
        self.box.restrict(["room"])
        self.config = notices.settings({"mode": "A"})

    def parse(self, mode, *events):
        return [(kind, text) for kind, text, _ in self.cursor.parse(events, mode, self.row)]

    def test_defaults_overrides_pause_and_validation(self):
        c = notices.settings()
        self.assertEqual(c, dict(mode="B", seconds=6, enabled=True, corner="br",
                                 preview=False, overrides={}, updates=True, quiet="auto",
                                 links=False, stages=False))
        c["overrides"] = {"room": "A", "quiet": "off"}
        self.assertEqual([notices.mode_for(c, i) for i in ("room", "quiet", "new")],
                         ["A", "off", "B"])
        c["enabled"] = False
        self.assertEqual(notices.mode_for(c, "room"), "off")
        for invalid in (None, 1, {"seconds": False}, {"seconds": 2}, {"corner": "x"},
                        {"preview": 1}, {"links": 1}, {"stages": "false"}, {"mode": "AB"}, {"enabled": "true"},
                        {"overrides": {"room": 1}}, {"not_a_setting": 3}):
            with self.assertRaises(ValueError):
                notices.settings(invalid, strict=True)
            self.assertEqual(notices.settings(invalid), notices.settings())

    def test_only_published_commentary_is_progress_and_never_a_completion(self):
        self.assertEqual(self.parse("A",
            dict(type="user_message", message="request"),
            dict(type="item_completed", item=dict(type="ToolResult", content="never")),
            dict(type="agent_message", phase="analysis", message="never"),
            dict(type=["invalid"]), item("p", "working", "commentary"),
            dict(type="agent_message", message="working"), item("q", "draft")),
            [("实时进度", "working")])
        self.assertFalse(self.parse("A", item("q", "draft"), item("r", "still working")))
        self.assertEqual(self.cursor.completed, 0)
        self.assertEqual(self.parse("A", complete(), complete()), [("任务完成", "done")])
        self.assertEqual(self.cursor.completed, 1)
        self.assertEqual(self.parse("A", dict(type="task_started", turn_id="t2"),
                                    item("q2", "done", turn="t2"), complete("t2")),
                         [("任务完成", "done")])
        self.assertEqual(self.cursor.completed, 2)

    def test_progress_off_still_gets_exactly_one_completion(self):
        self.assertFalse(self.parse("B", item("p", "checking", "commentary"), item("q", "done")))
        self.assertEqual(self.parse("B", complete(text=""), complete(),
                                    dict(type="turn_aborted", turn_id="t2"),
                                    dict(type="turn_failed", turn_id="t3")),
                         [("任务完成", "done")])
        self.assertFalse(self.parse("B", dict(type="turn_complete", turn_id="t2")))
        self.assertEqual(self.cursor.completed, 1)

    def test_failures_retries_and_missing_identity_do_not_signal_success(self):
        for mode in ("A", "B", "off"):
            self.assertFalse(self.parse(mode, dict(type="error", message="private"),
                dict(type="error", will_retry=True), dict(type="task_complete", turn_id=" "),
                dict(type="turn_complete", last_agent_message="orphan"),
                dict(complete("bad"), status="failed"), dict(complete("cancel"), success=False),
                dict(complete("retry"), will_retry=True),
                dict(type="task_failed", turn_id="a"), complete("a"),
                dict(type="turn_cancelled", turn_id="b"), complete("b")))
        self.assertEqual(self.cursor.completed, 0)
        self.assertEqual(self.parse("A", complete("retry")), [("任务完成", "done")])

    def test_start_during_task_ignores_old_text_and_counts_the_later_end(self):
        self.cursor = notices.Cursor(110, dict(self.row, reply_kind="assistant", preview="old"))
        self.assertEqual(self.parse("A", complete(text="")), [("任务完成", "任务已完成。")])
        self.cursor = notices.Cursor(140, dict(self.row, status="completed"))
        self.assertFalse(self.parse("B", complete()))
        self.assertEqual(self.cursor.completed, 0)

    def test_only_the_root_task_can_finish_persistent_work(self):
        self.assertFalse(self.parse("A", dict(type="task_started", turn_id="root"),
            dict(type="task_started", turn_id="a", root_turn_id="root"),
            item("z", "child", "commentary", "a"), complete("a"),
            dict(complete("b"), root_turn_id="root"),
            dict(type="turn_started", turn_id="c", turn_attribution={"parent_turn_id":"root"}),
            dict(type="turn_complete", turn_id="c")))
        self.assertEqual(self.cursor.completed, 0)
        self.assertEqual(self.parse("A", dict(complete("root"), root_turn_id="root"),
                                    dict(type="turn_complete", turn_id="root")),
                         [("任务完成", "done")])
        self.assertEqual(self.cursor.completed, 1)

    def test_batch_limit_never_truncates_count_or_reintroduces_old_completions(self):
        self.assertFalse(self.parse("off", *(complete(str(n)) for n in range(350))))
        self.assertFalse(self.parse("A", complete("0"), complete("349")))
        self.assertEqual(self.cursor.completed, 350)

    def test_cursor_baseline_silence_and_log_rotation(self):
        def observe(end):
            return self.box.observe(self.row, end, self.config)
        with patch.object(notices.history, "notice_events", return_value=[item("p", "new", "commentary")]) as read:
            self.assertFalse(observe(None))
            self.assertFalse(observe(100))
            self.assertFalse(observe(100))
            self.config["enabled"] = False
            self.assertFalse(observe(150))
            self.config["enabled"] = True
            self.assertFalse(observe(150))
            read.assert_called_once_with("room", "account", 100, 150)
            read.reset_mock()
            read.return_value = [item("p2", "fresh", "commentary")]
            self.assertTrue(observe(180))
            self.assertFalse(observe(180))
            read.assert_called_once_with("room", "account", 150, 180)
            self.assertEqual(len(self.box.recent), 1)
            self.assertFalse(observe(60))
            self.assertFalse(self.box.recent)
            self.notify.assert_called_with("forget", ("account", "room"))

    def test_retry_transient_lock_and_purge_rolled_back_messages(self):
        self.box.observe(self.row, 100, self.config)
        reads = [OSError("busy"), [item("q", "old", "commentary")],
                 [item("a", "removed", "commentary"), dict(type="thread_rolled_back", num_turns=1),
                  item("b", "new", "commentary", turn="t2")]]
        with patch.object(notices.history, "notice_events", side_effect=reads) as read:
            self.assertFalse(self.box.observe(self.row, 150, self.config))
            self.assertTrue(self.box.observe(self.row, 150, self.config))
            self.assertEqual(read.call_args_list[0], read.call_args_list[1])
            self.assertTrue(self.box.observe(self.row, 190, self.config))
        self.assertEqual([n.text for n in self.box.recent], ["new"])
        self.notify.assert_any_call("forget", ("account", "room"))

    def test_recent_is_bounded_scoped_and_private_by_default(self):
        self.box.observe(self.row, 100, self.config)
        events = [item(str(i), "x"*7000 + str(i), "commentary") for i in range(80)]
        with patch.object(notices.history, "notice_events", return_value=events):
            self.assertTrue(self.box.observe(self.row, 1000, self.config))
        self.assertEqual(len(self.box.recent), 60)
        note = self.box.recent[0]
        self.assertIs(self.box.find(note.key), note)
        self.assertEqual(note.summary(False)["text"], "")
        self.assertLessEqual(len(note.summary(True)["text"]), 161)
        self.assertLessEqual(len(note.text), 6001)
        self.box.restrict([])
        self.assertFalse(self.box.recent)
        self.assertFalse(self.box.cursors)
        self.box.reset("other")
        self.assertIsNone(self.box.find(note.key))
        self.notify.assert_called_with("reset", "other")


if __name__ == "__main__":
    unittest.main()
