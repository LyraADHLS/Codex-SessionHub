"""Deterministic local triage of short public excerpts."""
import unittest

import brief


class BriefTests(unittest.TestCase):
    def test_login_and_resolved_updates(self):
        self.assertEqual(brief.signal("请在打开的页面勾选协议，然后用手机扫码登录。")[0], "ask")
        for text in ("**你要怎么把故事讲下去？**", "构建失败的问题已经修好。",
                     "还要继续看之前卡在哪里。"):
            self.assertEqual(brief.signal(text), ("", ""))

    def test_quote_is_evidence_from_the_most_recent_request(self):
        text = "已完成。你希望我继续吗？\n请确认是否保留第二版。"
        self.assertEqual(brief.signal(text), ("ask", "请确认是否保留第二版。"))
        for text in ("需要你提供一份新的样例。", "你选 A 还是 B？", "请授权访问该文件。",
                     "Which option do you prefer?", "Please confirm before I proceed."):
            self.assertEqual(brief.signal(text), ("ask", text))
        self.assertEqual(brief.signal("还剩两步。构建失败，需要检查。")[0], "block")
        self.assertLess(len(brief.signal("请确认这份内容。" + "很长" * 500)[1]), 165)

    def test_examples_no_action_and_code_are_not_decisions(self):
        for text in ("无需你确认。", "目前不需要你提供材料。", "如果你希望我继续，可以再告诉我。",
                     "内容已确认。", "你看这个链接 https://example.test/?hello",
                     "例如，请确认是否继续。", "> 你想保留吗？", "~~~\n请授权访问。\n~~~",
                     "正在检查最新进度。", "No need to respond."):
            self.assertEqual(brief.signal(text), ("", ""), text)

    def test_file_envelopes_are_removed_from_card_only(self):
        raw = '# Files mentioned by the user:\n/secret/path\n## My request:\n看一下'
        self.assertEqual(brief.request_text(raw), "看一下")
        self.assertLessEqual(len(brief.request_text("a" * 99999)), 500)
