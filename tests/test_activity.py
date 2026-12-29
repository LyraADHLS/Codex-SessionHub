"""Read only synthetic event fragments. Do not dispatch anything to Codex."""
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

import activity
import history
import notices
import receipts


def record(kind, **payload):
    return dict(type=kind, **payload)


def call(key, name=activity.ASYNC):
    return record("function_call", name=name, call_id=key, status="completed",
                  arguments='{"private":"do not display"}')


def result(key, accepted=True):
    return record("function_call_output", call_id=key, output=json.dumps({"accepted": accepted}))


def reply(key):
    data = [dict(questionItemId=json.dumps([activity.ASYNC, key, 0]), answer="private")]
    text = "<send_user_message_question_reply>\n" + json.dumps(data) + "\n</send_user_message_question_reply>"
    return record("item_completed", turn_id="main", item=dict(type="UserMessage",
                  content=[dict(type="Text", text=text)]))


def stream(events):
    output = BytesIO()
    for p in events:
        category = "response_item" if p["type"].startswith("function_") else "event_msg"
        output.write(json.dumps({"type": category, "payload": p}).encode() + b"\n")
    output.seek(0)
    return output


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.notify, self.fullscreen = Mock(), Mock(return_value=False)
        self.inbox = notices.Inbox(self.notify, self.fullscreen)
        self.inbox.reset("user")
        self.inbox.restrict(["room"])
        self.row = dict(id="room", title="demo", turn_id="main", status="running")
        self.config = notices.settings()
        self.inbox.observe(self.row, 10, self.config)
        self.notify.reset_mock()

    def append(self, *events, boundary=None):
        def read(tid, owner, start, end, *, requests=()):
            data = stream(events)
            for payload, _ in history._events(data, data.getbuffer().nbytes, {"skipped": 0},
                    history.EVENT_TYPES + activity.EVENTS + (b'"task_failed"', b'"turn_aborted"'),
                    signals=True, requests=requests):
                yield payload
        with patch.object(history, "notice_events", side_effect=read):
            return self.inbox.observe(self.row, self.row["scanned"]+1, self.config, boundary)

    def shown(self):
        return [c.args[1] for c in self.notify.call_args_list if c.args[0] == "show"]

    def test_separate_appends_match_only_the_accepted_question_and_its_answer(self):
        self.assertFalse(self.append(call("first")))
        self.assertFalse(self.append(result("other"), call("unrelated", "other_tool")))
        self.assertEqual(self.shown(), [])
        self.assertFalse(self.append(result("first")))
        note, cfg, expand = self.shown()[0]
        self.assertEqual((note.kind, note.text, note.turn_id), (activity.QUESTION, "", "main"))
        self.assertFalse(expand)
        self.assertTrue(note.summary(True)["native"])
        self.assertNotIn("private", repr(note.summary(True)))
        self.assertEqual(self.row["activity"], activity.QUESTION)
        self.assertEqual((self.row["completed"], self.row["signals"]), (0, 0))
        self.append(call("first"), result("first"), call("next"), result("next"))
        self.append(reply("first"))
        self.assertEqual(len(self.shown()), 1)
        self.assertEqual(self.row["activity"], activity.QUESTION)
        self.append(reply("next"))
        self.assertFalse(self.inbox.recent)
        self.assertFalse(self.row["activity"])
        self.notify.assert_any_call("settled", ("user", ("room", "main")))
        self.append(call("next"), result("next"))
        self.assertEqual(len(self.shown()), 1)

    def test_quotes_rejected_calls_and_already_answered_questions_are_silent(self):
        self.config["preview"] = True
        self.append(record("agent_message", phase="final_answer", message="请确认。测试失败后已修好。"),
                    call("unrelated", "run_command"), result("unrelated"),
                    call("rejected"), result("rejected", False), call("bad"), result("bad", "true"),
                    call("immediate"), result("immediate"), reply("immediate"))
        self.assertFalse(self.inbox.recent)
        self.assertFalse(self.shown())
        self.fullscreen.assert_not_called()

    def test_terminal_and_rollback_supersede_transient_question_and_keep_totals(self):
        self.append(call("q"), result("q"))
        self.assertTrue(self.append(record("task_complete", turn_id="main", last_agent_message="ready")))
        self.assertEqual([n.kind for n in self.inbox.recent], [notices.COMPLETE])
        self.assertEqual(self.row["signals"], 1)
        self.append(record("task_started", turn_id="other"), call("other"), result("other"),
                    record("thread_rolled_back", num_turns=1))
        self.assertFalse(self.inbox.recent)
        self.assertEqual(self.row["completed"], 1)
        self.assertFalse(self.row["activity"])

    def test_approval_metadata_omits_body_and_remains_out_of_the_transcript(self):
        event = record("exec_approval_request", call_id="ask", turn_id="main", command="private")
        data = stream([event, call("also-private"), result("also-private")])
        self.assertEqual(list(history._events(data, len(data.getvalue()), {"skipped": 0})), [])
        self.append(event)
        self.assertEqual(self.inbox.recent[0].kind, activity.PERMISSION)
        self.assertNotIn("private", repr(self.inbox.recent[0]))
        self.append(record("function_call_output", call_id="ask", output="private"))
        self.assertFalse(self.inbox.recent)

    def test_no_child_failed_retry_cancel_or_unknown_end_in_status_count(self):
        self.append(record("task_started", turn_id="child", root_turn_id="main"),
                    call("hidden"), result("hidden"), record("task_failed", turn_id="child"),
                    record("turn_aborted", turn_id="cancelled", status="canceled"),
                    record("task_failed", turn_id="main", will_retry=True),
                    record("task_failed", error="private"))
        self.assertFalse(self.shown())
        self.assertFalse(self.append(record("task_failed", turn_id="main", error="private"),
                                     record("task_failed", turn_id="main", error="private")))
        self.assertFalse(self.append(record("turn_aborted", turn_id="next")))
        self.assertEqual([n.kind for n, _, _ in self.shown()], [activity.FAILED, activity.INTERRUPTED])
        self.assertEqual((self.row["completed"], self.row["signals"]), (0, 0))
        self.assertNotIn("private", repr(self.shown()))

    def test_muting_and_explicit_completion_only_allow_no_new_status_cards(self):
        for cfg in (dict(enabled=False), dict(updates=False), dict(overrides={"room":"B"}),
                    dict(overrides={"room":"off"})):
            self.config = notices.settings(cfg)
            self.append(call("a"), result("a"), record("task_failed", turn_id=str(cfg)))
        self.assertFalse(self.shown())
        self.config = notices.settings()
        self.append(call("b"), result("b"))
        self.inbox.apply_settings({"room":self.row}, notices.settings(dict(updates=False)))
        self.assertFalse(self.inbox.recent)
        self.assertFalse(self.row["activity"])
        self.assertTrue(self.append(record("task_complete", turn_id="main")))
        self.assertEqual(self.row["signals"], 1)

    def test_quiet_routing_checks_foreground_only_for_visible_new_events(self):
        self.fullscreen.return_value = True
        self.append(record("task_complete", turn_id="read"), boundary=receipts.Boundary(None, "read"))
        self.fullscreen.assert_not_called()
        self.assertFalse(self.append(record("task_complete", turn_id="m"),
                                     record("task_complete", turn_id="n")))
        self.fullscreen.assert_called_once_with()
        self.assertTrue(all(config["lightOnly"] for _, config, _ in self.shown()))
        self.assertNotIn("lightOnly", self.config)
        self.config["quiet"] = "never"
        self.assertTrue(self.append(record("task_complete", turn_id="normal")))
        self.assertNotIn("lightOnly", self.shown()[-1][1])
        self.config["quiet"] = "always"
        self.assertFalse(self.append(record("task_complete", turn_id="quiet")))
        self.fullscreen.assert_called_once_with()
        self.assertEqual((self.row["completed"], self.row["signals"]), (5, 4))
        self.assertEqual(len(self.inbox.recent), 4)

    def test_unsupported_setting_values_rejected(self):
        for value in ({"quiet":True}, {"quiet":"on"}, {"updates":1}, {"lightOnly":True}):
            with self.assertRaises(ValueError):
                notices.settings(value, strict=True)
