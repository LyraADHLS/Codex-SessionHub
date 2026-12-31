"""Synthetic Codex home. These tests never read the user's session files."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import engine
import threads
import history
import notices
import rounds
from account import fingerprint


def event(kind, **fields):
    return {"type": "event_msg", "payload": {"type": kind, **fields}}


class ThreadReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {"CODEX_HOME": temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.owner = fingerprint("user-one", "workspace-one")
        self.path = self.home / "sessions" / "rollout-example.jsonl"
        self.path.parent.mkdir()
        self.db = self.home / "state_5.sqlite"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TABLE threads (
                id TEXT, title TEXT, name TEXT, cwd TEXT, archived INTEGER, updated_at INTEGER,
                thread_source TEXT, creator_user_id TEXT, creator_account_id TEXT, rollout_path TEXT
            )""")
            for tid, source, archived, user in [
                ("example", "user", 0, "user-one"),
                ("private", "user", 0, "user-two"),
                ("child", "subagent", 0, "user-one"),
                ("review", "guardian_review", 0, "user-one"),
                ("old", "user", 1, "user-one"),
                ("unscoped", "user", 0, None),
            ]:
                db.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    tid, "first message", None, "project", archived, 123, source,
                    user, "workspace-one", str(self.path),
                ))
            db.commit()
        (self.home / "session_index.jsonl").write_text(
            '{"id":"example","thread_name":"first"}\n'
            '{"id":"example","thread_name":"newest"}\n', encoding="utf-8")
        self.append({"type": "session_meta", "payload": {
            "id": "example", "creator_user_id": "user-one", "creator_account_id": "workspace-one"
        }})

    def append(self, *records):
        with self.path.open("ab") as stream:
            for record in records:
                stream.write(json.dumps(record).encode() + b"\n")

    def read(self):
        return threads.inspect_thread("example", self.owner)

    def turn(self, before=None):
        return rounds.read_turn("example", self.owner, before)

    def test_running_time_uses_matching_root_start_even_across_restarts(self):
        start = int(time.time()) - 2400
        self.append(event("task_started", turn_id="main", started_at=start * 1000),
                    event("task_started", turn_id="child", parent_turn_id="main", started_at=start + 30),
                    event("agent_message", phase="commentary", turn_id="main", message="working"))
        self.assertEqual(self.read()["turn_started"], start)
        self.append(event("task_started", turn_id="later", started_at=0))
        self.assertFalse(self.read().get("turn_started"))
        self.append(dict(timestamp="2024-01-01T00:00:00Z", **event("turn_started", turn_id="now")))
        self.assertEqual(self.read()["turn_started"], 1704067200)

    def test_long_turn_start_falls_back_to_selected_index_and_never_to_file_mtime(self):
        start = int(time.time()) - 460
        self.append(event("task_started", turn_id="main", started_at=start))
        self.append(dict(type="response_item", payload={"type":"tool", "body":"x"*3072}),
                    event("agent_message", turn_id="main", message="working", phase="commentary"))
        with patch.object(threads, "TAIL_LIMIT", 1024):
            self.assertFalse(self.read().get("turn_started"))
            with closing(sqlite3.connect(self.home / "thread_history_1.sqlite")) as db:
                db.execute("CREATE TABLE thread_turns(thread_id TEXT, turn_id TEXT, started_at INTEGER)")
                db.executemany("INSERT INTO thread_turns VALUES (?,?,?)", [
                    ("other", "main", start + 2), ("example", "other", start + 1), ("example", "main", start)])
                db.commit()
            self.assertEqual(self.read()["turn_started"], start)

    def test_background_reuses_only_valid_unchanged_tails(self):
        self.append(event("task_started", turn_id="t"),
                    event("user_message", message="test"),
                    event("agent_message", message="first", phase="commentary"))
        cache = {}
        def poll():
            meta, rows = threads.poll_threads(self.owner, ["example"], cache)
            self.assertTrue(all("_path" not in row for row in meta))
            return rows["example"]
        with patch.object(threads, "_parse", wraps=threads._parse) as parse:
            first = poll()
            self.assertEqual(first["status"], "running")
            self.assertEqual(poll(), first)
            self.assertEqual(parse.call_count, 1)
            with patch.object(threads.time, "time", return_value=time.time() + threads.STALE_SECONDS + 2):
                self.assertEqual(poll()["status"], "stale")
            self.assertEqual(parse.call_count, 1)
            self.assertEqual(self.read(), first)
            self.assertEqual(parse.call_count, 2)  # interactive read never uses the polling cache
            self.append(event("agent_message", message="next", phase="final_answer"),
                        event("task_complete", turn_id="t", last_agent_message="next"))
            self.assertEqual(poll()["preview"], "next")
            self.assertEqual(poll()["status"], "completed")
            self.assertEqual(parse.call_count, 3)
            self.assertNotIn("_path", poll())
            with patch.object(threads.time, "monotonic", return_value=time.monotonic() + 400):
                poll()
            self.assertEqual(parse.call_count, 4)
        threads.poll_threads(self.owner, [], cache)
        self.assertFalse(cache)

    def test_poll_rechecks_header_even_if_size_and_timestamp_unchanged(self):
        self.append(event("task_started", turn_id="a"),
                    event("user_message", message="test"),
                    event("agent_message", message="visible"))
        cache = {}
        threads.poll_threads(self.owner, ["example"], cache)
        self.assertIn("example", cache)
        original = self.path.stat()
        self.path.write_bytes(self.path.read_bytes().replace(b"user-one", b"user-two"))
        os.utime(self.path, ns=(original.st_atime_ns, original.st_mtime_ns))
        _, rows = threads.poll_threads(self.owner, ["example"], cache)
        self.assertEqual(rows["example"]["preview"], "")
        self.assertFalse(cache)

    def test_poll_sees_renames_then_purges_archived_selection(self):
        self.append(event("task_started", turn_id="t"),
                    event("user_message", message="test"),
                    event("agent_message", message="visible"))
        cache = {}
        threads.poll_threads(self.owner, ["example"], cache)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE threads SET name='Renamed' WHERE id='example'")
            db.commit()
            self.assertEqual(threads.poll_threads(self.owner, ["example"], cache)[1]["example"]["title"],
                             "Renamed")
            db.execute("UPDATE threads SET archived=1 WHERE id='example'")
            db.commit()
        self.assertFalse(threads.poll_threads(self.owner, ["example"], cache)[1])
        self.assertFalse(cache)

    def test_one_turn_and_previous_navigation_with_no_projection(self):
        self.append(event("task_started", turn_id="one"), event("user_message", message="one"),
                    event("agent_message", message="first"), event("task_complete", turn_id="one"))
        boundary = self.path.stat().st_size
        self.append(event("task_started", turn_id="two"), event("user_message", message="two"),
                    event("agent_message", message="checking", phase="commentary"),
                    event("agent_message", message="second", phase="final_answer"),
                    event("task_complete", turn_id="two", last_agent_message="second"))
        newest = self.turn()
        self.assertEqual(newest["start"], boundary)
        self.assertTrue(newest["earlier"])
        self.assertFalse(newest["older"])
        self.assertEqual([m["text"] for m in newest["messages"]], ["two", "checking", "second"])
        previous = self.turn(newest["start"])
        self.assertTrue(previous["older"])
        self.assertFalse(previous["earlier"])
        self.assertEqual([m["text"] for m in previous["messages"]], ["one", "first"])
        for wrong in (True, -3, boundary + 1, self.path.stat().st_size, "1"):
            with self.assertRaises(history.HistoryError):
                self.turn(wrong)

    def test_legacy_window_hides_tools_and_does_not_read_the_entire_archive(self):
        self.append(event("user_message", message="older"),
                    event("agent_message", message="older reply"),
                    {"type": "response_item", "payload": {"text": "hidden" * 400000}},
                    event("user_message", message="recent"),
                    event("item_completed", item=dict(type="AgentMessage", phase="analysis",
                                                     content="private")),
                    event("agent_message", message="recent reply"))
        starts = []
        parse = history._events
        def measured(stream, end, flags):
            starts.append(stream.tell())
            yield from parse(stream, end, flags)
        with patch.object(rounds, "TAIL", 512 * 1024), patch.object(history, "_events", measured):
            result = self.turn()
        self.assertTrue(min(starts) >= self.path.stat().st_size - 512 * 1024)
        self.assertEqual([m["text"] for m in result["messages"]], ["recent", "recent reply"])
        self.assertTrue(result["earlier"])
        self.assertFalse(result["clipped"])

    def test_window_handles_mid_record_splits_and_partial_writes(self):
        self.append(event("task_started", turn_id="older"), event("user_message", message="old"),
                    event("task_started", turn_id="new"), event("user_message", message="new"),
                    event("item_completed", item=dict(type="ToolResult", content="secret"*120000)),
                    event("agent_message", message="public"))
        with self.path.open("ab") as stream:
            stream.write(b'{"type":"event_msg","payload":{"type":"agent_message"')
        snap = self.turn()
        self.assertTrue(snap["partial"])
        self.assertEqual([m["text"] for m in snap["messages"]], ["new", "public"])
        self.assertNotIn("secret", str(snap))

    def test_one_turn_requires_matching_account_and_rejects_uncertain_rollback(self):
        self.append(event("task_started", turn_id="one"), event("agent_message", message="old"),
                    event("thread_rolled_back", num_turns=1))
        with self.assertRaises(history.HistoryError):
            self.turn()
        self.append(event("task_started", turn_id="two"), event("user_message", message="new"))
        self.assertEqual([m["text"] for m in self.turn()["messages"]], ["new"])
        for invalid in ("child", "private", "unscoped", "old", "review"):
            with self.assertRaises(history.HistoryError):
                rounds.read_turn(invalid, self.owner)
        with self.assertRaises(history.HistoryError):
            rounds.read_turn("example", "")
        with self.assertRaises(ValueError):
            rounds.read_turn("private", fingerprint("user-two", "workspace-one"))

    def test_sqlite_window_matches_owned_log_and_stale_projection_falls_back(self):
        start = self.path.stat().st_size
        self.append(event("task_started", turn_id="first"), event("user_message", message="old"))
        second = self.path.stat().st_size
        self.append(event("task_started", turn_id="second"), event("user_message", message="new"),
                    event("agent_message", message="answer"))
        size = self.path.stat().st_size
        path = self.home / "thread_history_1.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE thread_history_projection_state(thread_id TEXT,
                  next_rollout_byte_offset INTEGER);
                CREATE TABLE thread_turns(thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                  rollout_byte_offset INTEGER, rollout_end_byte_offset INTEGER);
                CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                  item_type TEXT, item_json TEXT, created_at_ms INTEGER, completed_at_ms INTEGER);
            """)
            db.execute("INSERT INTO thread_history_projection_state VALUES ('example',?)", (size,))
            db.executemany("INSERT INTO thread_turns VALUES('example',?,?,?,?)",
                           [("first", 1, start, second), ("second", 2, second, size)])
            for i, (turn, item) in enumerate([
                ("first", dict(type="userMessage", content="old")),
                ("second", dict(type="userMessage", content="new")),
                ("second", dict(type="agentMessage", phase="commentary", text="working")),
                ("second", dict(type="agentMessage", phase="analysis", text="HIDDEN")),
                ("second", dict(type="agentMessage", phase="final_answer", text="answer")),
                ("second", dict(type="tool", text="HIDDEN")),
                ("second", dict(type="agentMessage", text="HIDDEN"))]):
                db.execute("INSERT INTO thread_items VALUES('example',?,?,?,?,1,?)",
                           (turn, i, item["type"], json.dumps(item), None if i == 6 else 2))
            db.commit()
        previous = path.read_bytes()
        with patch.object(rounds, "_tail", side_effect=AssertionError("unexpected scan")):
            current = self.turn()
            self.assertEqual([m["text"] for m in current["messages"]], ["new", "working", "answer"])
            self.assertEqual([m["text"] for m in self.turn(current["start"])["messages"]], ["old"])
        self.assertEqual(path.read_bytes(), previous)
        self.append(event("task_started", turn_id="third"), event("user_message", message="latest"))
        self.assertEqual([m["text"] for m in self.turn()["messages"]], ["latest"])

    def test_empty_turn_and_limits_do_not_hide_the_latest_reply(self):
        self.append(event("task_started", turn_id="sample"))
        self.assertEqual(self.turn()["messages"], [])
        self.append(event("user_message", message="request"),
                    event("agent_message", message="progress", phase="commentary"),
                    event("agent_message", message="latest"))
        with patch.object(rounds, "MAX_ITEMS", 2):
            result = self.turn()
        self.assertTrue(result["clipped"])
        self.assertEqual([m["text"] for m in result["messages"]], ["progress", "latest"])

    def test_notification_reader_observes_only_complete_appends_in_own_log(self):
        self.append(event("task_started", turn_id="one"),
                    event("agent_message", message="existing"))
        initial = self.read()
        start = initial["log_end"]
        self.append({"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "content": "private"}},
            event("item_completed", item={"type": "ToolCall", "content": "private"}),
            event("item_completed", turn_id="one", item={
                "id": "a", "type": "AgentMessage", "phase": "commentary",
                "content": [{"type": "Text", "text": "progress"}]}),
            event("agent_message", phase="final_answer", message="complete"),
            event("task_complete", turn_id="one", last_agent_message="complete"))
        final = self.read()
        end = final["log_end"]
        self.append(event("turn_aborted", turn_id="two"))
        events = list(history.notice_events("example", self.owner, start, end))
        self.assertEqual(list(notices.Cursor(start, initial).parse(events, "A", final)),
                         [("实时进度", "progress", "one"), ("任务完成", "complete", "one")])
        self.assertEqual(list(notices.Cursor(start, initial).parse(events, "B", final)),
                         [("任务完成", "complete", "one")])
        more = list(history.notice_events("example", self.owner, end, self.read()["log_end"]))
        self.assertEqual([p["type"] for p in more], ["turn_aborted"])
        with self.assertRaises((ValueError, history.HistoryError)):
            list(history.notice_events("example", "other", start, end))
        with self.assertRaises(history.HistoryError):
            list(history.notice_events("example", self.owner, start + 1, end))
        with self.assertRaises(history.HistoryError):
            list(history.notice_events("example", self.owner, start, end - 1))

    def test_index_names_owner_and_visibility(self):
        before = self.db.read_bytes()
        self.assertEqual(threads.list_threads(self.owner), [{
            "id": "example", "title": "newest", "cwd": "project",
            "owner": self.owner, "updated": 123,
        }])
        self.assertEqual(threads.list_threads(""), [])
        self.assertEqual(threads.list_threads(fingerprint("user-one", "other")), [])
        with self.assertRaises(KeyError):
            threads.inspect_thread("private", self.owner)
        self.assertEqual(self.db.read_bytes(), before)

    def test_optional_model_and_effort_are_read_only_and_per_thread(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("ALTER TABLE threads ADD COLUMN model TEXT")
            db.execute("ALTER TABLE threads ADD COLUMN reasoning_effort TEXT")
            db.execute("UPDATE threads SET model='gpt-test', reasoning_effort='high' WHERE id='example'")
            db.commit()
        before = self.db.read_bytes()
        self.assertEqual(threads.list_threads(self.owner)[0]["model"], "gpt-test")
        self.assertEqual(self.read()["reasoning_effort"], "high")
        self.assertEqual(self.db.read_bytes(), before)

    def test_mismatched_session_is_not_read(self):
        self.append(event("task_complete", turn_id="1", last_agent_message="secret"))
        scoped = threads.inspect_threads(fingerprint("user-two", "workspace-one"))
        self.assertEqual(len(scoped), 1)
        self.assertEqual(scoped[0]["status"], "unknown")
        self.assertEqual(scoped[0]["preview"], "")

    def test_realistic_event_variants(self):
        self.append(event("task_started", turn_id="1"),
                    event("item_completed", turn_id="1", item={
                        "type": "AgentMessage", "content": [{"type": "text", "text": "进度"}]
                    }), event("token_count"))
        snapshot = self.read()
        self.assertEqual(snapshot["status"], "running")
        self.assertEqual(snapshot["preview"], "进度")
        self.assertEqual(snapshot["turn_id"], "1")
        self.append(event("task_complete", turn_id="1", last_agent_message="完成"),
                    event("thread_settings_applied"))
        self.assertEqual(self.read()["status"], "completed")
        self.assertEqual(self.read()["preview"], "完成")
        self.append(event("task_started", turn_id="2"))
        self.assertEqual(self.read()["status"], "running")
        self.assertEqual(self.read()["preview"], "")
        self.append(event("turn_aborted", turn_id="2"))
        self.assertEqual(self.read()["status"], "aborted")
        self.append(event("error", turn_id="3"))
        self.assertEqual(self.read()["status"], "error")

    def test_visible_status_also_ignores_child_completions_and_unsuccessful_ends(self):
        self.append(event("task_started", turn_id="parent"),
                    event("task_started", turn_id="child", root_turn_id="parent"),
                    event("task_complete", turn_id="child", root_turn_id="parent",
                          last_agent_message="internal"))
        current = self.read()
        self.assertEqual((current["turn_id"], current["status"], current["preview"]),
                         ("parent", "running", ""))
        for options, expected in ((dict(will_retry=True),"running"), (dict(status="failed"),"error"),
                                  (dict(status="cancelled"),"aborted"), (dict(status="other"),"unknown")):
            self.append(event("task_complete", turn_id="parent", **options))
            self.assertEqual(self.read()["status"], expected)

    def test_incomplete_records_and_unidentified_turn_never_mean_done(self):
        self.append(event("task_complete"))
        self.assertEqual(self.read()["status"], "unknown")
        self.append(event("task_complete", turn_id="old"))
        with self.path.open("ab") as stream:
            stream.write(b'{"type":"event_msg"')
        self.assertEqual(self.read()["status"], "unknown")
        with self.path.open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual(self.read()["status"], "unknown")

    def test_legacy_completion_and_new_input(self):
        self.append(event("task_started", turn_id="1"),
                    event("agent_message", message="legacy"),
                    event("task_complete", turn_id="1"))
        self.assertEqual(self.read()["preview"], "legacy")
        self.append({"type": "response_item", "payload": {"role": "user"}})
        self.assertNotEqual(self.read()["status"], "completed")
        self.append(event("task_complete", turn_id=["2"]))
        self.assertEqual(self.read()["status"], "unknown")

    def test_large_tail_keeps_active_work_ineligible(self):
        self.append(event("task_complete", turn_id="old"),
                    event("task_started", turn_id="next"),
                    {"type": "response_item", "payload": {"data": "X" * threads.TAIL_LIMIT}},
                    event("item_completed", turn_id="next", item={"type": "CommandExecution"}))
        self.assertEqual(self.read()["status"], "running")
        old_time = time.time() - threads.STALE_SECONDS - 60
        os.utime(self.path, (old_time, old_time))
        self.assertEqual(self.read()["status"], "stale")

    def test_transcript_full_text_and_visible_content_only(self):
        long = "一二三四\n" * 30000 + "END"
        self.append(
            event("task_started", turn_id="a"),
            event("item_completed", item={"type": "UserMessage", "id": "p",
                  "content": [{"type": "text", "text": "提问"},
                              {"type": "local_image", "path": "HIDDEN"}]}),
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                 "content": [{"text": "HIDDEN"}]}},
            event("item_completed", item={"type": "Reasoning", "content": [{"text": "HIDDEN"}]}),
            event("item_completed", item={"type": "CommandExecution", "output": "HIDDEN"*600000}),
            event("item_completed", item={"type": "AgentMessage", "phase": "analysis",
                                          "content": [{"text": "HIDDEN"}]}),
            event("item_completed", item={"type": "AgentMessage", "phase": "commentary",
                                          "content": [{"type": "Text", "text": "处理中"}]}),
            event("item_completed", item={"type": "AgentMessage", "phase": "final_answer",
                                          "content": [{"type": "Text", "text": long}]}),
            event("task_complete", turn_id="a", last_agent_message=long))
        result = history.read_history("example", self.owner)
        self.assertFalse(result["partial"])
        self.assertEqual(result["skipped"], 0)
        self.assertEqual([(r["role"], r["text"]) for r in result["messages"]],
                         [("user", "提问\n〔图片附件〕"), ("progress", "处理中"),
                          ("assistant", long)])

    def test_history_identity_header_and_archive_boundaries(self):
        self.append(event("user_message", message="private text"))
        for tid in ("child", "review", "old", "unscoped", "private"):
            with self.assertRaises(history.HistoryError):
                history.read_history(tid, self.owner)
        with self.assertRaises(history.HistoryError):
            history.read_history("example", "")
        with self.assertRaises(ValueError):
            history.read_history("private", fingerprint("user-two", "workspace-one"))

    def test_idle_probe_selects_only_tracked_rows_and_skips_titles_and_json(self):
        size = self.path.stat().st_size
        with patch.object(threads, "_names", side_effect=AssertionError("no titles")), \
                patch.object(threads.json, "loads", side_effect=AssertionError("unchanged")), \
                patch.object(threads, "fingerprint", wraps=fingerprint) as check:
            self.assertFalse(threads.changed_ends(self.owner, {}))
            check.assert_not_called()
            self.assertFalse(threads.changed_ends(self.owner, {"example": size}))
            check.assert_called_once_with("user-one", "workspace-one")
        # A growing file must still have its own matching session header.
        self.path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "example", "creator_user_id": "user-two", "creator_account_id": "workspace-one"
        }}) + "\n", encoding="utf-8")
        self.append(event("task_complete", turn_id="other"))
        self.assertGreater(self.path.stat().st_size, size)
        self.assertFalse(threads.changed_ends(self.owner, {"example": size}))

    def test_live_probe_ignores_incomplete_or_foreign_records_and_never_parses_tools(self):
        initial = self.read()["log_end"]
        offsets = {"example": initial, "private": 1, "child": 1, "old": 1}
        self.assertEqual(threads.changed_ends(self.owner, offsets), {})
        with self.path.open("ab") as stream:
            stream.write(json.dumps(event("task_complete", turn_id="new")).encode())
        self.assertEqual(threads.changed_ends(self.owner, offsets), {})
        with self.path.open("ab") as stream:
            stream.write(b"\n")
        size = self.path.stat().st_size
        with patch.object(threads, "_parse", side_effect=AssertionError("no preview")):
            self.assertEqual(threads.changed_ends(self.owner, offsets), {"example": size})
            self.assertEqual(threads.changed_ends("other", offsets), {})
        with patch.object(threads, "_names", side_effect=AssertionError("no titles")):
            message, = history.notice_events("example", self.owner, initial, size)
            self.assertEqual(message["turn_id"], "new")
        self.assertEqual(threads.changed_ends(self.owner, {"example": size}), {})

    def test_idle_progress_and_completion_between_slow_board_scans(self):
        self.append(event("task_started", turn_id="t"),
                    event("agent_message", phase="commentary", message="old"))
        calls = []
        e = engine.Engine(self.home / "profiles", notify=lambda *args: calls.append(args))
        e.attach({"id": self.owner})
        e.profile.update(ids=["example"], sound=False, seconds=120)
        e.scan()
        with patch.object(threads, "_parse", wraps=threads._parse) as parse:
            e.check_signals()
            self.append(event("agent_message", phase="commentary", message="muted"))
            e.check_signals()
            e.orb_option(self.owner, "progress", True)
            self.append(event("agent_message", phase="commentary", message="live"),
                        event("agent_message", phase="final_answer", message="draft"))
            e.check_signals()
            e.check_signals()
            self.assertEqual([n.text for n in e.inbox.recent], ["live"])
            self.assertEqual(e.floating_view.completed, 0)
            parse.assert_not_called()
            self.append(event("task_complete", turn_id="t", root_turn_id="t",
                              last_agent_message="done"))
            e.check_signals()
            self.assertEqual(e.floating_view.completed, 1)
            self.assertEqual(e.floating_view.running, 0)
            self.assertEqual(parse.call_count, 1)
            e.check_signals()
            e.scan()
            self.assertEqual([n.kind for n in e.inbox.recent], ["任务完成", "实时进度"])
            self.assertEqual(len([c for c in calls if c[0] == "show"]), 2)
            self.assertEqual(e.floating_view.completed, 1)
            self.assertEqual(e.snapshot()["signalSeconds"], 2)
            with patch.object(e, "publish_floating") as publish:
                e.check_signals()
                publish.assert_not_called()

    def test_startup_filters_previous_completions_but_keeps_during_login_end(self):
        old = "2026-01-01T00:00:00.002Z"
        new = "2026-01-01T00:00:00.100Z"
        cutoff = 1767225600.050
        self.append(*[dict(timestamp=old, **event("task_complete", turn_id=str(i))) for i in range(17)])
        start = self.read()["log_end"]
        self.assertEqual(history.launch_offset("example", self.owner, start, cutoff), start)
        self.append(dict(timestamp=new, **event("item_completed", item={
            "type": "ToolCall", "output": "x" * (history.BLOCK * 2)})),
            dict(timestamp=new, **event("task_complete", turn_id="new", last_agent_message="done")))
        row = self.read()
        end = row["log_end"]
        self.assertEqual(history.launch_offset("example", self.owner, end, cutoff), start)
        calls = []
        box = notices.Inbox(lambda *args: calls.append(args))
        box.reset(self.owner, {"example": cutoff})
        box.restrict(["example"])
        self.assertTrue(box.observe(row, end, notices.settings()))
        self.assertEqual(row["completed"], 1)
        self.assertEqual([n.text for n in box.recent], ["done"])
        self.assertFalse(box.observe(row, end, notices.settings()))
        self.assertEqual(row["completed"], 1)
        with self.assertRaises(ValueError):
            history.launch_offset("example", "wrong", end, cutoff)

    def test_ambiguous_startup_never_replays_an_old_summary(self):
        self.append(event("task_complete", turn_id="old"))
        size = self.read()["log_end"]
        self.assertEqual(history.launch_offset("example", self.owner, size, 0.01), size)
        self.append(dict(timestamp="invalid", **event("task_complete", turn_id="other")))
        end = self.read()["log_end"]
        self.assertEqual(history.launch_offset("example", self.owner, end, 0.01), end)
        with self.assertRaises(history.HistoryError):
            history.launch_offset("example", self.owner, end + 1, 0.01)

    def test_rollback_withdraws_alert_without_replaying_a_historical_end(self):
        c = notices.Cursor(1, {})
        first = dict(type="task_complete", turn_id="a")
        self.assertTrue(c.parse([first], "B", {}))
        self.assertFalse(c.parse([dict(type="thread_rolled_back", num_turns=1), first], "B", {}))
        self.assertEqual(c.completed, 1)
        self.assertTrue(c.rewound)
        self.assertTrue(c.parse([dict(type="turn_complete", turn_id="b")], "B", {}))
        self.assertEqual(c.completed, 2)

    def test_only_keyed_completions_count_from_a_real_owned_log(self):
        start = self.read()["log_end"]
        self.append(event("user_message", message="继续"),
                    event("item_completed", item={"type": "CommandExecution", "output": "ok"}),
                    event("task_complete", last_agent_message="重复摘要"), event("token_count"))
        middle = self.read()["log_end"]
        counter = notices.Cursor(start, {})
        def advance(start, end):
            counter.parse(history.notice_events("example", self.owner, start, end), "off", {})
        advance(start, middle)
        self.assertEqual(counter.completed, 0)
        self.append(event("item_completed", item={"type": "AgentMessage",
                    "phase": "commentary", "content": [{"type": "Text", "text": "进度"}]}))
        end = self.read()["log_end"]
        advance(middle, end)
        self.assertEqual(counter.completed, 0)
        self.append(event("task_complete", turn_id="t1", last_agent_message="done"))
        closed = self.read()["log_end"]
        advance(end, closed)
        self.assertEqual(counter.completed, 1)
        snap = history.read_history("example", self.owner)
        self.assertEqual(snap["through"], closed)
        self.assertEqual(snap["messages"][-1]["end"], closed)

    def test_history_legacy_duplicates_rollback_and_incomplete_last_event(self):
        self.append(event("task_started"), event("user_message", message="继续"),
                    event("agent_message", message="好的"), event("task_complete", last_agent_message="好的"),
                    event("task_started"), event("user_message", message="旧内容"),
                    event("thread_rolled_back", num_turns=1), event("task_started"),
                    event("user_message", message="继续"),
                    event("task_complete", last_agent_message="第二次"))
        with self.path.open("ab") as stream:
            stream.write(b'{"type":"event_msg","payload":{"type":"user_message",')
        result = history.read_history("example", self.owner)
        self.assertTrue(result["partial"])
        self.assertEqual([m["text"] for m in result["messages"]], ["继续", "好的", "继续", "第二次"])

    def test_delta_seeks_to_exact_boundary_and_skips_prior_turn_summary(self):
        self.append(event("task_started", turn_id="a"),
                    event("agent_message", message="old reply" * 10000))
        offset = self.read()["log_end"]
        self.append(event("task_complete", turn_id="a", last_agent_message="old reply"),
                    event("task_started", turn_id="b"),
                    event("user_message", message="my update"),
                    event("agent_message", message="working", phase="commentary"),
                    event("item_completed", item={"type": "AgentMessage", "id": "1",
                            "content": [{"text": "the result"}], "phase": "final_answer"}),
                    event("task_complete", turn_id="b", last_agent_message="the result"))
        seen = []
        parse = history._events
        def measured(stream, end, flags):
            seen.append(stream.tell())
            yield from parse(stream, end, flags)
        with patch.object(history, "_events", measured):
            recent = history.read_history("example", self.owner, offset)
        self.assertEqual(seen, [offset])
        self.assertEqual([x["text"] for x in recent["messages"]],
                         ["my update", "working", "the result"])
        self.assertEqual(recent["through"], self.path.stat().st_size)
        for invalid in [0, False, offset-1, recent["through"]+1, 0.5]:
            with self.assertRaises(history.HistoryError):
                history.read_history("example", self.owner, invalid)
        self.append(event("thread_rolled_back", num_turns=2))
        with patch.object(threads.brief, "indexed") as projected:
            rolled = self.read()
            self.assertEqual(rolled["preview"], "")
            self.assertEqual(rolled["prompt"], "")
            self.assertEqual(rolled["status"], "unknown")
            projected.assert_not_called()
        with self.assertRaises(history.HistoryError):
            history.read_history("example", self.owner, offset)

    def test_board_never_uses_private_items_for_public_previews(self):
        self.append(event("task_started", turn_id="a"),
                    event("user_message", message="我的请求"),
                    event("item_completed", item={"type": "AgentMessage", "phase": "analysis",
                                                  "content": [{"text": "PRIVATE"}]}),
                    {"type": "response_item", "payload": {"role": "assistant",
                        "content": [{"text": "PRIVATE RAW"}]}})
        info = self.read()
        self.assertEqual(info["prompt"], "我的请求")
        self.assertFalse(info["preview"])
        self.assertNotIn("PRIVATE", json.dumps(info))
        self.append(event("agent_message", message="公开进度", phase="commentary"))
        info = self.read()
        self.assertEqual((info["preview"], info["reply_kind"]), ("公开进度", "progress"))
        self.append(event("task_complete", turn_id="a",
                          last_agent_message="结果。" * 400 + "请确认是否保留原文件。"))
        info = self.read()
        self.assertEqual(len(info["preview"]), threads.PREVIEW_LIMIT)
        self.assertEqual(info["flag"], "ask")
        self.assertEqual(info["quote"], "请确认是否保留原文件。")

    def test_projection_is_read_only_scoped_and_only_used_for_missing_context(self):
        path = self.home / "thread_history_1.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("""CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT,
                         rollout_ordinal INTEGER, item_type TEXT, item_json TEXT)""")
            def add(tid, turn, ordinal, item):
                db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                           (tid, turn, ordinal, item["type"], json.dumps(item)))
            add("example", "x", 1, {"type": "userMessage", "content": [
                {"type": "text", "text": "我的请求"}, {"type": "localImage", "path": "HIDDEN"}]})
            add("example", "x", 2, {"type": "agentMessage", "text": "HIDDEN", "phase": "analysis"})
            add("example", "other", 3, {"type": "agentMessage", "text": "HIDDEN"})
            add("private", "x", 4, {"type": "userMessage", "content": "HIDDEN"})
            db.commit()
        before = path.read_bytes()
        self.append(event("task_started", turn_id="x"))
        info = self.read()
        self.assertEqual(info["prompt"], "我的请求\n〔图片附件〕")
        self.assertEqual(info["preview"], "")
        self.assertNotIn("HIDDEN", json.dumps(info))
        self.assertEqual(path.read_bytes(), before)
        with patch.object(threads.brief, "indexed") as projection:
            threads.inspect_threads(fingerprint("user-two", "workspace-one"))
            projection.assert_not_called()
        self.append(event("user_message", message="新请求"),
                    event("agent_message", message="新回答"))
        info = self.read()
        self.assertEqual(info["prompt"], "新请求")
        self.assertEqual(info["preview"], "新回答")


if __name__ == "__main__":
    unittest.main()
