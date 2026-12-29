"""Synthetic account lookup checks. No real Codex process or credentials needed."""

import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import account


def sample():
    return {
        "userId": "user-example",
        "workspaceRouting": {"chatgptAccountId": "workspace-a"},
        "account": {"type": "chatgpt", "planType": "plus", "email": "sample@example.com"},
    }


def server(*replies):
    proc = Mock()
    proc.stdout = io.BytesIO(b"".join(json.dumps(obj).encode() + b"\n" for obj in replies))
    proc.stdin = Mock()
    return proc


def sessions():
    return dict(activeSessionId="active", sessions=[dict(
        sessionId="active", isActive=True, userId="user-example",
        selectedWorkspaceAccountId="workspace-a", workspaces=[
            dict(accountId="workspace-a", canAccessWithSession=None, isDeactivated=False)
        ])])


class AccountTests(unittest.TestCase):
    def test_fast_path_checks_exact_session_and_selected_workspace(self):
        expected = account.parse_account(sample())["id"]
        self.assertEqual(account.active_identity(sessions()), expected)
        for field, value in (("userId", None), ("isActive", False),
                             ("selectedWorkspaceAccountId", "elsewhere"),
                             ("sessionId", "old"), ("workspaces", [])):
            response = sessions()
            response["sessions"][0][field] = value
            self.assertFalse(account.active_identity(response))
        for field, value in (("canAccessWithSession", False), ("isDeactivated", True)):
            response = sessions()
            response["sessions"][0]["workspaces"][0][field] = value
            self.assertFalse(account.active_identity(response))
        multiple = sessions()
        multiple["sessions"] *= 2
        self.assertFalse(account.active_identity(multiple))
        self.assertFalse(account.active_identity({"sessions": None}))

    def test_fresh_process_confirms_identity_before_any_queue_rpc(self):
        known = account.parse_account(sample())
        proc = server({"id": 1, "result": {}}, {"id": 2, "result": sessions()},
                      {"id": 3, "result": {"data": []}})
        with patch.object(account, "cli_path", return_value="mock"), \
             patch.object(account.subprocess, "Popen", return_value=proc) as launch:
            def check(profile, rpc):
                self.assertEqual(profile, known)
                return rpc("thread/queue/list", {"threadId": "example"})
            self.assertEqual(account.get_account(active=known, followup=check), {"data": []})
        launch.assert_called_once()
        calls = [json.loads(x.args[0]) for x in proc.stdin.write.call_args_list]
        self.assertEqual([x["method"] for x in calls], [
            "initialize", "initialized", "accountSession/list", "thread/queue/list"])
        self.assertFalse(calls[2]["params"]["refreshWorkspaceMetadata"])

    def test_unknown_local_api_rechecks_canonical_account(self):
        active = account.parse_account(sample())
        other = dict(sample(), userId="other")
        proc = server({"id": 1, "result": {}}, {"id": 2, "error": {}},
                      {"id": 3, "result": other})
        with patch.object(account, "cli_path", return_value="mock"), \
             patch.object(account.subprocess, "Popen", return_value=proc):
            self.assertEqual(account.get_account(active=active), account.parse_account(other))

    def test_conflicting_local_and_full_identities_cannot_submit(self):
        response = sessions()
        response["sessions"][0]["userId"] = "different"
        proc = server({"id": 1, "result": {}}, {"id": 2, "result": response},
                      {"id": 3, "result": sample()})
        callback = Mock()
        with patch.object(account, "cli_path", return_value="mock"), \
             patch.object(account.subprocess, "Popen", return_value=proc), \
             self.assertRaises(account.AccountError):
            account.get_account(active=account.parse_account(sample()), followup=callback)
        callback.assert_not_called()

    def test_identity_includes_workspace(self):
        response = sample()
        profile = account.parse_account(response)
        self.assertEqual(profile["id"], account.fingerprint("user-example", "workspace-a"))
        self.assertNotEqual(profile["id"], account.fingerprint("user-other", "workspace-a"))
        self.assertNotEqual(profile["id"], account.fingerprint("user-example", "workspace-b"))
        self.assertEqual(set(profile), {"id"})
        response["account"].update(email=None, planType="free")
        self.assertEqual(account.parse_account(response), profile)

    def test_incomplete_identity_fails_closed(self):
        for bad in (None, {}, {"account": None}, dict(sample(), account={"type": "apiKey"}),
                    dict(sample(), userId=""), dict(sample(), workspaceRouting=None)):
            with self.assertRaises(account.AccountError):
                account.parse_account(bad)
        self.assertEqual(account.fingerprint(None, "workspace-a"), "")
        self.assertEqual(account.fingerprint("user", " "), "")

    def test_followup_uses_same_server(self):
        proc = server({"id": 1, "result": {}}, {"method": "account/updated"},
                      {"id": 2, "result": sample()}, {"id": 3, "result": {"ok": True}})
        with patch.object(account, "cli_path", return_value="mock"), \
             patch.object(account.subprocess, "Popen", return_value=proc) as launch:
            def check(profile, request):
                self.assertEqual(profile, account.parse_account(sample()))
                return request("test", {"input": 1})

            self.assertTrue(account.get_account(followup=check)["ok"])
            launch.assert_called_once()
        calls = [json.loads(x.args[0]) for x in proc.stdin.write.call_args_list]
        self.assertEqual([x["method"] for x in calls], ["initialize", "initialized", "account/read", "test"])
        self.assertFalse(calls[2]["params"]["refreshToken"])

    def test_rpc_errors_hide_payload_and_skip_followup(self):
        proc = server({"id": 1, "result": {}}, {"id": 2, "error": {"message": "sensitive"}})
        followup = Mock()
        with patch.object(account, "cli_path", return_value="mock"), \
             patch.object(account.subprocess, "Popen", return_value=proc), \
             self.assertRaises(account.AccountError) as error:
            account.get_account(followup=followup)
        self.assertNotIn("sensitive", str(error.exception))
        followup.assert_not_called()
        proc.stdin.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
