"""Only synthetic data. The server must reject requests from another site."""
import http.client
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.board = app.Dashboard(Mock(stop=threading.Event()))
        self.addCleanup(self.board.close)

    def test_no_listener_when_using_only_the_orb(self):
        with patch.object(app, "make_server") as make, patch.object(app, "launch") as launch:
            self.board.close()
            self.board.open()
            make.assert_not_called()
            launch.assert_not_called()
        self.assertIsNone(self.board.server)

    def test_first_board_opens_one_server_and_reuses_it(self):
        with patch.object(app, "make_server", wraps=app.make_server) as make, \
                patch.object(app, "launch") as launch:
            self.assertIsNone(self.board.server)
            self.board.open()
            server = self.board.server
            url = "http://" + server.authority + "/#" + server.key
            self.board.open()
            make.assert_called_once_with(self.board.engine)
            self.assertEqual(launch.call_args_list, [call(url, first=True), call(url, first=False)])
            conn = http.client.HTTPConnection(server.authority, timeout=3)
            try:
                conn.request("GET", "/")
                self.assertEqual(conn.getresponse().status, 200)
            finally:
                conn.close()
            self.board.close()
            self.assertEqual(server.fileno(), -1)


class Loopback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Mock()
        cls.engine.snapshot.return_value = {"rows": []}
        cls.server = app.make_server(cls.engine)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.engine.reset_mock()

    def post(self, payload=None, *, headers_only=False, **headers):
        conn = http.client.HTTPConnection(self.server.authority, timeout=3)
        try:
            hdr = {"Origin": "http://" + self.server.authority,
                   "Content-Type": "application/json", "X-SessionHub": self.server.key}
            body = json.dumps(payload or {"action": "state"}).encode()
            if headers_only:
                # Invalid headers are rejected before the server reads a body.
                # Sending it in a second packet races the close on Windows.
                hdr["Content-Length"] = str(len(body))
                body = None
            conn.request("POST", "/api", body, {**hdr, **headers})
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def test_scoped_access(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.post(), 200)
        for override in [{"Origin": "null"}, {"Host": "example.invalid"},
                         {"X-SessionHub": ""}, {"Content-Type": "text/plain"}]:
            self.assertEqual(self.post(headers_only=True, **override), 403)
        self.engine.transaction.assert_not_called()

    def test_larger_payload_is_reserved_for_authenticated_send(self):
        self.engine.transaction.return_value = []
        data = dict(action="send", images=["data:image/png;base64," + "A" * (600 * 1024)])
        self.assertEqual(self.post(data), 200)
        self.engine.transaction.assert_called_once_with("send", data)
        self.assertEqual(self.post(dict(data, action="prefs")), 400)
        for override in ({"Origin": "https://example.org"}, {"X-SessionHub": ""}):
            self.assertEqual(self.post(data, headers_only=True, **override), 403)
        self.assertEqual(self.engine.transaction.call_count, 1)

    def test_updated_panel_and_preview_policy(self):
        conn = http.client.HTTPConnection(self.server.authority, timeout=3)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            page = response.read().decode()
            self.assertIn("img-src 'self' data:", response.getheader("Content-Security-Policy"))
            for retired in ("批量派发", "自动规则", "操作记录", "新建规则", "completion.js",
                            'data-a="refresh"', 'id="keysGo"', 'id="hintOverlay"'):
                self.assertNotIn(retired, page)
            self.assertIn('src="/input.js"', page)
            self.assertNotIn('data-a="exit"', page)
            self.assertIn('title="唤起悬浮球"', page)
            self.assertNotIn("/completion.js", app.STATIC)
        finally:
            conn.close()

    def test_board_can_summon_and_open_settings_but_cannot_exit_or_hide(self):
        with patch.object(app.tray, "post_notice") as post, patch.object(app.tray, "close") as close:
            self.assertEqual(self.post(dict(action="floating", enabled=False)), 200)
            self.assertEqual(self.post(dict(action="orbSettings")), 200)
            self.assertEqual(self.post(dict(action="exit")), 400)
            self.assertEqual(post.call_args_list,
                             [call("reveal", None), call("settings_page", None)])
            close.assert_not_called()
        self.engine.stop.set.assert_not_called()
        self.engine.transaction.assert_not_called()


if __name__ == "__main__":
    unittest.main()
