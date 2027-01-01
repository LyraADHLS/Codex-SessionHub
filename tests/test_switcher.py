"""Only synthetic data is used to verify layout, privacy and target selection."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import switcher as sw


class SwitcherTests(unittest.TestCase):
    def test_reading_options_stay_independent_of_notifications_and_sign_out(self):
        layout = sw.Layout(sw.View("u", True, options=(False,) * len(sw.OPTIONS)), mode="settings")
        empty = sw.Layout(sw.View(), mode="settings")
        for x, y, key in ((135, 18, "font"), (140, 52, "smaller"), (216, 52, "bigger")):
            self.assertEqual(layout.hit(x, sw.TYPE_TOP + y), key)
            self.assertEqual(empty.hit(x, sw.TYPE_TOP + y), "")
        self.assertEqual(layout.hit(175, sw.TYPE_TOP + 54), "")
        for stored in (None, {"font": "../files.ttf", "fontSize": 100},
                       {"font": [], "fontSize": True}, {"fontSize": 18.0}):
            self.assertEqual(sw.preferences(stored), sw.DEFAULTS)

    def test_only_the_conversation_expands_and_fits_the_work_area(self):
        view = sw.View("user", True, True, chat_size=(768, 800))
        self.assertEqual(sw.Layout(view, mode="orb").width, 44)
        self.assertEqual(sw.Layout(view, mode="list").width, 316)
        self.assertEqual(sw.Layout(view, mode="alert").width, 284)
        self.assertEqual(sw.Layout(view, mode="chat").width, 768)
        self.assertEqual(sw.fit_chat((), (0, 0, 3072, 1824), 2), (540, 588))
        self.assertEqual(sw.fit_chat(view.chat_size, (-1050, 10, 0, 935), 1.75), (600, 528))
        self.assertEqual(sw.fit_chat(view.chat_size, (0, 0, 1920, 1040), 1), (768, 800))
        self.assertEqual(view.chat_size, (768, 800))

    def test_dragging_every_edge_keeps_the_opposite_side_fixed(self):
        work = (-3200, -640, 0, 1500)
        for scale in (1, 1.25, 1.5, 1.75, 2, 2.5):
            xy = (-2200, -270)
            size = tuple(round(n * scale) for n in sw.CHAT_DEFAULT)
            for edge in ("n", "e", "s", "w", "nw", "ne", "sw", "se"):
                gesture = sw.ChatResize(edge, (0, 0), xy, size, scale, work)
                for delta in ((-101, 34), (90, -120), (0, 0), (9000, 8200), (-5000, -4300)):
                    result, logical = gesture.at(delta)
                    fitted = sw.fit_chat(logical, work, scale)
                    self.assertEqual(fitted, logical)
                    pixels = tuple(round(v * scale) for v in logical)
                    self.assertEqual(sw.place(work, pixels, result), result)
                    for axis, (start, end) in enumerate((("w", "e"), ("n", "s"))):
                        if start not in edge:
                            self.assertEqual(result[axis], xy[axis])
                        if end not in edge:
                            self.assertEqual(result[axis]+pixels[axis], xy[axis]+size[axis])
                        self.assertGreaterEqual(logical[axis], sw.CHAT_MIN[axis])

    def test_edge_zones_leave_navigation_and_input_accessible(self):
        w, h = sw.CHAT_DEFAULT
        for edge, x, y in [("nw", 8, 9), ("se", w-8, h-8), ("sw", 9, h-9),
                           ("ne", w-8, 9), ("n", 70, 3), ("s", 150, h-4),
                           ("w", 2, 140), ("e", w-3, 200)]:
            self.assertEqual(sw.resize_edge(w, h, x, y), edge)
        for x, y in [(24, 24), (w-26, 24), (15, 238), (w-60, h-30), (-1, 60)]:
            self.assertFalse(sw.resize_edge(w, h, x, y))

    def test_window_size_preference_accepts_only_valid_dimensions(self):
        for value in (True, "500", 0, [1, 1], [500], [400, 359], [400, True],
                      [710.4, 650], [600, None], [360, 9999999]):
            self.assertIsNone(sw.preferences(dict(chatSize=value))["chatSize"])
        self.assertEqual(sw.preferences({"chatSize": [520, 700]})["chatSize"], [520, 700])

    def test_projection_is_text_free_stable_and_profile_scoped(self):
        catalog = {
            i: dict(id=i, title="同名" if i != "third" else "其他",
                    cwd="private path", model="gpt-example-astra")
            for i in ("first", "second", "third")
        }
        rows = {"first": dict(status="completed", flag="ask", completed=True, preview="secret"),
                "second": dict(status="running", prompt="secret")}
        profile = dict(ids=["second", "first", "removed"], floating=sw.preferences({"enabled": True, "compact": False}),
                       threadKeys={"second": dict(combo="Ctrl+Alt+2", mode="codex"),
                                   "first": dict(combo="Alt+G", mode="board")})
        view = sw.project({"id": "owner"}, profile, catalog, rows)
        self.assertEqual([r.tid for r in view.items], ["second", "first", "third"])
        self.assertEqual((view.running, view.completed), (1, 1))
        self.assertEqual(view.items[0].model, "GPT-example Astra")
        self.assertNotEqual(view.items[0].title, view.items[1].title)
        self.assertEqual(view.items[1].status, "attention")
        self.assertEqual(view.items[2].status, "untracked")
        self.assertEqual(view.items[0].combo, "Ctrl+Alt+2")
        self.assertEqual(view.items[1].combo, "")
        self.assertNotIn("secret", repr(view))
        self.assertNotIn("private path", repr(view))
        rows["first"]["completed"] = False
        self.assertEqual(view.completed, 1)
        profile["floating"]["enabled"] = False
        self.assertTrue(sw.project({"id": "owner"}, profile, catalog, rows).enabled)
        self.assertTrue(sw.project(None, None, {}, {}).enabled)
        self.assertTrue(sw.preferences(dict(enabled=False))["enabled"])

    def test_pagination_boundaries_cannot_target_a_neighbor_or_empty_row(self):
        v = sw.View("u", True, items=tuple(
            sw.Item(str(i), "标题", "", "", "running", False) for i in range(13)))
        first = sw.Layout(v)
        self.assertEqual(first.pages, 3)
        self.assertEqual(first.hit(40, sw.HEADER - 1), "drag")
        self.assertEqual(first.hit(40, sw.HEADER), "0")
        self.assertEqual(first.hit(40, sw.HEADER + sw.ROW), "1")
        self.assertEqual(first.hit(40, sw.HEADER + sw.ROW * sw.MAX_ROWS), "board")
        self.assertEqual(first.hit(sw.WIDTH - 94, first.height - 19), "")
        self.assertEqual(first.hit(sw.WIDTH - 20, first.height - 19), "next")
        last = sw.Layout(v, 99)
        self.assertEqual(last.hit(40, sw.HEADER), "12")
        self.assertEqual(last.hit(40, sw.HEADER + sw.ROW), "")
        self.assertEqual(last.hit(sw.WIDTH - 94, last.height - 19), "prev")
        self.assertEqual(last.hit(sw.WIDTH - 20, last.height - 19), "")
        self.assertEqual(last.hit(-1, 20), "")
        self.assertEqual(sw.Layout(v, -10, 230).limit, 3)
        self.assertEqual(sw.Layout(v, 1, 230).hit(26, 70), "3")

    def test_badge_and_list_include_each_completion_even_if_next_turn_is_running(self):
        catalog = {"a": {"title": "A"}, "b": {"title": "B"}, "c": {"title": "C"}}
        rows = {"a": dict(status="running", completed=2), "b": dict(status="completed", completed=3),
                "c": dict(status="running", completed=0)}
        p = dict(ids=list(rows), floating=sw.preferences({}), threadKeys={})
        for compact in (True, False):
            p["floating"]["compact"] = compact
            view = sw.project({"id": "owner"}, p, catalog, rows)
            self.assertEqual((view.completed, view.running), (5, 2))
            if not compact:
                self.assertEqual([it.completed for it in view.items], [2, 3, 0])

    def test_read_signals_disappear_in_both_modes_and_settings_can_still_reset_total(self):
        profile = dict(ids=["a"], floating=sw.preferences({}), threadKeys={})
        for compact in (True, False):
            profile["floating"]["compact"] = compact
            view = sw.project({"id": "u"}, profile, {"a": {"title": "test"}},
                              {"a": dict(completed=3, signals=0, status="completed")})
            self.assertEqual((view.completed, view.total), (0, 3))
            self.assertEqual(sw.Layout(view, mode="settings").hit(202, sw.OPTIONS_END + 20), "clearCount")
            if not compact:
                self.assertEqual(view.items[0].completed, 0)

    def test_orb_projection_counts_only_and_ignores_titles(self):
        profile = dict(ids=["one"], floating=sw.preferences({"enabled": True}))
        catalog = dict(one={"title": "private"}, extra={"title": "private two"})
        rows = dict(one=dict(status="running", completed=True))
        view = sw.project({"id": "u"}, profile, catalog, rows)
        self.assertTrue(view.compact)
        self.assertEqual((view.running, view.completed), (1, 1))
        self.assertEqual(view.items, ())
        self.assertNotIn("private", repr(view))
        catalog["one"]["title"] = "different"
        self.assertEqual(view, sw.project({"id": "u"}, profile, catalog, rows))
        self.assertEqual(sw.COMPACT, (44, 44))

    def test_header_compact_and_disconnected_views(self):
        layout = sw.Layout(sw.View("user", True))
        self.assertEqual(layout.hit(sw.WIDTH - 52, 21), "settings")
        self.assertEqual(layout.hit(sw.WIDTH - 20, 26), "collapse")
        self.assertEqual(layout.hit(90, 78), "")
        compact = sw.Layout(sw.View("user", True, True))
        self.assertEqual(compact.hit(22, 20), "expand")
        self.assertEqual(compact.hit(150, 20), "")
        waiting = sw.Layout(sw.View(enabled=True))
        self.assertEqual(waiting.hit(sw.WIDTH - 52, 21), "settings")
        self.assertEqual(waiting.hit(sw.WIDTH - 20, 26), "collapse")

    def test_dock_and_restore_after_monitor_change_or_collapse(self):
        work = (-1920, -100, 0, 980)
        size = (592, 740)
        self.assertEqual(sw.place(work, size, (240, 1200)), (-592, 240))
        self.assertEqual(sw.place(work, size, (-1915, -88), snap=12), (-1920, -100))
        for xy in [(-1920, -100), (-592, 240), (-1450, -21), (-1200, 35)]:
            pin = sw.anchor(work, xy, size)
            self.assertEqual(sw.anchored(work, size, pin), xy)
            smaller = sw.anchored(work, sw.COMPACT, pin)
            self.assertEqual(sw.anchor(work, smaller, sw.COMPACT), pin)
        primary = (0, 0, 2000, 1000)
        self.assertEqual(sw.place(primary, size, (-1900, -200)), (0, 0))

    def test_close_always_means_fold_and_quit_requires_settings_confirmation(self):
        view = sw.View("account", True, True)
        for mode in ("list", "settings", "exit", "alert"):
            surface = sw.Layout(view, mode=mode)
            self.assertEqual(surface.hit(surface.width - 20, 24), "collapse")
        for owner in ("", "account"):
            v = sw.View(owner, True, True)
            settings = sw.Layout(v, mode="settings")
            self.assertEqual(settings.hit(200, 72), "enabled" if owner else "")
            self.assertEqual(settings.hit(112, sw.OPTIONS_END + 70), "exit")
            self.assertEqual(settings.hit(200, 113), "progress" if owner else "")
            self.assertEqual(settings.hit(200, 155), "preview" if owner else "")
            self.assertEqual(settings.hit(202, sw.OPTIONS_END + 20), "")
            self.assertEqual(settings.hit(145, 175), "sound" if owner else "")
            self.assertEqual(settings.hit(145, 216), "updates" if owner else "")
            self.assertEqual(settings.hit(145, 253), "quiet" if owner else "")
            confirmation = sw.Layout(v, mode="exit")
            self.assertEqual(confirmation.hit(62, 140), "back")
            self.assertEqual(confirmation.hit(196, 140), "quit")
            self.assertEqual(confirmation.hit(118, 140), "")
        alert = sw.Layout(view, mode="alert")
        self.assertEqual(alert.hit(172, 51), "read")
        self.assertEqual(alert.hit(alert.width, 20), "")

    def test_bad_old_window_settings_use_defaults(self):
        for pos in (True, "abc", [1], [None, 5], [1, False], [0, 9999999]):
            self.assertEqual(sw.preferences({"enabled": 1, "position": pos, "compact": "yes"}),
                             sw.DEFAULTS)
        self.assertEqual(sw.preferences(None), sw.DEFAULTS)
        self.assertEqual(sw.preferences({"position": [-300, 5]})["position"], [-300, 5])
