"""End-to-end engine checks with a fake clock, fake users and in-memory queue."""

import json
import subprocess
import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
import keymap
import notices
import pictures


def uid():
    return str(uuid.uuid4())


class EngineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = 1_800_000_000
        self.user = {"id": "a" * 64, "label": "user-A", "plan": "free"}
        self.other = {"id": "b" * 64, "label": "user-B", "plan": "plus"}
        self.login = self.user
        self.one, self.two = uid(), uid()
        self.rows = {i: dict(id=i, title=i[:8], updated=self.now, status="running",
                             owner=self.user["id"], turn_id=uid()) for i in (self.one, self.two)}
        self.queue = {i: [] for i in self.rows}
        self.sent = []
        self.inputs = []
        self.rpc = Mock(side_effect=self.fake_rpc)

        def mock(obj, key, value):
            replacement = patch.object(obj, key, value)
            replacement.start()
            self.addCleanup(replacement.stop)

        mock(engine, "time", Mock(time=lambda: self.now, monotonic=lambda: self.now))
        mock(engine.threads, "list_threads", lambda owner: [
            r.copy() for r in self.rows.values() if r["owner"] == owner])
        mock(engine.threads, "inspect_thread", self.inspect)

        def poll(owner, selected, cache):
            entries = engine.threads.list_threads(owner)
            return entries, {r["id"]: engine.threads.inspect_thread(r["id"], owner)
                             for r in entries if r["id"] in selected}

        mock(engine.threads, "poll_threads", poll)
        mock(engine.receipts, "lookup", lambda owner, ids: {})
        mock(engine, "pending", lambda ids: {i: self.queue[i][:] for i in ids})
        mock(engine.account, "get_account", self.fake_account)
        mock(engine.account, "cli_path", lambda: "mock-codex")
        self.cli = Mock(side_effect=AssertionError("unexpected external command"))
        mock(subprocess, "run", self.cli)
        self.e = engine.Engine(self.folder)
        self.e.transaction("verify", {})
        self.action("prefs", seconds=15, sound=False)
        self.action("manage", ids=list(self.rows))

    def test_dashboard_only_receives_a_local_workspace_key(self):
        self.e.identity.update(email="sample@example.com", displayName="Example")
        self.assertEqual(self.e.snapshot()["account"], {"id": self.user["id"]})
        self.e.attach(self.other)
        self.assertEqual(self.e.snapshot()["account"], {"id": self.other["id"]})

    def inspect(self, tid, owner):
        self.assertEqual(owner, self.rows[tid]["owner"])
        return self.rows[tid].copy()

    def fake_account(self, timeout=20, followup=None, *, active=None):
        if self.login is None:
            raise engine.account.AccountError("signed out")
        return followup(self.login, self.rpc) if followup else self.login

    def fake_rpc(self, method, params):
        tid = params["threadId"]
        q = self.queue[tid]
        if method == "thread/queue/list":
            return {"data": [{"id": key} for key in q]}
        if method == "thread/queue/add":
            items = params["input"]
            self.inputs.append((tid, items))
            self.sent.append((tid, next((x["text"] for x in items if x["type"] == "text"), "")))
            q.append(uid())
            return {"queuedSubmission": {"id": q[-1]}}
        self.fail(method)

    def action(self, name, **params):
        data = dict(owner=self.e.identity["id"], rev=self.e.revision, request=uid())
        return self.e.transaction(name, {**data, **params})

    def send(self, **opts):
        args = dict(ids=[self.one], expected=self.e.rows[self.one]["context"], body="first")
        return self.action("send", **{**args, **opts})

    @staticmethod
    def image():
        return pictures.inline(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
            "/x8AAwMCAO+/p9sAAAAASUVORK5CYII="))

    def test_orb_is_the_default_and_position_survives_restart(self):
        owner = self.user["id"]
        changed = self.e.float_changed = Mock()
        self.e.publish_floating()
        self.assertTrue(self.e.floating_view.enabled)
        self.assertTrue(self.e.floating_view.compact)
        self.assertFalse(self.e.floating_view.items)
        self.assertEqual(self.e.floating_view.running, 2)
        changed.assert_not_called()
        self.e.scan()
        changed.assert_not_called()
        self.e.set_floating(owner, position=[-900, 40], compact=True)
        compact = self.e.floating_view
        with patch.object(self.e, "save", side_effect=AssertionError("unneeded write")):
            self.e.set_floating(owner, compact=False)
            self.assertEqual(len(self.e.floating_view.items), 2)
            self.e.set_floating(owner, compact=True)
            self.e.set_floating(owner, compact=False)
        self.e.save()
        other = engine.Engine(self.folder)
        other.attach(self.user)
        other.scan()
        self.assertEqual(compact, other.floating_view)
        self.assertEqual(other.floating_view.position, (-900, 40))
        other.attach(self.other)
        self.assertTrue(other.floating_view.enabled)
        self.assertTrue(other.floating_view.compact)
        self.assertFalse(other.floating_view.items)
        with self.assertRaises(engine.Invalid):
            other.set_floating(owner, enabled=True)
        other.disconnect("signed out")
        self.assertFalse(other.floating_view.owner)
        self.assertFalse(self.sent)

    def test_chat_size_saved_by_workspace_without_moving_orb_or_resetting_counts(self):
        owner, size = self.user["id"], [636, 704]
        self.e.set_floating(owner, compact=False, position=[500, -30])
        before = self.e.floating_view.completed
        with patch.object(self.e, "save", wraps=self.e.save) as write:
            self.e.set_floating(owner, chatSize=size)
            self.e.set_floating(owner, chatSize=size)
            write.assert_called_once()
        self.assertEqual(self.e.floating_view.chat_size, tuple(size))
        self.assertEqual(self.e.floating_view.position, (500, -30))
        self.assertEqual(self.e.floating_view.completed, before)
        recovered = engine.Engine(self.folder)
        recovered.attach(self.user)
        self.assertTrue(recovered.floating_view.compact)
        self.assertEqual(recovered.floating_view.chat_size, tuple(size))
        with patch.object(recovered, "save", side_effect=OSError):
            with self.assertRaises(engine.Invalid):
                recovered.set_floating(owner, chatSize=[900, 900])
        self.assertEqual(recovered.profile["floating"]["chatSize"], size)
        recovered.attach(self.other)
        self.assertEqual(recovered.floating_view.chat_size, ())
        with self.assertRaises(engine.Invalid):
            recovered.set_floating(owner, chatSize=size)
        with self.assertRaises(engine.Invalid):
            recovered.set_floating(self.other["id"], chatSize=[800, None])
        self.assertFalse(self.sent)

    def test_notifications_persist_by_account_prune_and_reject_invalid_settings(self):
        e = self.e
        e.inbox.post = Mock()
        config = notices.settings(dict(mode="A", seconds=0, preview=True, corner="tl",
                                      overrides={self.one: "B", self.two: "off"}))
        self.action("notifications", notifications=config, sound=True)
        e.inbox.post.assert_called_with("settings", (self.user["id"], config))
        other = engine.Engine(self.folder)
        other.attach(self.user)
        self.assertEqual(other.profile["notifications"], config)
        other.attach(self.other)
        self.assertEqual(other.profile["notifications"], notices.settings())
        for wrong in [dict(mode="C"), dict(overrides={uid(): "A"}), dict(enabled=0)]:
            with self.assertRaises(engine.Invalid):
                self.action("notifications", notifications=wrong, sound=False)
        rev = e.revision
        with patch.object(e, "save", side_effect=OSError("disk full")):
            with self.assertRaises(engine.Invalid):
                self.action("notifications", notifications=notices.settings(), sound=False)
        self.assertEqual(e.revision, rev)
        self.assertTrue(e.profile["sound"])
        self.assertEqual(e.profile["notifications"], config)
        self.action("manage", ids=[self.one])
        self.assertEqual(e.profile["notifications"]["overrides"], {self.one: "B"})
        self.assertFalse(self.sent)

    def test_orb_upgrades_hidden_legacy_profile_and_preserves_account_options(self):
        owner = self.user["id"]
        file = self.folder / (owner + ".json")
        previous = json.loads(file.read_text(encoding="utf8"))
        previous["floating"] = dict(enabled=False, compact=False, position=[167, -50])
        previous["notifications"] = notices.settings(
            dict(mode="A", seconds=10, overrides={self.one: "off"}))
        file.write_text(json.dumps(previous), encoding="utf8")
        other = engine.Engine(self.folder)
        other.attach(self.user)
        self.assertTrue(other.floating_view.enabled and other.floating_view.compact)
        self.assertEqual(other.floating_view.position, (167, -50))
        other.orb_option(owner, "preview", True)
        other.orb_option(owner, "enabled", False)
        other.orb_option(owner, "sound", True)
        self.assertEqual(other.floating_view.options, (False, True, True, True, True, "auto", False, False))
        current = json.loads(file.read_text(encoding="utf8"))
        self.assertEqual(current["notifications"],
                         dict(previous["notifications"], enabled=False, preview=True))
        for key, value in (("hide", True), ("sound", 1), ("preview", "yes")):
            with self.assertRaises(engine.Invalid):
                other.orb_option(owner, key, value)
        with self.assertRaises(engine.Invalid):
            other.orb_option(self.other["id"], "enabled", True)
        with patch.object(other, "save", side_effect=OSError):
            with self.assertRaises(engine.Invalid):
                other.orb_option(owner, "sound", False)
        self.assertEqual(other.floating_view.options, (False, True, True, True, True, "auto", False, False))
        self.assertTrue(other.profile["sound"])

    def test_extra_alerts_are_opt_in_independent_and_shared_with_dashboard(self):
        e, owner = self.e, self.user["id"]
        e.inbox.post = Mock()
        before = dict(e.profile["notifications"], overrides={self.one: "B"})
        self.action("notifications", notifications=before, sound=False)
        e.orb_option(owner, "links", True)
        self.assertEqual(e.snapshot()["notifications"], dict(before, links=True))
        e.orb_option(owner, "stages", True)
        self.assertEqual(e.floating_view.options[-2:], (True, True))
        saved = engine.Engine(self.folder)
        saved.attach(self.user)
        self.assertEqual(saved.profile["notifications"], dict(before, links=True, stages=True))
        self.assertFalse(saved.profile["sound"])
        self.action("notifications", notifications=dict(before, stages=True), sound=False)
        self.assertEqual(e.floating_view.options[-2:], (False, True))
        with self.assertRaises(engine.Invalid):
            e.orb_option(owner, "stages", "on")
        self.assertEqual(e.snapshot()["notifications"]["overrides"], {self.one: "B"})

    def test_reading_preferences_persist_per_profile_and_bad_values_never_replace_them(self):
        owner = self.user["id"]
        self.e.set_floating(owner, compact=False, font="MiSans", fontSize=19)
        with patch.object(self.e, "save", side_effect=OSError):
            with self.assertRaises(engine.Invalid):
                self.e.set_floating(owner, fontSize=15)
        for invalid in (dict(font="C:/fonts/external.ttf"), dict(font=None), dict(fontSize=19.0),
                        dict(fontSize=True), dict(fontSize=21), dict(fontSize=13)):
            with self.assertRaises(engine.Invalid):
                self.e.set_floating(owner, **invalid)
        restored = engine.Engine(self.folder)
        restored.attach(self.user)
        self.assertEqual((restored.floating_view.font, restored.floating_view.font_size), ("MiSans", 19))
        self.assertTrue(restored.floating_view.compact)
        restored.attach(self.other)
        self.assertEqual((restored.floating_view.font, restored.floating_view.font_size), ("Noto Sans SC", 16))

    def test_orb_focuses_the_requested_message_and_keeps_signed_links_in_each_view(self):
        e, tid, owner = self.e, self.one, self.user["id"]
        self.rows[tid].update(log_end=200, status="completed")
        e.scan()
        stage = "First look [A](https://example.org/a)"
        reply = "## Final\n\nSee [B](https://example.org/b)"
        latest = dict(covered=100, through=200, messages=[
            dict(role="user", text="Echo " + stage),
            dict(role="progress", text="Working"), dict(role="assistant", text=stage),
            dict(role="assistant", text=reply)])
        with patch.object(engine.rounds, "read_turn", return_value=latest):
            view = e.quick_view(notices.make(owner, self.rows[tid], "最近一轮", ""))
            self.assertTrue(view["context"])
            self.assertIn("Working", view["content"])
            self.assertIn("Echo", view["content"])
            self.assertEqual(view["reading"][0], "Final\nSee B")
            ref, = view["reading"][1]
            self.assertEqual(ref["target"], "https://example.org/b")
            e.links.validate(owner, tid, ref["target"], ref["ticket"])
            focus = e.quick_view(notices.make(owner, self.rows[tid], notices.STAGE, stage))
            self.assertEqual(focus["reading"][0], "First look A")
            self.assertNotIn("receipt", focus)
            self.assertFalse(self.sent)

    def test_orb_never_changes_completion_count_during_reading(self):
        e, tid, owner = self.e, self.one, self.user["id"]
        self.rows[tid].update(log_end=200, prompt="this question", preview="this answer")
        e.scan()
        e.rows[tid].update(completed=2, scanned=200)
        note = notices.make(owner, self.rows[tid], "最近一轮", "")
        latest = dict(covered=100, through=200, messages=[
            dict(role="user", text="this question"), dict(role="assistant", text="this answer")])
        with patch.object(engine.rounds, "read_turn", return_value=latest) as read:
            view = e.quick_view(note)
            read.assert_called_once_with(tid, owner)
            self.assertIn("this question", view["content"])
            self.assertIn("this answer", view["content"])
            self.assertEqual(e.rows[tid]["completed"], 2)
            for override in (dict(covered=101), dict(partial=True), dict(skipped=1),
                             dict(clipped=True), dict(messages=[dict(role="assistant", text="x"*24500)])):
                read.return_value = dict(latest, **override)
                incomplete = e.quick_view(note)
                self.assertNotIn("through", incomplete)
                self.assertEqual(e.rows[tid]["completed"], 2)
            for override in (dict(newer=True), dict(through=201)):
                read.return_value = dict(latest, **override)
                with self.assertRaises(engine.Invalid):
                    e.quick_view(note)
        self.assertEqual(e.rows[tid]["completed"], 2)
        self.assertNotIn("viewed", e.profile)
        self.assertFalse(self.sent)

    def test_orb_rejects_changed_login_before_loading_turn(self):
        note = notices.make(self.user["id"], self.rows[self.one], "更新", "text")
        self.login = self.other
        with patch.object(engine.threads, "inspect_thread") as read:
            with self.assertRaises(engine.Invalid):
                self.e.quick_view(note)
        read.assert_not_called()
        self.rpc.assert_not_called()

    def test_muting_does_not_affect_completions_and_beep_once_per_batch(self):
        e = self.e
        e.inbox.post = Mock()
        config = notices.settings(dict(overrides={self.one: "A", self.two: "off"}))
        self.action("notifications", notifications=config, sound=True)
        for row in self.rows.values():
            row["log_end"] = 120
        e.scan()
        e.inbox.post.reset_mock()
        sound = Mock()
        events = [
            [dict(type="agent_message", phase="commentary", message="progress"),
             dict(type="agent_message", message="new reply")],
            [dict(type="agent_message", message="another reply")],
        ]
        def records(tid, owner, start, end):
            batch = events[0 if start == 120 else 1]
            turn = str(end)
            return [dict(type="task_started", turn_id=turn)] + batch + [
                dict(type="task_complete", turn_id=turn)]

        with patch.dict(sys.modules, {"winsound": sound}), \
                patch.object(engine.history, "notice_events", side_effect=records) as reads:
            for pos in (140, 180, 180):
                for row in self.rows.values():
                    row["log_end"] = pos
                e.scan()
                for tid in (self.one, self.two):
                    self.assertEqual(e.rows[tid]["completed"], 1 if pos == 140 else 2)
        self.assertEqual(sound.MessageBeep.call_count, 2)
        # Each changed segment is read once. Muting affects alerts only.
        self.assertEqual(reads.call_count, 4)
        self.assertEqual([c.args[2:] for c in reads.call_args_list],
                         [(120, 140), (120, 140), (140, 180), (140, 180)])
        self.assertEqual(e.floating_view.completed, 4)
        self.assertEqual([n.text for n in e.inbox.recent],
                         ["another reply", "new reply", "progress"])
        self.assertEqual([call.args[0] for call in e.inbox.post.call_args_list], ["show"] * 3)
        self.assertTrue(all(not n["text"] for n in e.snapshot()["recentNotices"]))
        saved = (self.folder / (self.user["id"] + ".json")).read_text(encoding="utf-8")
        self.assertNotIn("another reply", saved)
        self.assertNotIn("recentNotices", saved)
        self.action("manage", ids=[self.two])
        self.assertFalse(e.inbox.recent)
        self.assertFalse(self.sent)

    def test_orb_notification_preferences_and_click_only_question_navigation(self):
        e, owner = self.e, self.user["id"]
        e.inbox.post = Mock()
        for mode in ("always", "never", "auto"):
            e.orb_option(owner, "quiet", mode)
            self.assertEqual(e.floating_view.options[5], mode)
        e.orb_option(owner, "updates", False)
        with self.assertRaises(engine.Invalid):
            e.orb_option(owner, "quiet", True)
        e.orb_option(owner, "updates", True)
        row = self.rows[self.one]
        row["log_end"] = 10
        e.scan()
        row.update(log_end=20)
        with patch.object(engine.history, "notice_events", return_value=[
                dict(type="request_user_input", call_id="a", turn_id=row["turn_id"])]), \
                patch.object(e, "switch_thread") as navigate:
            e.scan()
            note = e.inbox.recent[0]
            navigate.assert_not_called()
            with self.assertRaises(engine.Invalid):
                e.open_request(self.other["id"], note.key)
            e.open_request(owner, note.key)
            navigate.assert_called_once_with(owner, self.one)
            e.orb_option(owner, "updates", False)
            self.assertFalse(e.rows[self.one]["activity"])
            with self.assertRaises(engine.Invalid):
                e.open_request(owner, note.key)
            self.assertFalse(self.sent)
            self.rpc.assert_not_called()

    def test_sample_recent_and_clear_never_call_queue(self):
        e = self.e
        e.inbox.post = Mock()
        owner = self.user["id"]
        def perform(op, **fields):
            return e.notification_action({"operation": op, "owner": owner, **fields})
        perform("preview", notifications=notices.settings(dict(mode="A")))
        demo = e.inbox.post.call_args.args[1][0]
        self.assertTrue(demo.demo)
        self.assertEqual(e.profile["notifications"]["mode"], "B")
        self.assertFalse(e.inbox.recent)
        with self.assertRaises(engine.Invalid):
            e.quick_send(demo, {}, "never")
        note = notices.make(owner, self.rows[self.one], "任务完成", "sample")
        e.inbox.recent.appendleft(note)
        with self.assertRaises(engine.Invalid):
            perform("open", owner=self.other["id"], key=note.key)
        perform("open", key=note.key)
        e.inbox.post.assert_called_with("show", (note, e.profile["notifications"], True))
        perform("clear")
        with self.assertRaises(engine.Invalid):
            perform("open", key=note.key)
        with self.assertRaises(engine.Invalid):
            perform("send", body="never")
        self.rpc.assert_not_called()
        self.assertFalse(self.sent)

    def test_quick_reply_checks_context_target_and_identity_before_queueing(self):
        e = self.e
        row = self.rows[self.one]
        row.update(prompt="your instruction", preview="more recent update")
        note = notices.make(self.user["id"], row, "实时进度", "original update")
        view = e.quick_view(note)
        for text in ("your instruction", "more recent update", "original update"):
            self.assertIn(text, view["content"])
        row["preview"] = "new context"
        with self.assertRaises(engine.Invalid):
            e.quick_send(note, view, "stale")
        self.assertFalse(self.sent)
        new = e.quick_view(note)
        self.assertEqual(e.quick_send(note, new, "line 1\nline 2"), "已入队")
        self.assertEqual(self.sent, [(self.one, "line 1\nline 2")])
        self.cli.assert_not_called()
        self.queue[self.one].clear()
        self.now += 60
        new = e.quick_view(note)
        self.login = self.other
        with self.assertRaises(engine.Invalid):
            e.quick_send(note, new, "wrong owner")
        with self.assertRaises(engine.Invalid):
            e.quick_view(note)
        self.assertEqual(len(self.sent), 1)

    def test_orb_links_use_the_current_turn_and_do_not_send_or_auto_open(self):
        row = self.rows[self.one]
        row.update(log_end=200, cwd="D:/demo", preview="old summary")
        note = notices.make(self.user["id"], row, "最近一轮", "")
        latest = dict(covered=100, through=200, messages=[
            dict(role="assistant", text="查看[蓝图](./蓝图.pdf)和[项目网页](https://example.org/)。")])
        with patch.object(engine.rounds, "read_turn", return_value=latest), \
                patch.object(engine.os, "startfile", create=True) as browser, \
                patch.object(engine.references, "open_file", return_value="ok") as doc:
            view = self.e.quick_view(note)
            self.assertIn("查看蓝图和项目网页。", view["content"])
            local, web = view["refs"]
            browser.assert_not_called()
            doc.assert_not_called()
            self.e.quick_follow(note, web)
            browser.assert_called_once_with("https://example.org/", "open")
            self.e.quick_follow(note, local)
            doc.assert_called_once_with(r"D:\demo\蓝图.pdf", False)
        self.assertFalse(self.sent)
        self.rpc.assert_not_called()
        self.assertNotIn("蓝图", "".join(p.read_text(encoding="utf8") for p in self.folder.glob("*.json")))

    def test_round_styles_are_read_only_and_share_authorized_link_targets(self):
        owner, tid = self.user["id"], self.one
        self.rows[tid].update(log_end=220, cwd="D:/sample")
        self.e.scan()
        self.e.rows[tid]["completed"] = 2
        body = "## 结果\n- 📄 **看[示例](./sample.md)**"
        snap = dict(through=220, messages=[dict(role="user", text="**原样**"),
                                          dict(role="progress", text="**检查**"),
                                          dict(role="assistant", text=body)])
        note = notices.make(owner, self.rows[tid], "最近一轮", "")
        with patch.object(engine.rounds, "read_turn",
                          side_effect=lambda *args: json.loads(json.dumps(snap))):
            board = self.e.transcript(dict(owner=owner, tid=tid))["messages"]
            view = self.e.quick_view(note)
        self.assertNotIn("blocks", board[0])
        self.assertEqual(board[1]["blocks"][0][0], "heading")
        self.assertEqual(board[2]["blocks"][0][0], "title")
        self.assertEqual(board[2]["text"], body)
        self.assertIn("**原样**", view["content"])
        self.assertIn("•\t📄 看示例", view["content"])
        self.assertTrue(view["styles"][0])
        self.assertEqual(view["refs"][0]["ticket"], board[2]["refs"][0]["ticket"])
        self.assertEqual(self.e.rows[tid]["completed"], 2)
        self.assertFalse(self.sent)

    def test_orb_rejects_stale_targets_swaps_other_threads_and_account_changes(self):
        row = self.rows[self.one]
        row.update(preview="[文档](/D:/demo.pdf) [网页](https://example.org)")
        owner = self.user["id"]
        note = notices.make(owner, row, "回复", "")
        other = notices.make(owner, self.rows[self.two], "回复", "")
        doc, web = self.e.quick_view(note)["refs"]
        with patch.object(engine.os, "startfile", create=True) as browser, \
                patch.object(engine.references, "open_file") as opened:
            for n, ref in [(note, dict(web, target="https://elsewhere.example")),
                           (note, dict(doc, target=r"D:\different.pdf")),
                           (note, dict(doc, kind="web")), (note, dict(web, ticket="")),
                           (note, dict(doc, kind="thread")), (other, web), (other, doc),
                           (notices.sample(owner, "B"), web)]:
                with self.assertRaises(engine.Invalid):
                    self.e.quick_follow(n, ref)
            self.action("manage", ids=[self.two])
            with self.assertRaises(engine.Invalid):
                self.e.quick_follow(note, web)
            self.e.attach(self.other)
            with self.assertRaises(engine.Invalid):
                self.e.quick_follow(note, doc)
            browser.assert_not_called()
            opened.assert_not_called()
        self.assertFalse(self.sent)

    def test_orb_fallback_and_missing_files_do_not_invalidate_a_reply(self):
        row = self.rows[self.one]
        row.update(preview="[文件](D:/absent.pdf) [网页](https://example.org/ok) https://example.org/partial",
                   more=True)
        note = notices.make(self.user["id"], row, "实时进度", "https://example.org/excerpt…")
        view = self.e.quick_view(note)
        doc, web = view["refs"]
        with patch.object(engine.os, "startfile", create=True, side_effect=OSError), \
                patch.object(engine.references, "open_file", side_effect=engine.references.LinkError("文件已移动")):
            with self.assertRaisesRegex(engine.Invalid, "文件已移动"):
                self.e.quick_follow(note, doc)
            with self.assertRaisesRegex(engine.Invalid, "浏览器"):
                self.e.quick_follow(note, web)
        self.assertFalse(self.sent)
        self.assertEqual(self.e.quick_send(note, view, "请补充文件。"), "已入队")

    def test_floating_only_opens_current_visible_thread(self):
        owner = self.user["id"]
        self.action("manage", ids=[self.one])
        with patch.object(engine.os, "startfile", create=True) as launch:
            with self.assertRaises(engine.Invalid):
                self.e.switch_thread(owner, self.one, floating=True)
            with self.assertRaises(engine.Invalid):
                self.e.switch_thread(owner, self.two, floating=True)
            self.e.set_floating(owner, compact=False)
            self.e.switch_thread(owner, self.two, floating=True)
            launch.assert_called_once_with("codex://threads/" + self.two)
            self.assertEqual(self.e.profile["ids"], [self.one])
            self.rows.pop(self.two)
            with self.assertRaises(engine.Invalid):
                self.e.switch_thread(owner, self.two, floating=True)
            with self.assertRaises(engine.Invalid):
                self.e.switch_thread(self.other["id"], self.one, floating=True)
            self.e.disconnect("signed out")
            with self.assertRaises(engine.Invalid):
                self.e.switch_thread(owner, self.one, floating=True)
            self.assertEqual(launch.call_count, 1)
        self.assertFalse(self.sent)
        self.assertFalse(self.rpc.called)

    def test_floating_rejects_invalid_or_failed_writes(self):
        before = self.e.snapshot()
        for value in (False, 1, 0, "true", None, [], {}):
            with self.assertRaises(engine.Invalid):
                self.e.set_floating(self.user["id"], enabled=value)
        with self.assertRaises(engine.Invalid):
            self.e.set_floating(self.user["id"], position=["left", "right"])
        with patch.object(self.e, "save", side_effect=OSError):
            with self.assertRaises(engine.Invalid):
                self.e.set_floating(self.user["id"], position=[42, 81])
        self.assertEqual(before["floating"], self.e.snapshot()["floating"])
        self.assertTrue(self.e.floating_view.enabled)
        self.assertFalse(self.sent)

    def test_hotkeys_survive_restart_and_do_not_cross_profiles(self):
        registry = Mock(return_value="")
        self.e.keys.register = registry
        updated = dict(keymap.DEFAULTS, summon="Ctrl+Alt+L", news="", layout="Ctrl+Alt+F8")
        self.action("shortcuts", shortcuts=updated)
        self.action("density", dense=False)
        registry.assert_called_with({"Ctrl+Alt+L": (self.user["id"], "")})
        other = engine.Engine(self.folder, registry)
        other.attach(self.user)
        self.assertEqual(other.snapshot()["shortcuts"], updated)
        self.assertFalse(other.snapshot()["dense"])
        other.attach(self.other)
        registry.assert_called_with({})
        self.assertEqual(other.snapshot()["shortcuts"], keymap.DEFAULTS)
        self.assertTrue(other.snapshot()["dense"])
        self.assertEqual(keymap.windows_pair("Ctrl+Shift+F8"), (6, 0x77))
        self.assertFalse(self.sent)

    def test_invalid_hotkeys_rejected_and_busy_registration_retains_old(self):
        before = self.e.snapshot()["shortcuts"]
        for field, value in [("board","Alt+2"), ("summon","Ctrl+A"), ("focus","A"),
                             ("search","Ctrl+F12"), ("layout","Alt+F4"), ("review",None)]:
            with self.assertRaises(engine.Invalid):
                self.action("shortcuts", shortcuts=dict(before, **{field:value}))
        self.e.keys.register = Mock(return_value="Ctrl+Alt+L")
        with self.assertRaisesRegex(engine.Invalid, "占用"):
            self.action("shortcuts", shortcuts=dict(before, summon="Ctrl+Alt+L"))
        self.assertEqual(self.e.snapshot()["shortcuts"], before)
        self.assertFalse(self.sent)

    def bind_conversations(self, bindings, **functions):
        self.action("shortcuts", shortcuts=dict(keymap.DEFAULTS, **functions),
                    threadKeys={tid: dict(combo=combo, mode=mode)
                                for tid, (combo, mode) in bindings.items()})

    def test_conversation_keys_follow_ids_and_keep_local_keys_out_of_tray(self):
        native, local = "Ctrl+Alt+1", "Alt+G"
        owner = self.user["id"]
        self.e.keys.register = Mock(return_value="")
        self.rows[self.one]["title"] = self.rows[self.two]["title"] = "同名"
        self.action("manage", ids=[self.two])
        self.bind_conversations({self.one: (native, "codex"), self.two: (local, "board")},
                                summon="Ctrl+Alt+L")
        routes = {native: (owner, self.one), "Ctrl+Alt+L": (owner, "")}
        self.assertEqual(self.e.keys.active, routes)
        self.assertEqual(self.e.profile["ids"], [self.two])
        self.rows[self.one]["title"] = "更名"
        self.rows[self.one] = self.rows.pop(self.one)
        self.e.scan()
        open_ui = Mock()
        with patch.object(engine.os, "startfile", create=True) as launch:
            self.e.hotkey(local, owner, self.two, open_ui)
            self.e.hotkey(native, owner, self.two, open_ui)
            self.e.hotkey(native, self.other["id"], self.one, open_ui)
            self.e.hotkey("Ctrl+Alt+L", owner, "", open_ui)
            open_ui.assert_called_once_with()
            launch.assert_not_called()
            self.e.hotkey(native, owner, self.one, open_ui)
            launch.assert_called_once_with("codex://threads/" + self.one)
        registry = Mock(return_value="")
        restarted = engine.Engine(self.folder, registry)
        restarted.attach(self.user)
        self.assertNotIn(native, restarted.keys.active)
        restarted.scan()
        self.assertEqual(restarted.keys.active, routes)
        self.assertEqual(restarted.snapshot()["threadKeys"], self.e.profile["threadKeys"])
        restarted.attach(self.other)
        self.assertEqual(restarted.keys.active, {})
        self.assertEqual(restarted.snapshot()["threadKeys"], {})
        registry.assert_called_with({})
        self.assertFalse(self.sent)
        self.assertFalse(self.rpc.called)
        self.cli.assert_not_called()

    def test_archived_conversation_is_dormant_and_does_not_transfer_to_same_title(self):
        self.e.keys.register = Mock(return_value="")
        self.bind_conversations({self.one: ("Ctrl+Alt+2", "codex")})
        self.rows[self.two]["title"] = self.rows[self.one]["title"]
        first = self.rows.pop(self.one)
        with patch.object(engine.os, "startfile", create=True) as launch:
            self.e.hotkey("Ctrl+Alt+2", self.user["id"], self.one, Mock())
            launch.assert_not_called()
            self.assertIn("归档", self.e.snapshot()["keyError"])
        self.e.scan()
        self.assertFalse(self.e.keys.active)
        self.assertIn(self.one, self.e.profile["threadKeys"])
        with self.assertRaises(engine.Invalid):
            self.bind_conversations({self.one: ("Ctrl+Alt+4", "codex")})
        self.rows[self.one] = first
        self.e.scan()
        self.assertEqual(self.e.keys.active["Ctrl+Alt+2"][1], self.one)
        self.bind_conversations({})
        self.assertFalse(self.e.keys.active)
        self.assertFalse(self.sent)

    def test_invalid_conversation_bindings_and_duplicate_functions(self):
        self.e.keys.register = Mock(return_value="")
        one = {"combo": "Ctrl+Alt+1", "mode": "codex"}
        for bindings in (None, [], {self.one: None}, {"bad": one}, {uid(): one},
                         {self.one: one, self.two: dict(one, mode="board")},
                         {self.one: dict(one, mode="send")},
                         {self.one: dict(one, combo="Alt+1", mode="board")},
                         {self.one: dict(one, combo="Alt+X")},
                         {self.one: dict(one, combo="Ctrl+Alt+Enter")},
                         {self.one: dict(one, combo="Ctrl+Shift+W")},
                         {self.one: dict(one, combo=[])},
                         {self.one: dict(one, extra="payload")}):
            with self.assertRaises(engine.Invalid):
                self.action("shortcuts", shortcuts=keymap.DEFAULTS, threadKeys=bindings)
        self.assertEqual(self.e.profile["threadKeys"], {})
        self.e.keys.register.assert_not_called()
        self.assertFalse(self.sent)

    def test_global_key_conflict_and_save_error_retain_last_successful_map(self):
        a, b = "Ctrl+Alt+1", "Ctrl+Alt+2"
        self.e.keys.register = Mock(return_value="")
        self.bind_conversations({self.one: (a, "codex")})
        before = self.e.snapshot()
        self.e.keys.register = lambda routes: b if b in routes else ""
        with self.assertRaisesRegex(engine.Invalid, "占用"):
            self.bind_conversations({self.two: (b, "codex")})
        self.assertEqual(self.e.keys.active, {a: (self.user["id"], self.one)})
        self.assertEqual(before["threadKeys"], self.e.profile["threadKeys"])
        self.e.keys.register = Mock(return_value="")
        with patch.object(self.e, "save", side_effect=OSError):
            with self.assertRaisesRegex(engine.Invalid, "保存"):
                self.bind_conversations({self.two: (b, "codex")})
        self.e.keys.register.assert_called_with({a: (self.user["id"], self.one)})
        self.assertEqual(before["threadKeys"], self.e.profile["threadKeys"])
        self.assertEqual(before["rev"], self.e.revision)
        self.assertFalse(self.sent)

    def test_partial_conflict_at_launch_and_retry_registration(self):
        a, b = "Ctrl+Alt+1", "Ctrl+Alt+2"
        self.e.keys.register = Mock(return_value="")
        self.bind_conversations({self.one: (a, "codex"), self.two: (b, "codex")})
        other = engine.Engine(self.folder, lambda routes: a if a in routes else "")
        other.attach(self.user)
        other.scan()
        self.assertEqual(other.keys.active, {b: (self.user["id"], self.two)})
        self.assertIn(a, other.snapshot()["keyError"])
        self.assertEqual(self.e.profile["threadKeys"], other.profile["threadKeys"])
        other.keys.register = Mock(return_value="")
        other.configure("shortcuts", {"shortcuts":keymap.DEFAULTS})
        self.assertEqual(other.keys.active, self.e.keys.active)
        self.assertEqual(other.snapshot()["keyError"], "")
        other.disconnect("signed out")
        self.assertFalse(other.keys.active)

    def test_recording_uses_only_sessionhub_keys_and_expires(self):
        owner, combo = self.user["id"], "Ctrl+Alt+1"
        self.e.keys.register = Mock(return_value="")
        self.bind_conversations({self.one: (combo, "codex")})
        data = dict(owner=owner, ticket=uid())
        with self.assertRaises(engine.Invalid):
            self.e.capture_key(dict(data, owner=self.other["id"]))
        with patch.object(engine.os, "startfile", create=True) as launch, \
             patch.object(keymap, "monotonic", return_value=1) as now:
            self.assertEqual("", self.e.capture_key(data))
            self.e.hotkey("Ctrl+Alt+9", owner, self.one, Mock())
            self.assertEqual("", self.e.capture_key(data))
            self.e.hotkey(combo, owner, self.one, Mock())
            self.assertEqual(combo, self.e.capture_key(data))
            self.assertEqual("", self.e.capture_key(data))
            launch.assert_not_called()
            now.return_value = 5
            self.e.hotkey(combo, owner, self.one, Mock())
            launch.assert_called_once_with("codex://threads/" + self.one)
            self.e.capture_key(data)
            self.e.capture_key(dict(data, stop=True))
            self.e.hotkey(combo, owner, self.one, Mock())
            self.assertEqual(launch.call_count, 2)
        self.assertFalse(self.sent)

    def test_issued_file_links_and_scoped_native_open(self):
        self.rows[self.one].update(preview="[查看文档](D:/demo/sample.pdf)")
        self.e.scan()
        ref = self.e.rows[self.one]["preview_refs"][0]
        data = dict(owner=self.user["id"], tid=self.one, what="open", **ref)
        with patch.object(engine.references, "open_file") as doc:
            self.e.follow(data)
            doc.assert_called_once_with(ref["target"], False)
            for change in (dict(owner="other"), dict(tid=self.two), dict(target="D:/modified.txt"),
                           dict(ticket=""), dict(what="delete")):
                with self.assertRaises(engine.Invalid):
                    self.e.follow(dict(data, **change))
            self.assertEqual(doc.call_count, 1)
        with patch.object(engine.os, "startfile", create=True) as native:
            self.e.follow(dict(data, what="thread"))
            native.assert_called_once_with("codex://threads/"+self.one)
            with self.assertRaises(engine.Invalid):
                self.e.follow(dict(data, what="thread", tid=uid()))
        self.assertFalse(self.sent)

    def test_manual_mixed_input_keeps_original_text_and_bytes_in_one_submission(self):
        body = "  -原文\n 第二行 ✅  "
        image = self.image()
        self.send(body=body, images=[image, image])
        self.assertEqual(self.inputs, [(self.one, [dict(type="text", text=body),
            dict(type="image", url=image), dict(type="image", url=image)])])
        self.cli.assert_not_called()
        self.assertEqual(self.rpc.call_count, 2)
        self.assertNotIn(image, json.dumps(self.e.snapshot()))
        for path in self.folder.glob("*"):
            self.assertNotIn("base64", path.read_text(encoding="utf8"))

    def test_picture_only_does_not_insert_empty_text(self):
        image = self.image()
        self.send(body="  ", images=[image])
        self.assertEqual(self.inputs, [(self.one, [dict(type="image", url=image)])])

    def test_reject_remote_paths_invalid_and_oversize_attachments_before_rpc(self):
        for value in [[self.image()] * 7, self.image(), [None], ["D:/local.jpg"],
                      ["file:///x.png"], ["https://example.org/"], [self.image()+"."],
                      [self.image().replace("image/png", "image/jpeg")], [dict(data="x")],
                      ["data:image/png;base64,ZmFrZQ=="], None]:
            with self.assertRaises(engine.Invalid):
                self.send(images=value)
        with patch.object(pictures, "MAX_BYTES", 90):
            with self.assertRaises(engine.Invalid):
                self.send(images=[self.image(), self.image()])
        self.rpc.assert_not_called()

    def test_replay_rate_limit_revision_owner_and_target_guards(self):
        token = uid()
        self.send(request=token)
        self.queue[self.one].clear()
        with self.assertRaises(engine.Invalid):
            self.send(request=token)
        self.assertIn("相同", self.send()[0]["result"])
        self.assertEqual(self.sent, [(self.one, "first")])
        self.send(body="second")
        for update in [dict(rev=-1), dict(owner=self.other["id"]), dict(ids=[uid()]),
                       dict(ids=[self.one, self.one]), dict(ids=[]), dict(body="  "),
                       dict(expected=None), dict(expected=""), dict(body=None),
                       dict(ids=list(self.rows)), dict(wake=True)]:
            with self.assertRaises(engine.Invalid):
                self.send(**update)
        self.assertEqual(self.sent, [(self.one, "first"), (self.one, "second")])

    def test_existing_queue_never_replaced(self):
        self.queue[self.one].append(uid())
        self.assertIn("已有消息", self.send(images=[self.image()])[0]["result"])
        self.assertFalse(self.sent)
        self.assertEqual(len(self.queue[self.one]), 1)

    def test_send_does_not_invalidate_another_open_reply(self):
        note = notices.make(self.user["id"], self.rows[self.two], "完成", "reply")
        view = self.e.quick_view(note)
        self.send(body="one")
        self.assertEqual(self.e.quick_send(note, view, "two"), "已入队")
        self.assertEqual(self.sent, [(self.one, "one"), (self.two, "two")])

    def test_switch_and_logout_cancel_sends_and_hide_previous_content(self):
        self.login = self.other
        with self.assertRaises(engine.Invalid):
            self.send(body="guard", images=[self.image()])
        other = self.e.snapshot()
        self.assertEqual(other["account"]["id"], self.other["id"])
        for key in ["rows", "catalog", "ids"]:
            self.assertFalse(other[key])
        self.login = self.user
        self.action("verify")
        self.login = None
        with self.assertRaises(engine.Invalid):
            self.send(body="guard")
        self.assertEqual(set(self.e.snapshot()), {"error"})
        self.rpc.assert_not_called()

    def test_periodic_fresh_account_guard(self):
        self.now += 91
        self.login = self.other
        self.e.cycle()
        self.rpc.assert_not_called()
        self.assertEqual(self.e.snapshot()["account"]["id"], self.other["id"])

    def test_history_is_scoped_read_only_and_never_in_snapshots(self):
        request = dict(owner=self.user["id"], tid=self.one)
        before = self.e.snapshot()
        with patch.object(engine.rounds, "read_turn", return_value={"messages": ["sample"]}) as read:
            self.assertEqual(self.e.transcript(request)["messages"], ["sample"])
            self.assertEqual(self.e.snapshot(), before)
            for update in ({"tid": uid()}, {"owner": self.other["id"]}):
                with self.assertRaises(engine.Invalid):
                    self.e.transcript({**request, **update})
            self.login = self.other
            with self.assertRaises(engine.Invalid):
                self.e.transcript(request)
            read.assert_called_once_with(self.one, self.user["id"], None)
        self.rpc.assert_not_called()
        self.assertFalse(self.sent)

    def test_fast_poll_does_not_repeat_the_whole_dashboard_scan(self):
        e = self.e
        self.now = 1800000100
        intervals = []
        def advance(seconds):
            intervals.append(seconds)
            self.now += seconds
            if len(intervals) == 5:
                e.stop.set()
        e.checked = self.now
        e.profile["seconds"] = 5
        with patch.object(e.stop, "wait", side_effect=advance), \
                patch.object(e, "check_signals") as live, patch.object(e,"cycle") as full:
            e.run()
        self.assertEqual(intervals, [2, 2, 1, 2, 2])
        self.assertEqual(live.call_count, 3)
        self.assertEqual(full.call_count, 2)
        self.rpc.assert_not_called()

    def test_work_in_progress_is_zero_and_repeated_completion_counts_once(self):
        e, row = self.e, self.rows[self.one]
        row.update(log_end=10, turn_id="a")
        e.scan()
        emitted = [(11, dict(type="task_started", turn_id="a"))]
        emitted += [(i, dict(type="agent_message", phase="commentary", message="progress"))
                    for i in range(12, 22)]
        emitted += [(22, dict(type="agent_message", phase="final_answer", message="text")),
                    (23, dict(type="error", will_retry=True)),
                    (24, dict(type="task_complete", turn_id="a")),
                    (25, dict(type="turn_complete", turn_id="a")),
                    (26, dict(type="task_started", turn_id="b")),
                    (27, dict(type="task_complete", turn_id="b")),
                    (28, dict(type="task_started", turn_id="c")),
                    (29, dict(type="task_aborted", turn_id="c"))]

        def events(tid, owner, start, end, **kw):
            return [v for p, v in emitted if start < p <= end]
        with patch.object(engine.history, "notice_events", side_effect=events):
            for end, count in [(11, 0), (21, 0), (22, 0), (23, 0), (24, 1), (25, 1),
                               (26, 1), (27, 2), (28, 2), (29, 2), (29, 2)]:
                row["log_end"] = end
                e.scan(periodic=True)
                self.assertEqual(e.floating_view.completed, count)
                self.assertEqual(e.rows[self.one]["completed"], count)
        self.assertFalse(self.sent)

    def test_upgrade_discards_legacy_17_and_restart_does_not_backfill(self):
        path = self.folder / (self.user["id"] + ".json")
        tid = self.one
        old = dict(self.e.profile, viewed={tid: 12}, countSince={tid: 11},
                   readRanges={tid: [[12, 20]]})
        path.write_text(json.dumps(old), encoding="utf-8")
        e = engine.Engine(self.folder, notify=Mock())
        e.attach(self.user)
        self.rows[tid].update(updated=1)
        with patch.object(engine.history, "notice_events") as read:
            e.scan()
            self.rows[tid].update(log_end=90, status="completed")
            e.scan()
            self.assertEqual(e.floating_view.completed, 0)
            self.assertEqual(e.rows[tid]["scanned"], 90)
            self.assertNotIn("unread", e.rows[tid])
            read.assert_not_called()
            saved = json.loads(path.read_bytes())
            for field in ("viewed", "countSince", "readRanges", "completed"):
                self.assertNotIn(field, e.snapshot())
                self.assertNotIn(field, saved)
            self.assertEqual(saved["ids"], old["ids"])
            self.rows[tid].update(log_end=130)
            read.return_value = [dict(type="task_complete", turn_id="new")]
            e.scan()
            self.assertEqual(e.floating_view.completed, 1)
            self.rows[tid].update(log_end=190)
            other = engine.Engine(self.folder, notify=Mock())
            other.attach(self.user)
            other.scan()
            read.assert_called_once_with(tid, self.user["id"], 90, 130)
            self.assertEqual(other.floating_view.completed, 0)
            self.assertFalse(other.inbox.recent)
        self.assertFalse(self.sent)

    def test_read_clear_and_replay_during_same_run(self):
        tid, e = self.one, self.e
        row = self.rows[tid]
        row.update(log_end=10)
        e.inbox.post = Mock()
        e.scan()
        events = [dict(type="task_complete", turn_id=str(n)) for n in (30, 50, 70)]
        row.update(log_end=70, status="completed")
        args = dict(owner=self.user["id"], tid=tid)
        latest = dict(start=50, covered=50, through=70, earlier=True,
                      messages=[dict(role="assistant", text="latest")])
        with patch.object(engine.history, "notice_events", return_value=events), \
                patch.object(engine.rounds, "read_turn", return_value=latest):
            e.scan()
            self.assertEqual(e.floating_view.completed, 3)
            note = notices.make(self.user["id"], row, "最近一轮", "")
            self.assertIn("latest", e.quick_view(note)["content"])
            e.transcript(args)
            e.notification_action(dict(args, operation="clear"))
            self.assertEqual(e.floating_view.completed, 3)
            self.assertFalse(e.inbox.recent)
            with self.assertRaises(engine.Invalid):
                e.clear_completed(self.other["id"])
            e.clear_completed(self.user["id"])
            self.assertEqual(e.floating_view.completed, 0)
            self.assertEqual(e.rows[tid]["completed"], 0)
            row.update(log_end=80)
            e.scan()
            self.assertEqual(e.floating_view.completed, 0)
            self.assertFalse(e.inbox.recent)
            events.append(dict(type="task_complete", turn_id="fresh"))
            row.update(log_end=90)
            e.scan()
            self.assertEqual(e.floating_view.completed, 1)
            self.assertEqual(len(e.inbox.recent), 1)
        self.assertFalse(self.sent)

    def test_interrupted_delta_is_retried_without_recounting(self):
        tid, e = self.one, self.e
        row = self.rows[tid]
        row["log_end"] = 10
        e.inbox.post = Mock()
        e.scan()
        closed = [dict(type="task_complete", turn_id="first"),
                  dict(type="task_complete", turn_id="second")]

        def interrupted():
            yield closed[1]
            raise OSError("busy")

        with patch.object(engine.history, "notice_events",
                          side_effect=[closed[:1], interrupted(), closed]):
            row["log_end"] = 20
            e.scan()
            row["log_end"] = 30
            e.scan()
            self.assertEqual((e.floating_view.completed, e.rows[tid]["scanned"]), (1, 20))
            e.scan()
            self.assertEqual((e.floating_view.completed, e.rows[tid]["scanned"]), (2, 30))
            self.assertEqual(len(e.inbox.recent), 2)
            row["log_end"] = 15
            e.scan()
            self.assertEqual(e.floating_view.completed, 2)
            self.assertEqual(e.rows[tid]["scanned"], 15)
            self.assertFalse(e.inbox.recent)
        self.assertFalse(self.sent)

    def test_orb_progress_setting_keeps_completion_and_individual_choices(self):
        e, tid = self.e, self.one
        owner = self.user["id"]
        e.inbox.post = Mock()
        e.profile["notifications"]["overrides"][self.two] = "off"
        self.rows[tid]["log_end"] = 10
        e.scan()
        with patch.object(engine.history, "notice_events", side_effect=[
            [dict(type="agent_message", phase="commentary", message="old")],
            [dict(type="agent_message", phase="commentary", message="new")],
            [dict(type="agent_message", phase="final_answer", message="answer")],
            [dict(type="task_complete", turn_id=self.rows[tid]["turn_id"])] ]):
            for end, switch, total in ((11,False,0), (12,True,0), (13,True,0), (14,False,1)):
                e.orb_option(owner, "progress", switch)
                self.rows[tid]["log_end"] = end
                e.scan()
                self.assertEqual(e.floating_view.completed, total)
                self.assertEqual(e.floating_view.options[1], switch)
        self.assertEqual([(n.kind, n.text) for n in e.inbox.recent],
                         [("任务完成", "answer"), ("实时进度", "new")])
        self.assertEqual(e.profile["notifications"]["overrides"], {self.two:"off"})
        self.assertFalse(self.sent)

    def test_rechecks_turn_if_new_work_begins_while_verifying(self):
        def verify(timeout, followup, **kwargs):
            self.rows[self.one].update(status="running", turn_id=uid())
            return followup(self.user, self.rpc)

        with patch.object(engine.account, "get_account", verify), self.assertRaises(engine.Invalid):
            self.send(images=[self.image()])
        self.rpc.assert_not_called()

    def test_retired_mark_command_cannot_clear_completions_or_write_chat(self):
        self.rows[self.one].update(log_end=100, preview="reply body", prompt="user body")
        self.e.cycle()
        with patch.object(engine.history, "notice_events",
                          return_value=[dict(type="task_complete", turn_id="a")]):
            self.rows[self.one].update(log_end=200)
            self.e.scan()
            with self.assertRaises(engine.Invalid):
                self.action("mark", tid=self.one, through=200)
            self.assertEqual(self.e.floating_view.completed, 1)
            persisted = (self.folder / (self.user["id"] + ".json")).read_text(encoding="utf8")
            self.assertNotIn("reply body", persisted)
            self.assertNotIn("user body", persisted)
            self.rpc.assert_not_called()

    def test_obsolete_after_offsets_are_rejected_before_reading(self):
        data = dict(owner=self.user["id"], tid=self.one)
        with patch.object(engine.history, "read_history") as read:
            for after in (90, -2, True):
                with self.assertRaises(engine.Invalid):
                    self.e.transcript(dict(data, after=after))
            read.assert_not_called()
        self.rpc.assert_not_called()

    def test_card_reply_rechecks_visible_context_and_preserves_exact_text(self):
        body = "  第一行\n 第二行 👀  "
        self.rows[self.one].update(prompt="ask", preview="reply")
        self.e.cycle()
        before = self.e.rows[self.one]["context"]
        args = dict(ids=[self.one], body=body, wake=False, expected=before)
        for change in (dict(ids=list(self.rows)), dict(ids=[self.two]), dict(wake=True)):
            with self.assertRaises(engine.Invalid):
                self.action("send", **{**args, **change})
        with patch.object(engine.account, "get_account",
                          side_effect=lambda timeout, followup, **_: self.changed_while_checking(followup)):
            with self.assertRaises(engine.Invalid):
                self.action("send", **args)
        self.rpc.assert_not_called()
        self.cli.assert_not_called()
        self.assertNotEqual(before, self.e.rows[self.one]["context"])
        self.rows[self.one]["updated"] += 1  # A background write is not a message.
        args["expected"] = self.e.rows[self.one]["context"]
        self.action("send", **args)
        self.assertEqual(self.sent, [(self.one, body)])

    def test_manual_send_does_not_parse_unrelated_log_tails(self):
        seen = []
        def check(tid, owner):
            seen.append(tid)
            return self.inspect(tid, owner)
        before = self.e.rows[self.one]["context"]
        with patch.object(engine.threads, "inspect_thread", check):
            self.action("send", ids=[self.one], body="one", wake=False, expected=before)
        self.assertGreaterEqual(len(seen), 2)
        self.assertEqual(set(seen), {self.one})
        self.assertEqual(self.sent, [(self.one, "one")])
        self.assertIn(self.two, self.e.rows)
        self.assertEqual(self.e.rows[self.one]["pending"], 1)

    def test_viewing_older_turns_does_not_change_the_session_count(self):
        e, tid = self.e, self.one
        self.rows[tid]["log_end"] = 400
        e.scan()
        e.rows[tid]["completed"] = 3
        req = dict(owner=self.user["id"], tid=tid)
        snap = dict(through=400, messages=[dict(role="assistant", text="reply")],
                    covered=200, start=210, earlier=True, older=False)
        with patch.object(engine.rounds, "read_turn", side_effect=lambda *a: snap.copy()) as reader:
            result = e.transcript(req)
            reader.assert_called_once_with(tid, req["owner"], None)
            self.assertNotIn("earlierUnread", result)
            snap.update(through=210, older=True)
            e.transcript(dict(req, before=210))
            self.assertEqual(e.rows[tid]["completed"], 3)
            for before in (0, False, -3, "100"):
                with self.assertRaises(engine.Invalid):
                    e.transcript(dict(req, before=before))
            self.assertEqual(reader.call_count, 2)
        self.assertFalse(self.sent)

    def changed_while_checking(self, followup):
        self.rows[self.one]["preview"] = "a more recent reply"
        return followup(self.user, self.rpc)

    def test_message_arriving_during_queue_check_prevents_card_send(self):
        def change(method, params):
            self.assertEqual(method, "thread/queue/list")
            self.rows[self.one].update(preview="this changes the decision")
            return {"data": []}
        self.rpc.side_effect = change
        result = self.action("send", ids=[self.one], body="test", wake=False,
                             expected=self.e.rows[self.one]["context"])
        self.assertIn("未入队", result[0]["result"])
        self.assertEqual(self.rpc.call_count, 1)
        self.assertFalse(self.sent)

    def test_retired_actions_cannot_trigger_a_send(self):
        for action in ("create", "toggle", "pauseAll", "remove", "retract", "templates"):
            with self.assertRaises(engine.Invalid):
                self.action(action, ids=[self.one], body="legacy")
        self.e.cycle()
        self.rpc.assert_not_called()

    def test_legacy_rules_are_dormant_and_hidden_after_upgrade(self):
        self.e.profile.update(rules=[dict(active=True, kind="time", tid=self.one,
            at=self.now+30, body="legacy scheduled message", remaining=1)],
            events=[dict(key="sample")], templates=["saved phrase"])
        self.e.profile["shortcuts"].update(review="Ctrl+Enter", board="Alt+8")
        self.e.profile["threadKeys"] = {self.one: dict(mode="board", combo="Ctrl+Alt+1")}
        self.e.save()
        upgrade = engine.Engine(self.folder)
        upgrade.cycle()
        self.now += 60
        upgrade.cycle()
        result = upgrade.snapshot()
        self.assertFalse(set(result) & {"events", "templates", "rules"})
        self.assertNotIn("review", result["shortcuts"])
        self.assertEqual(result["shortcuts"]["board"], "Alt+8")
        self.assertEqual(result["threadKeys"][self.one]["combo"], "Ctrl+Alt+1")
        self.assertFalse(upgrade.profile["rules"][0]["active"])
        self.assertEqual(upgrade.profile["templates"], ["saved phrase"])
        self.rpc.assert_not_called()

    def test_uncertain_send_does_not_retry(self):
        def uncertain(method, params):
            if method == "thread/queue/add":
                raise TimeoutError("response lost")
            return self.fake_rpc(method, params)
        self.rpc.side_effect = uncertain
        self.assertIn("未确认", self.send()[0]["result"])
        self.assertIn("相同", self.send()[0]["result"])
        self.now += 60
        self.e.cycle()
        self.assertEqual(self.rpc.call_count, 2)
        self.assertFalse(self.sent)

    def test_notification_can_queue_an_image_only(self):
        import notices
        note = notices.make(self.user["id"], self.rows[self.one], "已完成", "done")
        view = self.e.quick_view(note)
        self.assertEqual(self.e.quick_send(note, view, "", [self.image()]), "已入队")
        self.assertEqual(self.inputs, [(self.one, [dict(type="image", url=self.image())])])


if __name__ == "__main__":
    unittest.main()
