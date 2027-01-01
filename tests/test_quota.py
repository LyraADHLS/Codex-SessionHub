"""Offline quota, privacy, layout and async tray regression tests."""
import unittest
from unittest.mock import Mock, patch

import account
import floatpaint
import floatwindow as fw
import localization
import quota
import switcher as sw


def sample(used=31, minutes=10080, reset=9000):
    return dict(usedPercent=used, windowDurationMins=minutes, resetsAt=reset)


class QuotaTests(unittest.TestCase):
    def test_weekly_primary_is_not_mislabeled_as_five_hours(self):
        data = dict(rateLimits=dict(primary=sample(99, 300)),
                    rateLimitsByLimitId=dict(codex=dict(primary=sample(), secondary=None)))
        self.assertEqual(quota.parse(data, 10), (quota.Window(10080, 69, 9000),))
        self.assertEqual(quota.period(10080, localization.DEFAULT), "周额度")
        self.assertEqual(quota.period(300, localization.Language.resolve("en")), "5h limit")

    def test_legacy_and_dual_limits_sorted_by_duration(self):
        data = dict(rateLimits=dict(primary=sample(100), secondary=sample(0, 300, None)))
        self.assertEqual(quota.parse(data, 10), (quota.Window(300, 100, 0), quota.Window(10080, 0, 9000)))
        self.assertEqual(quota.parse(data, 9000), (quota.Window(300, 100, 0),))
        self.assertEqual(quota.parse(dict(rateLimits=dict(primary=sample(17, None))), 10),
                         (quota.Window(0, 83, 9000),))

    def test_invalid_or_model_only_results_are_not_account_quota(self):
        for bad in (None, True, {}, sample(True), sample(-1), sample(101), sample("23"),
                    sample(3, 0), sample(4, 300, -1), sample(5, 300, 10**30)):
            self.assertEqual(quota.parse(dict(rateLimits=dict(primary=bad)), 5), ())
        for result in (None, {}, dict(rateLimits=dict(limitId="other", primary=sample())),
                       dict(rateLimitsByLimitId={"other": {}}, rateLimits=dict(primary=sample()))):
            self.assertEqual(quota.parse(result, 1), ())

    def test_checks_owner_before_and_after_rpc_and_never_exposes_metadata(self):
        owner = account.fingerprint("u", "a")
        sessions = dict(activeSessionId="s", sessions=[dict(isActive=True, sessionId="s",
                        userId="u", selectedWorkspaceAccountId="a", workspaces=[dict(accountId="a")])])
        result = dict(accountId="a", rateLimits=dict(primary=sample(reset=None)), secret="private")
        rpc = Mock(side_effect=lambda name, _: {"account/rateLimits/read": result,
                   "accountSession/list": sessions}[name])
        def signed_in(**kw):
            return kw["followup"]({"id": owner}, rpc)
        with patch.object(account, "get_account", signed_in):
            self.assertEqual(quota.read("b"), ())
            rpc.assert_not_called()
            self.assertEqual(quota.read(owner), (quota.Window(10080, 69, 0),))
            result["accountId"] = "b"
            self.assertEqual(quota.read(owner), ())
            result["accountId"] = "a"
            sessions["sessions"][0]["userId"] = "other"
            self.assertEqual(quota.read(owner), ())

    def test_quota_has_no_conversation_targets_or_badge_effect(self):
        v = sw.View("a", True, items=tuple(sw.Item(str(i), "Title", "m", "", "running", 1)
                                          for i in range(7)))
        for mode in ("chat", "settings", "orb", "alert", "exit"):
            self.assertEqual(sw.Layout(v, mode=mode, show_quota=True).quota_height, 0)
        for size in (180, 230, 320, 390, 1000):
            page = sw.Layout(v, available=size, show_quota=True)
            self.assertLessEqual(page.height, size)
            self.assertEqual(page.hit(22, sw.HEADER), "0")
            self.assertEqual(page.hit(22, page.height - 12), "board")
            for i in range(page.quota_height):
                self.assertEqual(page.hit(25, page.height - sw.FOOTER - i - 1), "")
            self.assertEqual(v.completed, 7)

    def test_zero_is_empty_missing_is_not_zero_and_languages_match(self):
        for lang, zero, failed in (("en", "0% left", "Quota unavailable"),
                                    ("zh-CN", "剩余 0%", "额度暂不可用")):
            view = sw.View("owner", language=localization.Language.resolve(lang))
            layout = sw.Layout(view, show_quota=True)
            c = Mock()
            c.measure.return_value = 40
            floatpaint._quota(c, layout, (quota.Window(10080, 0, 0),))
            self.assertIn(zero, [call.args[0] for call in c.text.call_args_list])
            self.assertEqual(c.box.call_count, 2)
            c.reset_mock()
            floatpaint._quota(c, layout, ())
            self.assertEqual(c.text.call_args.args[0], failed)


class PanelTests(unittest.TestCase):
    def setUp(self):
        p = self.p = fw.Panel(Mock(), quota_reader=Mock())
        p.hwnd, p.u, p.g = 1, Mock(), Mock()
        p.owner, p.xy, p.size = "a", (0, 0), sw.COMPACT
        p.view = p.engine.floating_view = sw.View("a", True, True)
        p.layout = sw.Layout(p.view)
        p.monitor = Mock(return_value=((0, 0, 1920, 1040), 1))
        p._submit = Mock()
        self.clock = self.enterContext(patch.object(fw.time, "time", return_value=100))
        self.worker = self.enterContext(patch.object(fw.threading, "Thread"))
        self.post = self.enterContext(patch.object(fw.tray, "post_notice", side_effect=p.receive))

    def test_background_only_when_open_and_no_duplicate_reads(self):
        p = self.p
        p.refresh_quota()
        self.worker.assert_not_called()
        p.enter("list")
        p.quota_reader.assert_not_called()
        p.enter("orb")
        p.enter("list")
        self.worker.assert_called_once()
        p.quota_reader.return_value = (quota.Window(10080, 65, 180),)
        self.worker.call_args.kwargs["target"]()
        self.assertEqual(p.quota_due, 180)
        self.assertEqual(p.quota[0].remaining, 65)
        p.flip(1)
        p.enter("orb")
        p.enter("list")
        self.worker.assert_called_once()
        self.clock.return_value = 180
        p.handle(fw._TIMER, fw._QUOTA_TIMER, 0)
        self.assertEqual(self.worker.call_count, 2)
        self.assertIsNone(p.quota)
        p.enter("orb")
        p.u.SetTimer.reset_mock()
        self.worker.call_args.kwargs["target"]()
        p.u.SetTimer.assert_not_called()
        self.assertEqual(p.quota, ())

    def test_switch_clears_cache_and_discards_inflight_reply(self):
        p = self.p
        p.enter("list")
        old = p.quota_job
        p.engine.floating_view = sw.View("b", True, True)
        p.refresh()
        p.enter("list")
        new = p.quota_job
        p.receive("quota", ("a", old, (quota.Window(10080, 99, 500),)))
        self.assertIsNone(p.quota)
        self.assertIs(p.quota_job, new)
        p.quota_reader.side_effect = account.AccountError("private")
        self.worker.call_args.kwargs["target"]()
        self.assertEqual(p.quota, ())
        self.assertEqual(p.mode, "list")
        self.assertFalse(p.notice)
        self.assertNotIn("private", str(self.post.call_args))
        self.assertEqual(p.quota_due, 160)
