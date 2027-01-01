"""Only synthetic public events. No real sessions, files, sound or network."""
import unittest
from unittest.mock import Mock, patch

import activity
import notices
import receipts


def reply(key, text, *, standalone=True, phase="final_answer", turn="root"):
    item = dict(id=key, type="AgentMessage", phase=phase, content=[dict(type="Text", text=text)])
    if standalone:
        item["delivery"] = "async"
    return dict(type="item_completed", turn_id=turn, item=item)


def end(text="done"):
    return dict(type="task_complete", turn_id="root", last_agent_message=text)


class ReplyAlerts(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="one", title="Example", turn_id="root", cwd=r"C:\work",
                        status="running", reasoning_effort="persistent")
        self.config = notices.settings(dict(links=True, stages=True))
        self.post = Mock()
        self.full = Mock(return_value=True)
        self.box = notices.Inbox(self.post, self.full)
        self.box.reset("profile")
        self.box.restrict(["one"])
        self.box.observe(self.row, 80, self.config)
        self.post.reset_mock()
        self.clock = self.enterContext(patch.object(notices.time, "monotonic", return_value=100.0))

    def feed(self, *items, read=None):
        offset = self.row["scanned"] + len(items)
        with patch.object(notices.history, "notice_events", return_value=items) as fetch:
            result = self.box.observe(self.row, offset, self.config, read)
            if not items:
                fetch.assert_not_called()
            return result

    @property
    def shown(self):
        return [c.args[1] for c in self.post.call_args_list if c.args[0] == "show"]

    @property
    def kinds(self):
        return [n.kind for n, _, _ in self.shown]

    def test_explicit_persistent_reply_is_not_commentary_a_question_or_an_end(self):
        self.assertFalse(self.feed(reply("p", "Checking files", standalone=False, phase="commentary"),
                                   reply("f", "ordinary final", standalone=False)))
        self.clock.return_value += 10
        self.assertFalse(self.feed())
        self.assertTrue(self.feed(reply("s", "Version one is ready.")))
        self.assertFalse(self.feed(reply("s", "Version one is ready.")))
        self.assertEqual(self.kinds, [notices.STAGE])
        note, prefs, expand = self.shown[0]
        self.assertFalse(expand or prefs.get("lightOnly") or note.pinned)
        self.assertEqual(note.summary(False)["text"], "")
        self.assertEqual((self.row["completed"], self.row["signals"]), (0, 0))
        self.assertFalse(self.feed(end("everything is done")))
        self.assertTrue(self.shown[-1][1]["lightOnly"])
        self.assertEqual((self.row["completed"], self.row["signals"]), (1, 1))

    def test_question_and_private_records_never_trigger_these_switches(self):
        q = reply("q", "https://example.org/private")
        q["item"]["questions"] = [dict(title="Open this?", options=["https://example.org/"])]
        self.assertFalse(self.feed(q))
        self.assertEqual(self.kinds, [activity.QUESTION])
        self.assertTrue(self.shown[0][1]["lightOnly"])
        self.assertFalse(self.feed(dict(type="user_message", message="https://example.org/"),
                                   dict(type="agent_message", phase="analysis", message="https://example.org/"),
                                   dict(type="function_call", arguments="https://example.org/"),
                                   dict(reply("s", "https://example.org/", turn="child"), parent_turn_id="root")))
        self.assertEqual(self.kinds, [activity.QUESTION])
        self.assertEqual(self.row["completed"], 0)

    def test_web_files_and_links_in_progress_match_the_existing_reader(self):
        self.config.update(stages=False)
        self.row.update(reasoning_effort="high")
        self.assertFalse(self.feed(reply("plain", "Nothing here."),
                                   reply("thread", "codex://threads/00000000-0000-0000-0000-000000000000"),
                                   reply("code", "~~~\nhttps://example.org/\n~~~"),
                                   reply("bad", "[invalid](javascript:abc)"),
                                   reply("outside", "[no](../secret.txt)")))
        for i, text in enumerate(("See [report](reports/check.pdf).", r"C:\work\out.xlsx",
                                  "[One](https://example.org/a) and [Two](https://example.org/b)")):
            self.assertTrue(self.feed(reply(str(i), text, phase="commentary", standalone=False)))
        self.assertEqual(self.kinds, [notices.LINK] * 3)
        self.assertEqual(self.row["signals"], 0)

    def test_tail_link_in_long_reply_merges_with_terminal_and_skips_fenced_examples(self):
        self.config["stages"] = False
        text = "x" * 70000 + "\n[Open](result.pdf)"
        self.assertFalse(self.feed(reply("sample", "~~~\n" + text + "\n~~~")))
        self.assertTrue(self.feed(reply("posted", text)))
        self.assertFalse(self.feed(end(text)))
        self.assertEqual(self.kinds, [notices.LINK])
        self.assertEqual(self.box.recent[0].kind, notices.LINK_DONE)
        self.assertEqual(self.row["signals"], 1)

    def test_one_reply_matching_multiple_preferences_produces_one_card(self):
        self.config["mode"] = "A"
        text = "[One](https://example.org) [Two](result.txt)"
        self.assertTrue(self.feed(reply("s", text), reply("s", text)))
        self.assertTrue(self.feed(reply("p", text + " now", phase="commentary", standalone=False)))
        self.assertEqual(self.kinds, [notices.LINK, notices.LINK])
        self.assertEqual(len(self.box.recent), 2)
        self.assertTrue(all(not prefs.get("lightOnly") for _, prefs, _ in self.shown))
        self.assertFalse(self.feed(dict(type="agent_message", phase="commentary", message="working")))
        self.assertEqual(self.kinds[-1], notices.PROGRESS)
        self.assertTrue(self.shown[-1][1]["lightOnly"])

    def test_same_batch_end_with_links_is_one_completion_even_with_no_final_item(self):
        text = "[result](output.pdf)"
        self.assertTrue(self.feed(reply("s", text, standalone=False), end(text), end(text)))
        self.assertEqual(self.kinds, [notices.LINK_DONE])
        self.assertEqual((self.row["completed"], self.row["signals"]), (1, 1))
        self.assertFalse(self.shown[0][1].get("lightOnly"))
        self.box.reconcile(self.row, receipts.Boundary(None, "root"))
        self.assertEqual((self.row["completed"], self.row["signals"]), (1, 0))
        self.assertFalse(self.box.recent)

    def test_terminal_in_next_poll_consumes_possible_link_without_first_popping(self):
        self.assertFalse(self.feed(reply("f", "https://example.org", standalone=False)))
        self.assertFalse(self.kinds)
        self.clock.return_value += 2
        self.assertTrue(self.feed(end("")))
        self.assertFalse(self.feed())
        self.assertEqual(self.kinds, [notices.LINK_DONE])
        self.assertEqual(self.row["signals"], 1)

    def test_delayed_link_and_late_echo_keep_key_without_another_chime(self):
        text = "https://example.org"
        self.assertFalse(self.feed(reply("f", text, standalone=False)))
        self.assertFalse(self.feed())
        self.clock.return_value += 2
        self.assertTrue(self.feed())
        key = self.shown[0][0].key
        self.assertEqual(self.kinds, [notices.LINK])
        self.assertFalse(self.feed(end(text)))
        self.assertEqual(self.kinds, [notices.LINK])
        self.assertEqual(self.box.find(key).kind, notices.LINK_DONE)
        self.post.assert_any_call("promote", self.box.find(key))
        self.assertEqual(self.row["signals"], 1)

    def test_muting_before_release_cancels_pending_link(self):
        self.assertFalse(self.feed(reply("f", "[A](a.md)", standalone=False)))
        self.box.apply_settings({"one": self.row}, notices.settings())
        self.clock.return_value += 2
        self.assertFalse(self.feed())
        self.assertFalse(self.shown)

    def test_stage_requires_persistent_and_its_own_switch(self):
        self.row["reasoning_effort"] = "high"
        self.assertFalse(self.feed(reply("one", "done")))
        self.row["reasoning_effort"] = "persistent"
        self.config["stages"] = False
        self.assertFalse(self.feed(reply("two", "done again")))
        self.assertFalse(self.shown)
        self.config.update(stages=True, links=False)
        self.assertTrue(self.feed(reply("three", "https://example.org/")))
        self.assertEqual(self.kinds, [notices.STAGE])
        self.assertFalse(self.feed(end("")))
        self.assertEqual(self.kinds[-1], notices.COMPLETE)

    def test_always_quiet_session_overrides_global_pause_and_read_receipts_win(self):
        self.config.update(quiet="always")
        self.assertFalse(self.feed(reply("q", "quiet"), reply("l", "[x](out.md)")))
        self.assertTrue(all(prefs.get("lightOnly") for _, prefs, _ in self.shown))
        self.config.update(quiet="auto", overrides={"one": "B"})
        self.assertFalse(self.feed(reply("r", "finished [report](out.md)")))
        self.config.update(overrides={"one": "off"})
        self.assertFalse(self.feed(reply("t", "[quiet](out.md)")))
        self.config.update(enabled=False, overrides={})
        self.assertFalse(self.feed(reply("off", "stage")))
        self.config.update(enabled=True)
        self.assertFalse(self.feed(reply("read", "[already read](a.md)"),
                                   read=receipts.Boundary(None, "root")))
        self.assertEqual(len(self.shown), 2)
        self.assertFalse(self.box.recent)

    def test_non_link_end_and_disabled_request_display_do_not_leak_special_text(self):
        self.config.update(updates=False)
        q = reply("q", "https://example.org/private")
        q["item"]["questions"] = [dict(title="A question")]
        self.assertFalse(self.feed(q, end("")))
        self.assertEqual(self.kinds, [notices.COMPLETE])
        self.assertNotIn("private", repr(self.shown))

    def test_completed_link_without_prior_text_respects_completion_only_override(self):
        self.config["overrides"] = {"one": "B"}
        self.assertFalse(self.feed(end("https://example.org/")))
        self.assertEqual(self.kinds, [notices.COMPLETE])
        self.assertTrue(self.shown[0][1]["lightOnly"])
        self.assertEqual(self.row["signals"], 1)
