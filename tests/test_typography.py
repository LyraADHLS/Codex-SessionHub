"""Offline checks for the shared reader layout and its UTF-16 link positions."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notices
import references
import typography as layout


def render(*parts, limit=24000):
    marks = []
    text, refs, _ = references.orb_text([(s, False) for s in parts], "D:/sample", limit, sections=marks)
    return layout.orb(text, refs, marks)


def fragment(text, start, end):
    return text.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le")


class TypographyTests(unittest.TestCase):
    def test_standalone_link_paragraph_preserves_signed_caption_offsets_with_emoji(self):
        marks = []
        body, refs, _ = references.orb_text(
            [("Codex\n## 结果\n\n[图🚀](./graph.png)　[结果](https://example.org/)", False)],
            "D:/sample", sections=marks)
        text, refs, (runs, _) = layout.orb(body, refs, marks, standalone=True)
        self.assertTrue(text.startswith("结果\n"))
        self.assertEqual([fragment(text, ref["start"], ref["end"]) for ref in refs], ["图🚀", "结果"])
        self.assertEqual([r["kind"] for r in refs], ["file", "web"])
        self.assertFalse(any(k == "assistant" for _, _, k in runs))

    def test_cjk_balance_honors_utf16_and_never_modifies_a_prompt(self):
        paragraph = "第一次打开时，用户能直接看到「新建项目」。之前用过的人也可以从最近项目里接着做。"
        self.assertEqual(layout.clause_breaks("🚀\r\n" + paragraph), {3: (40, 21)})
        self.assertFalse(layout.clause_breaks("a long sentence with latin words, wrapped by Windows."))
        self.assertIsNone(layout.focus_index([("你\nAnswer", False)], "Answer"))
        parts = [("Codex\nEarlier", False), ("进度\nAnswer in progress", False)]
        self.assertEqual(layout.focus_index(parts, "Answer in…"), 1)
        self.assertIsNone(layout.focus_index(parts, "in progress"))

    def test_only_real_speakers_are_styled_and_user_content_is_literal(self):
        prompt = "你\n请保留 **原样**\n\nCodex\n## 这不是标题\n\n\n- 你好"
        text, _, (runs, _) = render(prompt, "进度\n正在检查。", "Codex\n## 结果\n**完成**，没有问题。")
        self.assertTrue(text.startswith(prompt))
        self.assertEqual([(style, fragment(text, a, b)) for a, b, style in runs
                          if style in ("user", "progress", "assistant", "title", "strong")],
                         [("user", "你"), ("progress", "进度"), ("assistant", "Codex"),
                          ("title", "结果"), ("strong", "完成")])
        self.assertNotIn("## 结果", text)

    def test_clipped_message_cannot_supply_a_speaker_and_keeps_later_links(self):
        tail = "Codex\n**原文** [文件](./doc.txt)"
        text, refs, (runs, _) = render("你\n" + "X"*45 + tail, limit=len(tail))
        self.assertIn("较长内容已省略", text)
        self.assertIn("**原文**", text)
        self.assertNotIn("assistant", [s[2] for s in runs])
        self.assertEqual(fragment(text, refs[0]["start"], refs[0]["end"]), "文件")

    def test_links_stay_separate_after_emphasis_and_reflow(self):
        reply = ("Codex\r\n## 📄 说明\r\n- **[设计稿](./封面.pdf)**[网页](https://example.org/)\r\n"
                 "1. `Ctrl + V` 后查看 [结果🧭](./报告.md)")
        text, refs, (runs, paras) = render("你\n👋", reply)
        self.assertEqual([r["label"] for r in refs], ["设计稿", "网页", "结果🧭"])
        for ref in refs:
            self.assertEqual(fragment(text, ref["start"], ref["end"]), ref["label"])
        self.assertLess(refs[0]["end"], refs[1]["start"])
        self.assertIn("•\t设计稿", text)
        self.assertIn("1.\tCtrl + V 后查看", text)
        self.assertIn("code", [r[2] for r in runs])
        markers = [p for p in paras if p[5] == "list"]
        self.assertTrue(all(p[3] and p[4] == (p[2] + p[3],) for p in markers))
        self.assertEqual(len(markers), 2)

    def test_nested_marker_and_paragraph_gaps(self):
        text, _, (_, paragraphs) = render("Codex\n**步骤**\n\n1. 第一行\n  - 第二行\n    - 第三行\n\n结束")
        self.assertNotIn("\n\n", text)
        indents = [p[2] for p in paragraphs if p[5] == "list"]
        self.assertEqual(len(indents), 3)
        self.assertLess(indents[0], indents[1])
        self.assertLess(indents[1], indents[2])
        self.assertGreater(paragraphs[-1][1], 0)

    def test_verbatim_code_does_not_create_links_or_format_its_contents(self):
        code = "  **文字**\n\n# 注释\n[示例](https://example.org/)\n- 一行"
        source = "~~~txt\n" + code + "\n~~~\n> 参考 `file.py`\n---\n下一段"
        text, refs, (runs, _) = render("Codex\n" + source)
        self.assertIn(code, text)
        self.assertEqual(refs, [])
        self.assertTrue({"language", "pre", "quote", "code", "rule"} <= {s[-1] for s in runs})
        self.assertNotIn("strong", [s[-1] for s in runs])
        self.assertEqual(layout.board(source, [])[0][0], "language")

    def test_narrow_and_wide_tables_keep_all_labels_and_targets(self):
        for label, narrow in (("设计稿", True), ("这是一个刻意设计得很长的文件标题用来检查窄窗口换行", False)):
            source = ("| 版本 | 材料 |\n| :--- | ---: |\n| 初稿 | [" + label
                      + "](./a.pdf) |\n| 终稿 | **确认** |\n\n后续文字")
            text, refs, (_, paragraphs) = render("Codex\n" + source)
            self.assertIn("后续文字", text)
            self.assertNotIn("---", text)
            head = next(p for p in paragraphs if p[5] == "headrow")
            self.assertEqual(bool(head[4]), narrow)
            self.assertEqual(fragment(text, refs[0]["start"], refs[0]["end"]), label)
            self.assertEqual(refs[0]["target"], r"D:\sample\a.pdf")
            original = list(references.references(source, "D:/sample"))
            kind, _, rows = layout.board(source, original)[0]
            self.assertEqual(kind, "table")
            self.assertEqual(rows[1][1], [("link", 0)])
            self.assertEqual(rows[2][1], [("strong", "确认")])

    def test_untrusted_text_cannot_forge_a_link(self):
        raw = "\0" + "0\0 **[x](javascript:alert(1))** <script>\n[合法](https://example.org/)"
        refs = list(references.references(raw))
        self.assertEqual(len(refs), 1)
        blocks = layout.board(raw, refs)
        self.assertEqual([v for _, _, runs in blocks for kind, v in runs if kind == "link"], [0])
        text, refs, _ = render("Codex\n" + raw)
        self.assertIn("[x](javascript:alert(1))", text)
        self.assertIn("<script>", text)
        self.assertEqual([r["label"] for r in refs], ["合法"])

    def test_unclosed_delimiters_and_literal_code_remain_readable(self):
        raw = "这里有 `**原样**`、**重点 `A`**，2 ** 3 与 **未关闭"
        text, _, (runs, _) = render("Codex\n" + raw)
        self.assertIn("这里有 **原样**、重点 A，2 ** 3 与 **未关闭", text)
        self.assertEqual([fragment(text, a, b) for a, b, k in runs if k == "code"], ["**原样**", "A"])

    def test_compact_preview_is_opt_in_and_preserves_source(self):
        raw = "## **进度**\n- 请看[示例](./说明.md)，按 `Enter`。"
        note = notices.make("owner", dict(id="room", title="标题"), "进度", raw)
        with patch.object(layout, "excerpt", wraps=layout.excerpt) as excerpt:
            self.assertEqual(note.summary(False)["text"], "")
            excerpt.assert_not_called()
            self.assertEqual(note.summary(True)["text"], "进度 · 请看示例，按 Enter。")
            self.assertEqual(note.excerpt, note.summary(True)["text"])
            excerpt.assert_called_once_with(raw)
        self.assertEqual(note.text, raw)

    def test_bounded_formatting_keeps_body_and_links(self):
        self.assertIsNone(layout.board("a"*64001, []))
        self.assertIsNone(layout.board("a\n"*1201, []))
        source = "Codex\n## 核对\n" + "- **逐项**\n"*1000 + "[结尾](./end.md)"
        text, refs, (runs, paragraphs) = render(source)
        self.assertLess(len(paragraphs), 8)
        self.assertLessEqual(len(runs), layout._LIMIT)
        self.assertIn("title", [r[2] for r in runs])
        self.assertEqual(text.count("逐项"), 1000)
        self.assertEqual(fragment(text, refs[0]["start"], refs[0]["end"]), "结尾")
