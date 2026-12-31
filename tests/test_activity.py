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


def question_item(key):
    return record("item_completed", turn_id="main", item=dict(
        type="AgentMessage", id=key, delivery="async", phase="final_answer",
        questions=[{"title": "private question", "options": ["one", "two"]}],
        content=[dict(type="Text", text="private question")]))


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

    def test_preview_uses_only_public_title_and_is_cleared_when_disabled(self):
        self.config["preview"] = True
        event = question_item("ask")
        event["item"]["questions"][0]["question"] = "private non-title field"
        event["item"]["questions"][0]["title"] = "  选择哪一版？\n\u202e "
        self.append(call("ask"), event, result("ask"))
        note, _, _ = self.shown()[0]
        self.assertEqual(note.text, "选择哪一版？")
        self.assertNotIn("private", repr(note))
        self.assertEqual(note.summary(False)["text"], "")
        self.assertEqual(note.summary(True)["text"], note.text)
        self.inbox.apply_settings({"room": self.row}, notices.settings())
        self.assertEqual(self.inbox.find(note.key).text, "")
        self.assertFalse(self.inbox.cursors["room"].requests.titles)
        self.assertEqual(self.row["activity"], activity.QUESTION)

    def test_delayed_title_updates_same_key_and_next_pending_question_replaces_it(self):
        self.config["preview"] = True
        self.append(call("ask"), result("ask"))
        note = self.shown()[0][0]
        self.assertEqual(note.text, "")
        question = question_item("ask")
        question["item"]["questions"][0]["title"] = "First?"
        self.append(question)
        amended = self.inbox.find(note.key)
        self.assertEqual(amended.text, "First?")
        self.notify.assert_any_call("questionPreview", amended)
        question = question_item("another")
        question["item"]["questions"][0]["title"] = "Second?"
        self.append(question)
        self.assertEqual(self.inbox.find(note.key).text, "First?")
        self.append(reply("ask"))
        self.assertEqual(self.inbox.find(note.key).text, "Second?")
        self.assertEqual(len(self.shown()), 1)
        self.append(reply("another"))
        self.assertIsNone(self.inbox.find(note.key))

    def test_direct_question_and_permission_have_distinct_preview_rules(self):
        self.config["preview"] = True
        self.append(record("request_user_input", call_id="direct", turn_id="main",
                           questions=[{"header": "private", "question": "Use the blue cover?",
                                       "options": ["private"]}], arguments="private"))
        self.assertEqual(self.inbox.recent[0].text, "Use the blue cover?")
        self.append(record("function_call_output", call_id="direct", output="private"))
        self.append(record("request_permissions", call_id="approve", turn_id="main",
                           questions=[{"title": "private"}], command="private"))
        self.assertEqual(self.inbox.recent[0].text, "")
        self.assertNotIn("private", repr(self.shown()))
        self.assertEqual(len(activity.question_title(dict(questions=[dict(title="x"*500)]))), 160)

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

    def test_public_question_is_enough_and_call_item_ack_deduplicate_across_scans(self):
        self.append(call("q"))
        self.append(question_item("q"))
        self.assertEqual([n.kind for n, _, _ in self.shown()], [activity.QUESTION])
        self.append(result("q"))
        self.append(question_item("q"))
        self.assertEqual(len(self.shown()), 1)
        self.assertNotIn("private", repr(self.shown()))
        self.append(reply("q"))
        self.assertFalse(self.inbox.recent)
        self.append(question_item("q"))
        self.assertFalse(self.inbox.recent)
        self.append(question_item("next"))
        self.assertEqual(len(self.shown()), 2)
        self.append(reply("next"), question_item("third"))
        self.assertEqual(len(self.shown()), 3)
        self.assertEqual(len(self.inbox.recent), 1)
        self.assertEqual(self.inbox.recent[0].key, self.shown()[-1][0].key)
        self.append(reply("third"))
        self.assertFalse(self.inbox.recent)

    def test_ignore_unstructured_child_and_immediately_settled_cards(self):
        for field, bad in (("delivery", "other"), ("id", ""), ("questions", []),
                           ("questions", [{"title":""}]), ("questions", ["example"])):
            item = question_item("ignored")
            item["item"][field] = bad
            self.append(item)
        self.append(dict(question_item("child"), turn_id="sub", root_turn_id="main"))
        self.append(call("q"), question_item("q"), result("q"), reply("q"))
        self.assertFalse(self.shown())
        self.assertFalse(self.inbox.recent)

    def test_read_is_not_an_answer_but_a_response_retracts_the_live_card(self):
        self.config["mode"] = "A"
        seen = receipts.Boundary(None, "main")
        self.append(record("agent_message", message="working", phase="commentary"),
                    question_item("q"), boundary=seen)
        self.assertEqual([n.kind for n, _, _ in self.shown()], [activity.QUESTION])
        self.inbox.reconcile(self.row, seen)
        self.assertEqual(self.row["activity"], activity.QUESTION)
        self.assertEqual((self.row["completed"], self.row["signals"]), (0, 0))
        self.append(reply("q"), boundary=seen)
        self.assertFalse(self.row["activity"])
        self.assertFalse(self.inbox.recent)
        self.append(record("task_complete", turn_id="main"), boundary=seen)
        self.assertEqual((self.row["completed"], self.row["signals"]), (1, 0))
        self.assertEqual(len(self.shown()), 1)

    def test_typed_reply_only_retires_a_single_question_not_an_approval(self):
        user = record("item_completed", turn_id="main", item=dict(
            type="UserMessage", client_id="client", content=[dict(type="text", text="direct reply")]))
        self.append(question_item("q"))
        self.append(dict(user, item=dict(user["item"], client_id=None)))
        self.assertEqual(self.row["activity"], activity.QUESTION)
        self.append(user)
        self.assertFalse(self.inbox.recent)
        self.append(record("request_permissions", turn_id="main", call_id="p"))
        self.append(user, reply("p"))
        self.assertEqual(self.row["activity"], activity.PERMISSION)
        self.append(result("p", False))
        self.assertFalse(self.row["activity"])
        self.append(question_item("a"), question_item("b"), user)
        self.assertEqual(self.row["activity"], activity.QUESTION)
        self.append(reply("a"), reply("b"))
        self.assertFalse(self.row["activity"])

    def test_long_lived_request_can_still_be_opened_after_progress_overflow(self):
        self.config["mode"] = "A"
        self.append(question_item("q"))
        note = self.inbox.recent[0]
        for i in range(notices.LIMIT + 5):
            self.append(record("agent_message", message=str(i), phase="commentary"))
        self.assertEqual(len(self.inbox.recent), notices.LIMIT)
        self.assertIs(self.inbox.find(note.key), note)
        self.append(reply("q"))
        self.assertIsNone(self.inbox.find(note.key))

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
