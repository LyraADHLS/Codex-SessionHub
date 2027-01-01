"""Only generated messages and SQLite files in a temporary Codex home."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import engine
import notices
import receipts
from account import fingerprint


class ReadSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, CODEX_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.db = self.home / "state_5.sqlite"
        self.index = self.home / "thread_history_1.sqlite"
        self.owner = fingerprint("local", "work")
        (self.home / "sessions").mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE threads(id TEXT PRIMARY KEY, archived INTEGER, rollout_path TEXT,
                    name TEXT, thread_source TEXT, creator_user_id TEXT, creator_account_id TEXT);
                CREATE TABLE thread_read_receipts(thread_id TEXT PRIMARY KEY, first_unread_turn TEXT,
                    revision TEXT NOT NULL, last_published_turn TEXT);
            """)
            for tid, account in (("a", "work"), ("b", "work"), ("other", "other-work")):
                path = self.log(tid)
                path.write_text(json.dumps(dict(type="session_meta", payload=dict(id=tid,
                    creator_user_id="local", creator_account_id=account))) + "\n", encoding="utf8")
                db.execute("INSERT INTO threads VALUES (?,0,?,?,'user','local',?)",
                           (tid, str(path), tid, account))
            db.commit()
        self.post = Mock()
        self.e = engine.Engine(self.home / "profiles", notify=self.post)
        self.e.attach(dict(id=self.owner))
        self.e.profile.update(ids=["a", "b"], sound=False)
        self.e.scan()
        self.post.reset_mock()

    def log(self, tid):
        return self.home / "sessions" / (tid + ".jsonl")

    def append(self, tid, *payloads):
        with self.log(tid).open("a", encoding="utf8") as stream:
            for payload in payloads:
                stream.write(json.dumps(dict(type="event_msg", payload=payload)) + "\n")

    def complete(self, tid, *turns):
        for turn in turns:
            self.append(tid, dict(type="task_started", turn_id=turn),
                        dict(type="task_complete", turn_id=turn, last_agent_message="same text"))

    def receipt(self, tid, published, first=None):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("INSERT OR REPLACE INTO thread_read_receipts VALUES (?,?,?,?)",
                       (tid, first, "opaque", published))
            db.commit()

    def positions(self, *rows):
        with closing(sqlite3.connect(self.index)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS thread_turns(thread_id TEXT, turn_id TEXT,
                       rollout_ordinal INTEGER, PRIMARY KEY(thread_id,turn_id))""")
            db.executemany("INSERT OR REPLACE INTO thread_turns VALUES (?,?,?)", rows)
            db.commit()

    def shown(self):
        return [c.args[1][0] for c in self.post.call_args_list if c.args[0] == "show"]

    def open_result(self, note=None):
        note = note or notices.make(self.owner, self.e.rows["a"], "最近一轮", "")
        with patch.object(engine.account, "get_account", return_value=self.e.identity):
            return self.e.quick_view(note)

    def test_pending_link_releases_on_idle_poll_then_completes_and_clears_once(self):
        e = self.e
        e.profile["notifications"]["links"] = True
        text = "Open [the report](https://example.org/report)"
        item = dict(type="AgentMessage", id="reply", phase="final_answer",
                    content=[dict(type="Text", text=text)])
        self.append("a", dict(type="task_started", turn_id="turn"),
                    dict(type="item_completed", turn_id="turn", item=item))
        with patch.object(notices.time, "monotonic", return_value=100) as clock:
            e.check_signals()
            self.assertFalse(self.shown())
            clock.return_value += 2
            e.check_signals()
            e.check_signals()
            link, = self.shown()
            self.assertEqual((link.kind, e.floating_view.completed), (notices.LINK, 0))
            self.assertNotIn("receipt", self.open_result(link))
            self.append("a", dict(type="task_complete", turn_id="turn", last_agent_message=text))
            e.check_signals()
        promoted = e.inbox.find(link.key)
        self.assertEqual(promoted.kind, notices.LINK_DONE)
        self.assertEqual(len(self.shown()), 1)
        self.assertEqual(e.floating_view.completed, 1)
        e.viewed_result(self.owner, "a", self.open_result(promoted)["receipt"])
        e.check_signals()
        self.assertEqual((e.floating_view.completed, e.floating_view.total), (0, 1))
        self.assertFalse(e.inbox.recent)

    def test_fast_poll_uses_current_persistent_mode_without_waiting_for_board(self):
        e = self.e
        e.profile["notifications"]["stages"] = True
        self.append("a", dict(type="task_started", turn_id="turn"))
        e.check_signals()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("ALTER TABLE threads ADD COLUMN reasoning_effort TEXT")
            for mode in ("persistent", "high"):
                db.execute("UPDATE threads SET reasoning_effort=? WHERE id='a'", (mode,))
                db.commit()
                item = dict(type="AgentMessage", id=mode, delivery="async", phase="final_answer",
                            content=[dict(type="Text", text=mode)])
                self.append("a", dict(type="item_completed", turn_id="turn", item=item))
                e.check_signals()
        self.assertEqual([(n.kind, n.text) for n in self.shown()], [(notices.STAGE, "persistent")])
        self.assertEqual(e.floating_view.completed, 0)

    def test_viewed_result_consumes_exact_turn_only_after_display_and_never_writes_back(self):
        e = self.e
        self.complete("a", "first", "second")
        self.complete("b", "second")
        e.check_signals()
        old = next(n for n in self.shown() if n.turn_id == "first")
        before = self.db.read_bytes(), self.log("a").read_bytes()
        view = self.open_result()
        self.assertEqual(e.floating_view.completed, 3)
        receipt = view["receipt"]
        e.viewed_result("wrong", "a", receipt)
        e.viewed_result(self.owner, "b", receipt)
        self.assertEqual(e.floating_view.completed, 3)
        e.viewed_result(self.owner, "a", receipt)
        e.viewed_result(self.owner, "a", receipt)
        e.scan()
        self.assertEqual(e.inbox.cursors["a"].signals, {"first"})
        self.assertEqual((e.floating_view.completed, e.floating_view.total), (2, 3))
        self.assertNotIn("receipt", self.open_result())
        self.assertEqual((self.db.read_bytes(), self.log("a").read_bytes()), before)
        self.complete("a", "third")
        e.check_signals()
        e.viewed_result(self.owner, "a", self.open_result(old)["receipt"])
        self.assertEqual(e.inbox.cursors["a"].signals, {"third"})
        self.assertEqual(e.inbox.cursors["b"].signals, {"second"})
        self.assertEqual({(n.tid, n.turn_id) for n in e.inbox.recent}, {("a", "third"), ("b", "second")})
        self.receipt("a", "third")
        e.check_signals()
        self.assertEqual((e.floating_view.completed, e.floating_view.total), (1, 4))
        self.assertNotIn("receipt", e.snapshot())

    def test_local_acknowledgement_is_scoped_to_one_attachment(self):
        self.complete("a", "one")
        self.e.check_signals()
        receipt = self.open_result()["receipt"]
        self.e.inbox.restrict({"b"})
        self.e.scan()
        self.complete("a", "two")
        self.e.check_signals()
        self.e.viewed_result(self.owner, "a", (receipt[0], "two"))
        self.assertEqual(self.e.floating_view.completed, 1)
        self.append("a", dict(type="task_started", turn_id="three"))
        self.e.check_signals()
        self.assertNotIn("receipt", self.open_result())
        self.assertEqual(self.e.floating_view.completed, 1)

    def test_live_elapsed_time_switches_to_waiting_then_returns_to_original_start(self):
        start = int(time.time()) - 32 * 60
        asked = start + 27 * 60
        self.e.set_language("zh-CN")
        self.e.set_floating(self.owner, compact=False)
        def elapsed():
            key, values = self.e.snapshot()["rows"][0]["elapsed"]
            return self.e.language(key, **values)
        self.append("a", dict(type="task_started", turn_id="main", started_at=start))
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.items[0].since, start)
        self.assertEqual(elapsed(), "运行 32 分钟")
        stale = dict(self.e.rows["a"], turn_id="different")
        self.e.inbox.reconcile(stale, None)
        self.assertFalse(stale["state_since"])
        question = dict(type="item_completed", turn_id="main", item=dict(
            type="AgentMessage", id="q", delivery="async", questions=[{"title":"Ready?"}]))
        with self.log("a").open("a", encoding="utf8") as f:
            f.write(json.dumps(dict(timestamp=datetime.fromtimestamp(asked, timezone.utc).isoformat(),
                                    type="event_msg", payload=question)) + "\n")
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.items[0].since, asked)
        self.assertEqual(elapsed(), "等待 5 分钟")
        self.e.set_language("en")
        self.assertEqual(elapsed(), "Waiting 5m")
        self.append("a", dict(type="item_completed", turn_id="main", item=dict(
            type="UserMessage", client_id="reply", content=[{"type": "text", "text": "yes"}])))
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.items[0].since, start)
        self.assertEqual(elapsed(), "Running 32m")
        self.append("a", dict(type="task_complete", turn_id="main", last_agent_message="done"))
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.items[0].since, 0)
        self.assertEqual(self.e.snapshot()["rows"][0]["elapsed"], "")

    def test_partial_duplicate_or_incomplete_view_cannot_clear_an_unrelated_task(self):
        self.complete("a", "one")
        self.e.check_signals()
        snapshot = engine.rounds.read_turn("a", self.owner)
        for bad in (dict(turn_id="other"), dict(partial=True), dict(skipped=1)):
            with patch.object(engine.rounds, "read_turn", return_value=dict(snapshot, **bad)):
                self.assertNotIn("receipt", self.open_result())
        self.assertEqual(self.e.floating_view.completed, 1)

    def test_live_poll_publishes_clickable_question_and_answer_before_any_board_refresh(self):
        self.append("a", dict(type="task_started", turn_id="main"))
        self.e.check_signals()
        with patch.object(self.e, "scan") as scan, patch.object(self.e, "switch_thread") as switch:
            self.append("a", dict(type="item_completed", turn_id="main", item=dict(
                type="AgentMessage", id="q", delivery="async", questions=[{"title": "option"}])))
            self.e.check_signals()
            note, = self.shown()
            self.assertEqual(self.e.rows["a"]["activity"], note.kind)
            self.assertTrue(self.e.floating_view.waiting)
            self.assertFalse(self.e.floating_view.items)
            self.assertEqual(self.e.floating_view.completed, 0)
            switch.assert_not_called()
            self.e.open_request(self.owner, note.key)
            switch.assert_called_once_with(self.owner, "a")
            self.receipt("a", "main")
            self.e.check_signals()
            self.assertTrue(self.e.floating_view.waiting)
            self.append("a", dict(type="item_completed", turn_id="main", item=dict(
                type="UserMessage", client_id="reply", content=[{"type":"text", "text":"ok"}])))
            self.e.check_signals()
            self.assertFalse(self.e.rows["a"]["activity"])
            self.assertFalse(self.e.floating_view.waiting)
            self.assertFalse(self.e.inbox.recent)
            scan.assert_not_called()
            with self.assertRaises(engine.Invalid):
                self.e.open_request(self.owner, note.key)
            self.assertEqual(len(self.shown()), 1)

    def test_read_before_poll_does_not_show_beep_or_signal(self):
        self.e.profile["notifications"]["mode"] = "A"
        self.append("a", dict(type="task_started", turn_id="closed"),
                    dict(type="agent_message", phase="commentary", message="working"),
                    dict(type="task_complete", turn_id="closed", last_agent_message="done"))
        self.receipt("a", "closed")
        self.e.profile["sound"] = True
        with patch.dict("sys.modules", winsound=Mock()) as modules:
            self.e.check_signals()
            self.e.scan(periodic=True)
            modules["winsound"].MessageBeep.assert_not_called()
        self.assertFalse(self.shown())
        self.assertFalse(self.e.inbox.recent)
        self.assertEqual(self.e.floating_view.completed, 0)
        self.assertEqual(self.e.floating_view.total, 1)
        self.assertEqual(self.e.rows["a"]["completed"], 1)
        self.assertEqual(self.e.rows["a"]["signals"], 0)

    def test_no_log_write_needed_to_withdraw_cards_and_keep_other_chat(self):
        self.e.profile["notifications"]["mode"] = "A"
        self.append("a", dict(type="task_started", turn_id="round"),
                    dict(type="agent_message", phase="commentary", message="progress"))
        self.e.check_signals()
        self.complete("a", "round")
        self.complete("b", "round")
        self.receipt("a", "round", first="round")
        self.e.check_signals()
        self.assertEqual(len(self.shown()), 3)
        self.assertEqual(self.e.floating_view.completed, 2)
        key = next(n.key for n in self.e.inbox.recent if n.tid == "a")
        self.receipt("a", "round")
        before = self.db.read_bytes(), self.log("a").read_bytes()
        with patch.object(engine.history, "notice_events", side_effect=AssertionError):
            self.e.check_signals()
            self.e.check_signals()
        self.assertEqual(before, (self.db.read_bytes(), self.log("a").read_bytes()))
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (1, 2))
        self.assertEqual([n.tid for n in self.e.inbox.recent], ["b"])
        self.assertIsNone(self.e.inbox.find(key))
        self.assertEqual(len(self.shown()), 3)
        self.post.assert_any_call("read", (self.owner, ("a", frozenset({"round"}))))
        self.assertNotIn("turn_id", self.e.snapshot()["recentNotices"][0])
        self.e.set_floating(self.owner, compact=False)
        self.assertEqual([item.completed for item in self.e.floating_view.items], [0, 1])
        self.assertEqual(self.e.floating_view.total, 2)

    def test_read_boundary_between_turns_and_older_receipt_do_not_hide_future_work(self):
        self.positions(("a", "z", 9), ("a", "a", 10), ("a", "m", 19), ("a", "k", 31))
        self.complete("a", "z", "a", "m")
        self.receipt("a", "m", first="m")
        self.e.check_signals()
        self.assertEqual([n.turn_id for n in self.shown()], ["m"])
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (1, 3))
        self.complete("a", "k")
        self.receipt("a", "m")
        self.e.check_signals()
        self.assertEqual([n.turn_id for n in self.e.inbox.recent], ["k"])
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (1, 4))
        self.receipt("a", "k", first="k")
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.completed, 1)
        self.receipt("a", "k")
        self.e.scan(only=["b"])
        self.assertEqual(self.e.floating_view.completed, 0)
        self.assertFalse(self.e.inbox.recent)
        self.receipt("a", "k", first="z")
        self.complete("a", "k")
        self.e.check_signals()
        self.assertEqual(len(self.shown()), 2)
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (0, 4))

    def test_unavailable_or_lagging_index_retries_without_assuming_read(self):
        self.complete("a", "x", "y")
        self.receipt("a", "y")
        self.e.scan()
        self.assertEqual([n.turn_id for n in self.shown()], ["x"])
        self.positions(("b", "x", 1), ("a", "y", 2))
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.completed, 1)
        self.positions(("a", "x", 1))
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.completed, 0)
        self.assertFalse(self.e.inbox.recent)
        self.assertEqual(self.e.rows["a"]["completed"], 2)

    def test_missing_invalid_and_foreign_markers_are_ignored(self):
        for tid in ("a", "b", "other"):
            self.receipt(tid, "done")
        self.assertEqual(set(receipts.lookup(self.owner, ["a", "other"])), {"a"})
        self.assertFalse(receipts.lookup("", ["a"]))
        self.assertFalse(receipts.lookup(self.owner, []))
        self.receipt("a", None)
        self.receipt("b", "done", first="  ")
        self.complete("a", "done")
        self.complete("b", "done")
        self.e.scan()
        self.assertEqual(self.e.floating_view.completed, 2)
        self.receipt("a", "done")
        with patch.object(engine.threads, "_db", side_effect=sqlite3.OperationalError("busy")):
            self.assertEqual(receipts.lookup(self.owner, ["a"]), {})
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE threads SET archived=1 WHERE id='a'")
            db.commit()
        self.assertFalse(receipts.lookup(self.owner, ["a"]))

    def test_silent_completions_and_manual_reset_are_independent_of_recent_limit(self):
        self.e.profile["notifications"]["enabled"] = False
        self.complete("b", "quiet")
        self.e.check_signals()
        self.assertEqual(self.e.floating_view.completed, 1)
        self.assertFalse(self.shown())
        self.receipt("b", "quiet")
        self.e.check_signals()
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (0, 1))
        self.e.clear_completed(self.owner)
        self.e.profile["notifications"]["enabled"] = True
        n = notices.LIMIT + 5
        self.positions(*[("a", str(i), i) for i in range(n)])
        self.complete("a", *map(str, range(n)))
        self.e.scan()
        self.assertEqual(self.e.floating_view.completed, n)
        self.assertEqual(len(self.e.inbox.recent), notices.LIMIT)
        self.receipt("a", str(n - 1))
        self.e.check_signals()
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (0, n))
        self.assertFalse(self.e.inbox.recent)
        self.e.clear_completed(self.owner)
        self.complete("a", str(n - 1), "next")
        self.e.check_signals()
        self.assertEqual((self.e.floating_view.completed, self.e.floating_view.total), (1, 1))
        self.assertEqual([n.turn_id for n in self.e.inbox.recent], ["next"])
        profile = json.loads((self.e.folder / (self.owner + ".json")).read_text(encoding="utf8"))
        self.assertFalse({"completed", "signals", "watching", "receipts"} & profile.keys())
