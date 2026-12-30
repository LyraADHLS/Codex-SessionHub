"""Offline coverage for the shared Windows and dashboard language setting."""
import ast
import http.client
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import engine
import localization
import notices
import references
import switcher
import typography
from localization import Language


class LanguageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_windows_ui_language_and_explicit_choices(self):
        with patch.object(localization.ctypes, "windll", create=True) as win:
            for lang_id, expected in ((0x0804, "zh-CN"), (0x0404, "zh-CN"),
                                      (0x0409, "en"), (0x0411, "en")):
                win.kernel32.GetUserDefaultUILanguage.return_value = lang_id
                self.assertEqual(Language.read(self.folder), Language("auto", expected))
                for fixed in ("zh-CN", "en"):
                    self.assertEqual(Language.resolve(fixed), Language(fixed, fixed))

    def test_invalid_preference_and_failed_save_keep_previous_language(self):
        path = self.folder / "language.txt"
        path.write_bytes(b"\xff")
        e = engine.Engine(self.folder)
        self.assertEqual(e.language.mode, "auto")
        e.set_language("zh-CN")
        with patch.object(localization.os, "replace", side_effect=OSError):
            with self.assertRaises(engine.Invalid):
                e.set_language("en")
        for value in ("", "EN", None, True, [], {}, "../en"):
            with self.assertRaises(engine.Invalid):
                e.set_language(value)
        self.assertEqual(path.read_bytes(), b"zh-CN")
        self.assertEqual(e.language, e.floating_view.language)
        self.assertEqual(e.language.mode, "zh-CN")
        self.assertFalse((self.folder / "language.tmp").exists())

    def test_no_login_no_scan_and_no_implicit_write_to_local_sessions(self):
        changed = Mock()
        e = engine.Engine(self.folder, float_changed=changed)
        with patch.object(engine.account, "get_account") as account, patch.object(e, "scan") as scan:
            e.set_language("en")
            e.set_language("en")
            changed.assert_called_once_with()
            account.assert_not_called()
            scan.assert_not_called()
        self.assertEqual(engine.Engine(self.folder).language, Language("en", "en"))
        self.assertEqual([p.name for p in self.folder.iterdir()], ["language.txt"])

    def test_switch_preserves_profile_signals_messages_and_live_alerts(self):
        e = engine.Engine(self.folder)
        owner = "a" * 64
        e.attach({"id": owner})
        tid = "session"
        row = dict(id=tid, title="发送", status="completed", context="same",
                   completed=3, signals=2, activity="有新提问", preview="消息通知")
        e.catalog[tid] = e.rows[tid] = row
        e.profile["ids"] = [tid]
        e.profile["floating"]["compact"] = False
        e.inbox.recent.append(notices.make(owner, row, notices.COMPLETE, "最近一轮"))
        e.save()
        profile = self.folder / (owner + ".json")
        before = profile.read_bytes(), e.snapshot()
        for mode in ("en", "zh-CN", "auto"):
            e.set_language(mode)
            self.assertEqual(before, (profile.read_bytes(), e.snapshot()))
            orb = e.floating_view
            self.assertEqual((orb.total, orb.completed, orb.waiting), (3, 2, True))
            self.assertEqual(orb.items[0].title, "发送")
            self.assertEqual(e.inbox.recent[0].text, "最近一轮")
            self.assertEqual(orb.language.mode, mode)

    def test_language_buttons_are_available_without_login_or_alerts(self):
        for owner in ("", "demo"):
            layout = switcher.Layout(switcher.View(owner=owner, options=(False,) * 6),
                                     mode="settings")
            self.assertEqual(layout.hit(70, 115), "")
            self.assertEqual(layout.hit(80, switcher.LANGUAGE_TOP + 20), "")
            for mode, left, width in switcher.LANGUAGE_BUTTONS:
                self.assertEqual(layout.hit(left + width/2, switcher.LANGUAGE_TOP + 15),
                                 "language:" + mode)
            self.assertEqual(layout.hit(81, switcher.OPTIONS_END + 69), "exit")

    def test_only_tagged_headings_change_and_links_keep_utf16_offsets(self):
        parts = [("你\n发送\n进度\n任务完成", False),
                 ("进度\n✨ [打开](https://example.org/hello)", False),
                 ("提醒 · 有新提问\n你\nEnglish", False),
                 ("Codex\n🪐 [中文](https://example.org/next)", False)]
        sections = []
        text, refs, _ = references.orb_text(parts, "", sections=sections)
        original = typography.orb(text, refs, sections)
        english, links, (runs, blocks) = typography.localize_labels(*original, Language.resolve("en"))
        self.assertIn("You\n发送\n进度\n任务完成", english)
        self.assertIn("Progress\n✨", english)
        self.assertIn("Alert · Question\n你", english)
        self.assertEqual(len(links), 2)
        raw = english.encode("utf-16-le")
        for r, old in zip(links, original[1]):
            self.assertEqual(raw[2*r["start"]:2*r["end"]].decode("utf-16-le"), r["label"])
            self.assertEqual(r["target"], old["target"])
        self.assertTrue(all(0 <= a < b <= len(raw)//2 for a, b, _ in runs))
        self.assertTrue(all(0 <= block[0] < len(raw)//2 for block in blocks))
        self.assertEqual(typography.localize_labels(*original, Language.resolve("zh-CN")), original)

    def test_shared_catalog_has_all_static_labels_and_valid_fields(self):
        keys = set()

        class Page(HTMLParser):
            def handle_data(self, text):
                if re.search("[一-龥]", text):
                    keys.add(text.strip())

            def handle_starttag(self, tag, attrs):
                for _, value in attrs:
                    if value and re.search("[一-龥]", value):
                        keys.add(value)

        Page().feed((ROOT / "web/index.html").read_text(encoding="utf-8"))
        for path in (ROOT / "web").glob("*.js"):
            keys.update(re.findall(r'\btr\("([^"]+)"', path.read_text(encoding="utf-8")))
        for path in ROOT.glob("*.py"):
            for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                        and call.func.id in ("tr", "translate") and call.args
                        and isinstance(call.args[0], ast.Constant)):
                    keys.add(call.args[0].value)
        keys.update(label for _, label in switcher.OPTIONS)
        keys.update(switcher.QUIET_LABELS.values())
        self.assertEqual(keys - localization.EN.keys(), set())
        for key, text in localization.EN.items():
            self.assertTrue(text.strip())
            self.assertNotRegex(text, '[一-龥<>"]')
            self.assertEqual(sorted(re.findall(r"{\w+}", key)), sorted(re.findall(r"{\w+}", text)))

    def test_scoped_language_endpoint_and_errors(self):
        e = engine.Engine(self.folder)
        server = app.make_server(e)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def post(action, value=None, authorized=True):
            conn = http.client.HTTPConnection(server.authority, timeout=3)
            try:
                conn.request("POST", "/api", json.dumps({"action": action, "language": value}),
                             {"Origin": "http://" + server.authority,
                              "X-SessionHub": server.key if authorized else "invalid",
                              "Content-Type": "application/json"})
                result = conn.getresponse()
                return result.status, json.loads(result.read())
            finally:
                conn.close()

        self.assertEqual(post("language", "en", False)[0], 403)
        self.assertEqual(e.language.mode, "auto")
        self.assertEqual(post("language", "en"), (200, {"language": {"mode": "en", "locale": "en"}}))
        self.assertEqual(post("state")[1]["language"]["locale"], "en")
        self.assertEqual(post("language", "fr"), (400, {"message": "Choose an interface language."}))
        self.assertEqual(e.language.mode, "en")
        self.assertEqual(post("language", "zh-CN")[0], 200)
        self.assertEqual(post("language", 1), (400, {"message": "请选择界面语言。"}))
