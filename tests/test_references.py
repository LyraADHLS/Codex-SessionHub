"""Offline checks for source links, browser offsets and local OS routing."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import references as links


class ReferenceTests(unittest.TestCase):
    def test_orb_labels_match_control_offsets_after_normalization_and_adjacent_links(self):
        parts = [("你\r\n🧭 发给我", False),
                 ("Codex\r已整理[清单 📝](./列 表.xlsx)[说明](https://example.org/a_(b))。"
                  "\n见 https://example.org/more，或 ![插图](/D:/demo/picture.png)", False)]
        text, refs, truncated = links.orb_text(parts, "D:/demo")
        self.assertFalse(truncated)
        self.assertIn("你\n🧭 发给我\n\nCodex\n已整理清单 📝\u2009说明。", text)
        self.assertEqual([r["target"] for r in refs],
                         [r"D:\demo\列 表.xlsx", "https://example.org/a_(b)",
                          "https://example.org/more", r"D:\demo\picture.png"])
        raw = text.encode("utf-16-le")
        for ref in refs:
            self.assertEqual(raw[2*ref["start"]:2*ref["end"]].decode("utf-16-le"), ref["label"])

    def test_orb_truncated_prefix_does_not_activate_fragments_or_code(self):
        head = "x" * 12000 + " [lost](https://example.org/"
        tail = "D:/part.txt) [保留](D:/good.pdf)"
        text, refs, cut = links.orb_text([(head + tail, False)], "", len(tail))
        self.assertTrue(cut)
        self.assertTrue(text.endswith("D:/part.txt) 保留"))
        self.assertEqual([r["label"] for r in refs], ["保留"])
        self.assertEqual(text[refs[0]["start"]:refs[0]["end"]], "保留")
        head = "~~~text\n" + "example\n" * 2000
        tail = "https://example.org/ignore\n~~~\n[保留](D:/ok.txt)"
        text, refs, cut = links.orb_text([(head + tail, False)], "", len(tail))
        self.assertEqual([r["label"] for r in refs], ["保留"])
        self.assertTrue(cut)
        self.assertTrue(text.endswith("~~~\n保留"))

    def test_orb_clipping_and_fence_scope_are_per_message(self):
        parts = [("~~~\nhttps://example.org/example", False),
                 ("[OK](https://example.org/ok) https://example.org/not-finished", True),
                 ("[No](javascript:alert(1)) [share](file://server/test)", False)]
        text, refs, _ = links.orb_text(parts, "D:/project")
        self.assertEqual([r["label"] for r in refs], ["OK"])
        self.assertEqual(text[refs[0]["start"]:refs[0]["end"]], "OK")
        plain = [("abc", False), ("456", False), ("a b", False)]
        full = "\n\n".join(s for s, _ in plain)
        for size in range(1, len(full)+1):
            actual, refs, cut = links.orb_text(plain, "", size)
            prefix = "较长内容已省略，请到原会话查看。\n\n" if cut else ""
            self.assertEqual(actual, prefix + full[-size:])
            self.assertFalse(refs)

    def test_long_reply_captures_a_split_link_and_later_targets(self):
        body = "😀" + "x" * 990 + "[完整文件](D:/out/photo.png)" + "正文" * 200
        body += "[附录](https://example.org/end)"
        extra = links.after_preview(body, "D:/work", 1000)
        self.assertEqual([r["label"] for r in extra], ["完整文件", "附录"])
        self.assertFalse(links.after_preview(body, "D:/work", len(body)))
        self.assertEqual(len(links.after_preview("X" * 1000 + "[a](D:/a.png)"*50, "", 1000)), 12)

    def test_mixed_text_and_utf16_offsets(self):
        text = ("🧭 [项目 A](</D:/demo/试验 (稿).md>)，"
                "![图](file:///D:/demo/a%20b.png) [说明](https://example.org/c_(a)?i=1&b=2)"
                "以及[脚本](src/tool.py#L26) https://example.net/q。")
        refs = list(links.references(text, "D:/demo"))
        self.assertEqual([r["kind"] for r in refs], ["file", "file", "web", "file", "web"])
        self.assertEqual(refs[0]["target"], r"D:\demo\试验 (稿).md")
        self.assertEqual(refs[1]["target"], r"D:\demo\a b.png")
        self.assertEqual(refs[2]["target"], "https://example.org/c_(a)?i=1&b=2")
        self.assertEqual(refs[3]["target"], r"D:\demo\src\tool.py")
        self.assertEqual(refs[4]["target"], "https://example.net/q")
        raw = text.encode("utf-16-le")
        for r in refs:
            self.assertIn(r["label"], raw[2*r["start"]:2*r["end"]].decode("utf-16-le"))

    def test_incomplete_and_code_blocks(self):
        self.assertFalse(list(links.references("~~~\n[x](D:/fake.txt)\n~~~")))
        self.assertFalse(list(links.references("[x](D:/fake.tx", clipped=True)))
        self.assertFalse(list(links.references("https://example.org/incom", clipped=True)))
        self.assertEqual(next(links.references("查看 \x60D:\\demo\\my file.pdf\x60"))["kind"], "file")

    def test_anchor_and_no_network_locations(self):
        ref = links.destination("/D:/demo/show.html#dual")
        self.assertEqual(links.split_section(ref[1]), (r"D:\demo\show.html", "dual"))
        self.assertEqual(links.split_section("D:/p.pdf#page=3"), ("D:/p.pdf", "page=3"))
        for raw in ("javascript:alert(1)", "data:text/html,hi", "file://network/a",
                    "file:////network/a", "//network/a", r"\\server\share\a", r"\\?\C:\demo\file",
                    "C:/x.sql:ads", "C:/NUL.txt", "C:/tmp/CON", "D:/a\nb.txt", "C:relative",
                    "D:/a%00.txt", "https://user:pass@example.org", "https://example.org:bad",
                    "../unrelated.txt", "codex://threads/new?prompt=test", "cmd.exe /k test"):
            self.assertIsNone(links.destination(raw,"D:/work"), raw)

    def test_bound_to_displayed_file_account_thread_and_service(self):
        issuer = links.LinkPass()
        ref = issuer.collect("[x](/D:/demo/doc.pdf)", {"id": "abc"}, "owner")[0]
        path, ticket = ref["target"], ref["ticket"]
        issuer.validate("owner","abc",path,ticket)
        for args in (("other","abc",path,ticket),("owner","def",path,ticket),
                     ("owner","abc","D:/other.pdf",ticket),("owner","abc",path,""),
                     ("owner","abc",None,ticket)):
            with self.assertRaises(links.LinkError):
                issuer.validate(*args)
        with self.assertRaises(links.LinkError):
            links.LinkPass().validate("owner", "abc", path, ticket)

    def test_dispatch_without_executing_any_file(self):
        with tempfile.TemporaryDirectory() as d, patch.object(links, "_check_disk"), \
                patch.object(links.os, "startfile", create=True) as opened, \
                patch.object(links.subprocess, "Popen") as popen, \
                patch.dict(links.os.environ, {"SystemRoot":d}):
            root = Path(d).resolve()
            sample = root/"part (1).pdf"
            sample.touch()
            links.open_file(str(sample))
            opened.assert_called_once_with(str(sample),"open")
            opened.reset_mock()
            links.open_file(str(sample), True)
            self.assertEqual(popen.call_args.args[0][-1],str(sample))
            self.assertIn("/select,", popen.call_args.args[0])
            for filename in ["test.exe","shortcut.lnk","malware.url","file.unknown"]:
                path = root/filename
                path.touch()
                links.open_file(str(path))
                self.assertIn("/select,", popen.call_args.args[0])
            script = root/"test.cmd"
            script.touch()
            links.open_file(str(script))
            self.assertTrue(popen.call_args.args[0][0].endswith("notepad.exe"))
            opened.assert_not_called()
            links.open_file(str(root))
            opened.assert_called_once_with(str(root),"explore")
            with self.assertRaises(links.LinkError):
                links.open_file(str(root/"not-found.txt"))

    def test_doc_fragment_sent_to_browser_and_never_part_of_filename(self):
        with tempfile.TemporaryDirectory() as d, patch.object(links, "_check_disk"), \
                patch.object(links.subprocess, "Popen") as launch, \
                patch.dict(links.os.environ, {"SystemRoot": d, "ProgramFiles(x86)":d}):
            browser = Path(d)/"Microsoft/Edge/Application/msedge.exe"
            browser.parent.mkdir(parents=True)
            browser.touch()
            doc = Path(d)/"test abc.html"
            doc.touch()
            links.open_file(str(doc)+"#dual")
            self.assertEqual(launch.call_args.args[0], [str(browser), doc.resolve().as_uri()+"#dual"])
