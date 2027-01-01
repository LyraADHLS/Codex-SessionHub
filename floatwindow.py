"""One Win32 orb window. Only its explicit conversation editor takes focus."""
import ctypes as C
import math
import queue
from collections import deque
from dataclasses import replace
import time
import threading
from ctypes import wintypes as W

import activity
import notices
import nativeinput
import nativereader
import popups
import tray
from floatpaint import Canvas, draw, badge, badge_width, graphics, installed_faces, reading_face
from winpaint import Artwork, bind
from switcher import (OPTIONS, WIDTH, HEADER, ROW, FOOTER, PAGES, CHAT_MIN, ChatResize, Layout,
                      View, place, anchored, anchor, fit_chat, MIN_FONT, MAX_FONT)

_WARNING_TIMER, _SPARK_TIMER, _ALERT_TIMER, _GLOW_TIMER = 1, 2, 3, 4
_QUOTA_TIMER = 5
SPARK_SECONDS = .42
_WM_PAINT, _WM_CLOSE, _WM_ERASEBKGND = 15, 16, 20
_WM_ACTIVATE = 6
_WM_MOUSEACTIVATE, _WM_SETCURSOR = 33, 32
_MOVE, _DOWN, _UP, _WHEEL, _LEAVE = 0x200, 0x201, 0x202, 0x20A, 0x2A3
_TIMER, _CAPTURECHANGED, _CANCEL = 0x113, 0x215, 0x1F
_DISPLAYCHANGE, _SETTINGCHANGE, _DPI = 0x7E, 0x1A, 0x2E0
_RESIZE_CURSORS = {"nw": 32642, "se": 32642, "ne": 32643, "sw": 32643,
                   "w": 32644, "e": 32644, "n": 32645, "s": 32645}


class _Monitor(C.Structure):
    _fields_ = [("size", W.DWORD), ("screen", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


class _Paint(C.Structure):
    _fields_ = [("dc", W.HDC), ("erase", W.BOOL), ("rect", W.RECT), ("restore", W.BOOL),
                ("inc", W.BOOL), ("reserved", W.BYTE * 32)]


class _Track(C.Structure):
    _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("hwnd", W.HWND), ("time", W.DWORD)]


def native(user):
    graphics()
    n, hwnd = C.c_int, W.HWND
    bind(user.BeginPaint, W.HDC, hwnd, C.POINTER(_Paint))
    bind(user.EndPaint, W.BOOL, hwnd, C.POINTER(_Paint))
    bind(user.InvalidateRect, W.BOOL, hwnd, C.POINTER(W.RECT), W.BOOL)
    bind(user.SetWindowPos, W.BOOL, hwnd, hwnd, n, n, n, n, W.UINT)
    bind(user.SetWindowRgn, n, hwnd, W.HRGN, W.BOOL)
    bind(user.ShowWindow, W.BOOL, hwnd, n)
    bind(user.SetCapture, hwnd, hwnd)
    bind(user.ReleaseCapture, W.BOOL)
    bind(user.TrackMouseEvent, W.BOOL, C.POINTER(_Track))
    bind(user.LoadCursorW, W.HANDLE, W.HINSTANCE, W.LPVOID)
    bind(user.SetCursor, W.HANDLE, W.HANDLE)
    bind(user.MonitorFromPoint, W.HMONITOR, W.POINT, W.DWORD)
    bind(user.GetMonitorInfoW, W.BOOL, W.HMONITOR, C.POINTER(_Monitor))
    g = C.WinDLL("gdi32")
    bind(g.CreateRoundRectRgn, W.HRGN, n, n, n, n, n, n)
    bind(g.DeleteObject, W.BOOL, W.HANDLE)
    bind(g.CreateEllipticRgn, W.HRGN, n, n, n, n)
    bind(g.CombineRgn, n, W.HRGN, W.HRGN, W.HRGN, n)
    bind(user.SystemParametersInfoW, W.BOOL, W.UINT, W.UINT, W.LPVOID, W.UINT)
    dpi = C.WinDLL("shcore").GetDpiForMonitor
    bind(dpi, C.c_long, W.HMONITOR, n, C.POINTER(W.UINT), C.POINTER(W.UINT))
    return g, dpi


def outline_region(g, size, scale, tiny, badge_size):
    """Create the exact visible and clickable area. The caller owns the region."""
    w, h = size
    if not tiny:
        r = round(36 * scale)
        return g.CreateRoundRectRgn(0, 0, w + 1, h + 1, r, r)
    region = g.CreateEllipticRgn(0, 0, w, h)
    if badge_size and region:
        d = round(17 * scale)
        corner = g.CreateRoundRectRgn(round((44 - badge_size) * scale), 0, w + 1, d + 1, d, d)
        if corner:
            g.CombineRgn(region, region, corner, 2)  # RGN_OR
            g.DeleteObject(corner)
    return region


class Panel:
    """Callbacks here never wait for the engine lock or start a Codex turn."""

    def __init__(self, engine, quota_reader=None):
        self.engine = engine
        self.quota_reader = quota_reader
        self.quota = self.quota_job = None
        self.quota_due = 0.
        self.hwnd = self.icon = None
        self.view = View(enabled=True, compact=True)
        self.mode, self.page = "orb", 0
        self.layout = Layout(self.view)
        self.hover = self.pressed = self.notice = ""
        self.dragged = self.sizing = False
        self.scale = 1
        self.jobs = None
        self.art = Artwork()
        self.frame = self.frame_key = self.shape = None
        self.spark = self.last_spark = 0.
        self.pin = ()
        self.chat = popups.Conversation(self)
        self.alert = None
        self.alerts = deque(maxlen=notices.LIMIT)
        self.deferred = set()
        self.recap_prefs = None
        self.recap_targets = frozenset()
        self._watch = self._desktop_sample = None
        self.glow = None
        self.glow_until = 0.
        self.remaining = self.expires = 0.
        self.owner = ""
        self.return_to = "orb"
        self.saving = set()
        self.pending_pin = ()
        self.chat_size, self.chat_xy = (), ()
        self.enlarged = False
        self.resize = None

    def attach(self, user, module, name, path, open_ui):
        self.u, self.module, self.name, self.path = user, module, name, path
        self.open_ui = open_ui
        popups.setup(user)

    def _work(self, inbox):
        # Never block Windows input on the engine lock, disk or Codex.
        while (job := inbox.get()) is not None:
            owner, action, data = job
            try:
                if action == "switch":
                    self.engine.switch_thread(owner, data["tid"], floating=True)
                elif action == "original":
                    self.engine.open_request(owner, data["key"])
                elif action == "clearCount":
                    self.engine.clear_completed(owner)
                elif action == "seen":
                    self.engine.viewed_result(owner, **data)
                elif action == "language":
                    self.engine.set_language(data["mode"])
                elif action == "option":
                    self.engine.orb_option(owner, **data)
                else:
                    self.engine.set_floating(owner, **data)
                ok = True
            except Exception:
                ok = False
            if action != "seen":
                tray.post_notice("applied", (owner, action, data, ok))

    def _submit(self, action="window", **data):
        if not self.view.owner and action != "language":
            return
        if self.jobs is None:
            self.jobs = queue.SimpleQueue()
            threading.Thread(target=self._work, args=(self.jobs,), daemon=True).start()
        self.jobs.put((self.view.owner, action, data))

    def reveal(self):
        # A second launch should never discard or replace a reply being written.
        self.refresh()
        if self.mode != "chat":
            self.enter("orb")
        self.u.ShowWindow(self.hwnd, 4)
        self.u.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x213)
        self.flash()

    def warn(self, text):
        self.notice = text
        self.u.SetTimer(self.hwnd, _WARNING_TIMER, 3400, None)
        self._outline()
        self.redraw()

    def enter(self, mode, note=None):
        """Swap surfaces on the same HWND, using the same anchored screen corner."""
        old = self.mode
        if mode == "chat" and (not note or note.owner != self.view.owner):
            return
        if mode == "settings" and old not in ("settings", "exit"):
            self.return_to = "list" if old == "list" else "orb"
        if old == "list":
            self.page = self.layout.page
            if self.hwnd and self.quota_reader:
                self.u.KillTimer(self.hwnd, _QUOTA_TIMER)
        if old == "chat":
            self.chat.detach()
        self.clear_glow()
        if old == "alert":
            self.pause_alert()
            if mode != "alert":
                self.alert = None
                self.alerts.clear()
        if mode in ("list", "chat"):
            # A deliberate visit consumes the pending overview, never the actual signals.
            self.deferred.clear()
        if mode != "list":
            self.recap_targets = frozenset()
        self.stop_flash()
        self.hover = self.pressed = self.notice = ""
        self.resize, self.chat_xy = None, ()
        self.enlarged = False
        self.dragged = False
        self.mode = mode
        self.frame_key = None
        if self.hwnd:
            self.u.KillTimer(self.hwnd, _WARNING_TIMER)
        if (old in ("list", "chat")) != (mode in ("list", "chat")):
            self._submit(compact=mode not in ("list", "chat"))
        self._bounds(self.pin, self.page)
        if mode == "list":
            self.refresh_quota()
        if mode == "chat":
            try:
                self.chat.start(note)
            except (OSError, AttributeError):
                self.enter("list")
                self.warn("无法打开回复框")
        elif mode == "alert":
            # A question has a real end event. Keep it available without
            # polling, blinking, or making the user race a countdown.
            kind = self.alert[0].kind
            if self.alert[0].pinned:
                self.remaining = 0
            elif kind in activity.UPDATES:
                self.remaining = 3
            else:
                self.remaining = self.alert[1]["seconds"]
            self.resume_alert()
        self.watch_display()

    def refresh_quota(self):
        """Only the open list polls. Never block the tray or the reply queue."""
        if not self.hwnd or not self.layout.quota_height or self.quota_job is not None:
            return
        now = time.time()
        if self.quota_due > now:
            self.u.SetTimer(self.hwnd, _QUOTA_TIMER, max(100, round((self.quota_due - now) * 1000)), None)
            return
        if self.quota is not None:
            self.quota = self.quota if self.quota and now - self.quota_due < 60 and all(
                not item.reset or item.reset > now for item in self.quota) else None
            self.redraw()
        owner, job = self.view.owner, object()
        self.quota_job = job

        def read():
            try:
                windows = self.quota_reader(owner)
            except Exception:
                # An unsupported RPC or timeout must not disconnect an active chat.
                windows = ()
            tray.post_notice("quota", (owner, job, windows))

        threading.Thread(target=read, daemon=True).start()

    def watch_display(self):
        """Arm a transition only while an automatic card or an unseen recap exists."""
        target = None
        if self.mode == "orb" and self.deferred:
            target = (self.owner, False)
        elif (self.mode == "alert" and not self.alert[0].demo
              and self.alert[1]["quiet"] == "auto"
              and (self.alert[0].kind not in notices.FULLSCREEN_ALERTS or
                   any(n.kind not in notices.FULLSCREEN_ALERTS for n, _ in self.alerts))):
            target = (self.owner, True)
        if target != self._watch:
            self._watch = target
        if not self.deferred:
            self.recap_prefs = None

    def check_display(self):
        """Engine thread, after reconciling reads. No extra timer or UI work."""
        layout = self.layout
        if layout.next_tick and time.time() >= layout.next_tick:
            tray.post_notice("elapsed", layout)
        watch = self._watch
        if not watch:
            return
        probe = self.engine.inbox.fullscreen
        if not probe or bool(probe()) != watch[1]:
            self._desktop_sample = None
            return
        # A fleeting Alt+Tab or game overlay should not cause a pop-up.
        if watch[1] or self._desktop_sample is watch:
            tray.post_notice("screen", watch)
        self._desktop_sample = watch

    def defer(self, note, prefs):
        if (not note.demo and prefs["quiet"] == "auto"
                and note.kind in (*notices.COMPLETIONS, *activity.REQUESTS) and note.turn_id):
            self.deferred.add(notices.Signal(note.tid, note.turn_id, note.kind))
            self.recap_prefs = prefs

    def hide_alerts(self):
        if self.alert and not self.pressed:
            # A pending question can predate the game. Do not lose it when
            # later progress or a completion puts the orb in light-only mode.
            allowed = deque(maxlen=notices.LIMIT)
            for item in (self.alert, *self.alerts):
                if item[0].kind in notices.FULLSCREEN_ALERTS:
                    allowed.append(item)
                else:
                    self.defer(*item)
            self.alerts = allowed
            if not allowed:
                self.enter("orb")
            elif self.alert is allowed[0]:
                allowed.popleft()
                self.queue_changed()
            else:
                self.advance_alert()

    def screen_changed(self, watch):
        if not watch or watch is not self._watch or self.dragged or self.pressed:
            return
        # The foreground may have changed while the window was processing input.
        if bool(self.engine.inbox.fullscreen()) != watch[1]:
            self._watch = None
            self.watch_display()
            return
        if watch[1]:
            self.hide_alerts()
        elif self.deferred and self.mode == "orb":
            recap = notices.Recap(frozenset(self.deferred))
            self.deferred.clear()
            self.show_alert(recap, self.recap_prefs)

    def light(self, note):
        """A single, self-clearing edge. Never resize, cover text or take focus."""
        if self.mode != "orb" or self.dragged or note.kind == notices.PROGRESS:
            return
        if self.hwnd and self.u.SetTimer(self.hwnd, _GLOW_TIMER, 4000, None):
            self.glow, self.glow_until = note, time.monotonic() + 4
            self.redraw()
            self.flash()

    def clear_glow(self):
        if self.glow:
            self.glow, self.glow_until = None, 0.
            if self.hwnd:
                self.u.KillTimer(self.hwnd, _GLOW_TIMER)
                self.redraw()

    def pause_alert(self):
        if self.expires:
            self.u.KillTimer(self.hwnd, _ALERT_TIMER)
            self.remaining = max(.05, self.expires - time.monotonic())
            self.expires = 0.

    def resume_alert(self):
        if self.remaining and not self.expires:
            self.expires = time.monotonic() + self.remaining
            self.u.SetTimer(self.hwnd, _ALERT_TIMER, max(1, round(1000 * self.remaining)), None)

    def leave_alert(self):
        if self.mode != "alert" or self.pressed or self.hover:
            return
        if self.alerts and self.alert[0].kind == notices.PROGRESS:
            self.advance_alert()
        elif self.alerts and self.alerts[0][0].pinned and not self.alert[0].pinned:
            # Do not strand a question behind a manual-dismissal card.
            next_alert = self.alerts.popleft()
            self.alerts.appendleft(self.alert)
            self.show_alert(*next_alert)
        else:
            self.resume_alert()

    def show_alert(self, note, prefs):
        self.alert = note, prefs
        self.enter("alert")

    def advance_alert(self):
        if self.alerts:
            self.show_alert(*self.alerts.popleft())
        else:
            self.enter("orb")

    def upcoming(self):
        # A pinned question must not hide the next completion indefinitely.
        if (self.mode == "alert" and self.alerts
                and (self.alert[0].pinned or self.alerts[0][0].pinned)):
            note = self.alerts[0][0]
            return note.title, note.kind

    def queue_changed(self):
        self.watch_display()
        if self.layout.upcoming != self.upcoming() and not self.dragged:
            self._bounds(self.pin, self.page)
        else:
            self.redraw()

    def queue_alert(self, note, prefs):
        # Give each finished task its own time on screen. A burst of commentary
        # must neither replace a completion nor create a long queue while gaming.
        if note.kind == notices.PROGRESS:
            if self.alert[0].kind != notices.PROGRESS or self.alerts:
                return
            if self.hover or self.pressed:
                self.alerts.append((note, prefs))
            else:
                self.show_alert(note, prefs)
            return
        if self.alerts and self.alerts[-1][0].kind == notices.PROGRESS:
            self.alerts.pop()
        if note.pinned and not self.alert[0].pinned:
            if self.hover or self.pressed:
                # A click already underway must keep its destination.
                self.alerts.appendleft((note, prefs))
                self.queue_changed()
                return
            if self.alert[0].kind != notices.PROGRESS:
                self.alerts.appendleft(self.alert)
            self.show_alert(note, prefs)
            return
        if self.alert[0].kind != notices.PROGRESS or self.hover or self.pressed or self.alerts:
            self.alerts.append((note, prefs))
            self.queue_changed()
        else:
            self.show_alert(note, prefs)

    def receive(self, kind, data):
        """All message, settings and worker events are delivered on the HWND thread."""
        if kind == "screen":
            self.screen_changed(data)
        elif kind == "quota":
            owner, job, windows = data
            if self.quota_job is not job or self.view.owner != owner:
                return
            self.quota_job = None
            now = time.time()
            self.quota = tuple(item for item in windows if not item.reset or item.reset > now)
            self.quota_due = min([now + (120 if self.quota else 60)] +
                                 [item.reset for item in self.quota if item.reset])
            if self.mode == "list":
                self.redraw()
                self.refresh_quota()
        elif kind == "elapsed":
            if self.mode == "list" and self.layout is data and not self.dragged:
                self.layout = Layout(self.view, data.page, self.available, "list",
                                     show_quota=bool(self.quota_reader))
                self.redraw()
        elif kind == "reveal":
            self.reveal()
        elif kind == "settings_page":
            self.enter("settings")
        elif kind == "reset":
            self.owner = data
            self.deferred.clear()
            self.watch_display()
            self.clear_glow()
            self.chat.clear()
            if self.mode == "alert":
                self.enter("orb")
            self.alerts.clear()
        elif kind == "result":
            self.chat.finish(*data)
        elif kind in ("questionPreview", "promote") and data.owner == self.owner:
            def updated(entry):
                note, prefs = entry
                if kind == "promote" and note.kind in (notices.LINK, notices.STAGE) and note.key == data.key:
                    return data, prefs
                if (kind == "questionPreview" and note.kind == activity.QUESTION
                        and note.key == data.key and prefs["preview"]):
                    return data, prefs
                return entry
            before = self.upcoming()
            self.alerts = deque(map(updated, self.alerts), maxlen=notices.LIMIT)
            if self.alert and (entry := updated(self.alert)) != self.alert:
                self.alert = entry
                self._bounds(self.pin, self.page)
            elif before != self.upcoming():
                self.queue_changed()
        elif kind == "applied":
            owner, action, values, ok = data
            if action == "language":
                self.saving.discard("language")
                if not ok:
                    self.warn("未能保存设置")
                self.redraw()
                return
            if owner != self.view.owner:
                return
            if action == "option":
                self.saving.discard(values["key"])
                self.redraw()
            if not ok and "chatSize" in values and self.mode == "chat":
                self.chat.hint = "本次大小未能保存。"
                self.chat.redraw()
                return
            if not ok:
                self.warn("对话暂不可用" if action in ("switch", "original") else "未能保存设置")
            elif action == "switch" and self.mode == "list":
                self.enter("orb")
        elif kind in ("restrict", "forget", "settings", "dismiss", "read", "settled", "countsCleared"):
            owner, value = data if kind != "dismiss" else (data, None)
            if owner != self.owner:
                return
            if kind == "restrict":
                keep = lambda tid: not tid or tid in value
            elif kind == "forget":
                keep = lambda tid: tid != value
            elif kind == "settings":
                keep = lambda tid: tid and notices.mode_for(value, tid) != "off"
            else:
                keep = lambda tid: False
            if kind in ("restrict", "forget"):
                self.chat.clear(keep)
            def retained(note):
                if kind == "countsCleared":
                    return not isinstance(note, notices.Signal) or note.kind not in notices.COMPLETIONS
                if kind == "settled":
                    return note.kind not in activity.REQUESTS or (note.tid, note.turn_id) != value
                if kind == "read":
                    read_tid, read_turns = value
                    return note.kind in activity.REQUESTS or note.tid != read_tid or note.turn_id not in read_turns
                if kind == "settings" and note.kind in activity.UPDATES:
                    return notices.updates_for(value, note.tid)
                if kind == "settings" and note.kind in (notices.LINK, notices.STAGE):
                    return notices.extra_enabled(value, note.tid, note.kind)
                return keep(note.tid) and not (
                    kind == "settings" and note.kind == notices.PROGRESS
                    and notices.mode_for(value, note.tid) != "A")

            def filtered(note):
                if isinstance(note, notices.Recap):
                    if kind == "settings" and value["quiet"] != "auto":
                        return None
                    remaining = frozenset(filter(retained, note.signals))
                    return notices.Recap(remaining) if remaining else None
                if kind == "settings" and not value["preview"] and note.kind == activity.QUESTION:
                    note = replace(note, text="")
                if (kind == "settings" and note.kind == notices.LINK_DONE
                        and not notices.follows(value, note.tid, "links")):
                    note = replace(note, kind=notices.COMPLETE)
                return note if retained(note) else None

            if self.deferred:
                self.deferred = set(filter(retained, self.deferred))
                if kind == "settings":
                    self.recap_prefs = value
                    if value["quiet"] != "auto":
                        self.deferred.clear()
                self.watch_display()
            if self.glow and not retained(self.glow):
                self.clear_glow()
            if kind == "settings" and value["quiet"] == "always" and self.alert:
                self.enter("orb")
                return
            self.alerts = deque(((kept, value if kind == "settings" else cfg)
                                 for n, cfg in self.alerts if (kept := filtered(n))), maxlen=notices.LIMIT)
            if self.alert:
                current, prefs = self.alert
                kept = filtered(current)
                if not kept:
                    self.advance_alert()
                elif kind == "settings" or kept != current:
                    self.show_alert(kept, value if kind == "settings" else prefs)
                else:
                    self.queue_changed()
        elif kind == "show":
            note, prefs, expand = data
            if note.owner != self.owner:
                return
            if note.owner != self.view.owner:
                self.refresh()
            if note.owner != self.view.owner:
                return
            if expand:
                self.open_notice(note)
            elif self.mode == "chat":
                if note.kind not in activity.UPDATES:
                    self.chat.incoming(note)
            elif prefs.get("lightOnly"):
                if not note.demo and prefs["quiet"] == "auto":
                    self.hide_alerts()
                    if self.mode in ("orb", "alert"):
                        self.defer(note, prefs)
                        self.watch_display()
                self.light(note)
            elif (note.kind in notices.FULLSCREEN_ALERTS and self.mode == "alert" and not note.demo
                  and prefs["quiet"] == "auto" and self._watch and self.engine.inbox.fullscreen
                  and self.engine.inbox.fullscreen()):
                # A pinned question may have been visible before entering a game.
                # Defer it before displaying the selected full-screen exception.
                self.hide_alerts()
                if self.mode == "alert":
                    self.queue_alert(note, prefs)
                else:
                    self.show_alert(note, prefs)
            elif (self.deferred and self.mode == "orb" and not note.demo
                  and note.kind in (notices.PROGRESS, notices.COMPLETE, *activity.REQUESTS)):
                # New events during the return debounce belong to the same card.
                self.defer(note, prefs)
            elif self.mode == "alert" and not note.demo:
                self.queue_alert(note, prefs)
            elif (self.mode in ("orb", "alert") or note.demo) and not self.dragged:
                self.show_alert(note, prefs)

    def open_notice(self, note):
        if isinstance(note, notices.Recap):
            self.recap_targets = frozenset(s.tid for s in note.signals)
            self.enter("list")
        elif note.kind in activity.REQUESTS:
            # Structured choices belong to Codex. Navigation is click-only.
            if self.mode == "alert":
                self.enter("orb")
            self._submit("original", key=note.key)
        else:
            self.enter("chat", note)

    def monitor(self, position):
        point = W.POINT()
        if position:
            point.x, point.y = position
        else:
            self.u.GetCursorPos(C.byref(point))
        mon = self.u.MonitorFromPoint(point, 2)
        info = _Monitor(size=C.sizeof(_Monitor))
        if not self.u.GetMonitorInfoW(mon, C.byref(info)):
            raise OSError("无法取得显示器工作区")
        x, y = W.UINT(), W.UINT()
        scale = x.value / 96 if self.dpi(mon, 0, C.byref(x), C.byref(y)) == 0 and x.value else 1
        r = info.work
        w, h = PAGES.get(self.mode, (WIDTH, HEADER + ROW + FOOTER))
        if self.mode == "chat":
            w, h = CHAT_MIN
        scale = min(scale, (r.right - r.left) / w, (r.bottom - r.top) / h)
        return (r.left, r.top, r.right, r.bottom), scale

    def _outline(self):
        """Match the actual window and pointer area to the orb and its badge."""
        tiny = self.mode == "orb"
        badge_size = badge_width(badge(self.view, self.notice)) if tiny else 0
        shape = self.size, tiny, badge_size
        if self.shape == shape:
            return
        region = outline_region(self.g, self.size, self.scale, tiny, badge_size)
        if region:
            if self.u.SetWindowRgn(self.hwnd, region, True):
                self.shape = shape  # Windows now owns the region.
            else:
                self.g.DeleteObject(region)

    def toggle_reading(self):
        """Enlarge this visit only. Dragging a border still sets a remembered size."""
        if self.mode == "chat" and not self.resize:
            self.enlarged = not self.enlarged
            self.chat_xy = ()
            self._bounds(self.pin, self.page)

    def _bounds(self, position, page, snap=0, moving=False, stretching=False):
        if self.sizing or not self.hwnd:
            return
        self.sizing = True
        try:
            previous_scale = self.scale
            if stretching:
                work, scale = self.resize.work, self.resize.scale
            else:
                work, scale = self.monitor(position)
            if self.mode == "settings":
                # Keep language and quit controls reachable on short, high-DPI displays.
                scale = min(scale, (work[3] - work[1]) / PAGES["settings"][1])
            self.work, self.scale = work, scale
            self.available = int((work[3] - work[1]) / scale)
            chat = self.mode == "chat"
            requested = self.chat_size
            if chat and self.enlarged:
                requested = tuple(max(x, y) for x, y in zip(requested or PAGES["chat"], (768, 860)))
            desired = fit_chat(requested, work, scale) if chat else ()
            question = bool(self.alert and self.alert[0].kind == activity.QUESTION
                            and self.alert[1]["preview"] and self.alert[0].text)
            self.layout = Layout(self.view, page, self.available, self.mode, desired, self.upcoming(),
                                 question=question, show_quota=bool(self.quota_reader))
            size = (round(self.layout.width * scale), round(self.layout.height * scale))
            if moving or stretching:
                origin = position
            else:
                origin = (self.chat_xy if chat and self.chat_xy else anchored(work, size, position))
            xy = place(work, size, origin, round(snap * scale))
            resized = size != self.size or previous_scale != scale
            moved = resized or xy != self.xy
            self.xy, self.size = xy, size
            if stretching:
                self.chat_xy = xy
            elif moving:
                self.chat_xy = ()
            if moving or not self.pin:
                self.pin = tuple(anchor(work, xy, size))
            # A drag changes only window coordinates. Keep the cached pixels.
            if moved and not self.u.SetWindowPos(self.hwnd, -1, *xy, *size, 0x210):
                raise OSError("无法定位悬浮窗")
            self._outline()
            if resized and chat and self.chat.editor:
                self.chat.controls()
        finally:
            self.sizing = False
        if resized or not moving:
            self.redraw()

    def refresh(self):
        value = self.engine.floating_view
        old = self.view
        if self.hwnd and value == old:
            return
        changed = value.owner != old.owner
        if changed and old.owner:
            self.deferred.clear()
            self.chat.clear()
            self.enter("orb")
            self.page, self.pin = 0, ()
            self.saving.clear()
        self.view = value
        if changed:
            self.quota = self.quota_job = None
            self.quota_due = 0.
        if changed or (value.chat_size != old.chat_size and not self.resize):
            self.chat_size = value.chat_size
        if changed:
            self.owner = value.owner
            self.pin = self.pending_pin or value.position
            if value.owner:
                if self.pending_pin:
                    self._submit(position=list(self.pending_pin))
                    self.pending_pin = ()
                if self.mode in ("list", "chat") and value.compact:
                    self._submit(compact=False)
        if not self.hwnd:
            self.g, self.dpi = native(self.u)
            # WS_EX_TOPMOST | TOOLWINDOW | NOACTIVATE. Child EDITs are clipped.
            self.hwnd = self.u.CreateWindowExW(0x08000088, self.name, value.language("Codex SessionHub · 悬浮球"),
                0x82000000, 0, 0, 1, 1, None, None, self.module, None)
            if not self.hwnd:
                raise OSError("无法创建悬浮球")
            self.icon = (self.u.LoadImageW(None, self.path, 1, 64, 64, 0x10)
                         or self.u.LoadImageW(None, self.path, 1, 32, 32, 0x10))
            self.size, self.pin = (), value.position
            self._bounds(value.position, 0)
            self.u.ShowWindow(self.hwnd, 4)
            return
        if value.language != old.language:
            self.u.SetWindowTextW(self.hwnd, value.language("Codex SessionHub · 悬浮球"))
            if self.mode == "chat":
                self.chat.relabel()
        if self.mode == "chat" and (value.font, value.font_size) != (old.font, old.font_size):
            self.chat.controls()
        if self.dragged:
            return
        if not changed and value.position != old.position:
            self.pin = value.position
        if self.mode == "orb" and old.position == value.position and not changed:
            self.layout = Layout(value, mode="orb")
            self._outline()
            if self._key() != self.frame_key:
                self.redraw()
            if value.completed > old.completed:
                self.flash()
        else:
            page = self.layout.page if self.mode == "list" and not old.compact else self.page
            if (self.mode == "list" and old.compact and not value.compact
                    and (value.waiting or self.recap_targets)):
                # Reveal the first request when the user expands the orb. Do
                # not reorder or change pages under a pointer in an open list.
                index = next((i for i, item in enumerate(value.items)
                              if item.activity in activity.REQUESTS), None)
                if index is None:
                    index = next((i for i, item in enumerate(value.items)
                                  if item.tid in self.recap_targets and item.completed), None)
                self.recap_targets = frozenset()
                if index is not None:
                    page = index // self.layout.limit
            self._bounds(self.pin, page)
            if changed and self.mode == "list":
                self.refresh_quota()
            if self.mode == "chat" and self.chat.note and not self.chat.note.demo:
                previous = next((i for i in old.items if i.tid == self.chat.note.tid), None)
                current = next((i for i in value.items if i.tid == self.chat.note.tid), None)
                if (current and previous and current.context != previous.context
                        and self.chat.view and self.chat.view["expected"] != current.context
                        and not self.chat.busy and not self.chat.pending):
                    self.chat.incoming(notices.make(value.owner, dict(id=current.tid,
                        title=current.title, model=current.model), "最近一轮", ""))

    def destroy(self):
        if self.hwnd:
            self.clear_glow()
            self.pause_alert()
            self.chat.detach(save=False)
            self.chat.clear()
            self.stop_flash()
            self.u.KillTimer(self.hwnd, _WARNING_TIMER)
            self.u.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self.frame:
            self.frame.close()
            self.frame = self.frame_key = None
        self.art.close()
        self.pin = ()
        self.shape = None
        self.last_spark = 0.
        if self.icon:
            self.u.DestroyIcon(self.icon)
            self.icon = None
        self.hover = self.pressed = self.notice = ""
        self.dragged = False

    def shutdown(self):
        self._watch = None
        if self.jobs:
            self.jobs.put(None)
        self.destroy()

    def redraw(self):
        if self.hwnd:
            self.u.InvalidateRect(self.hwnd, None, False)

    def _key(self):
        if self.mode == "orb":
            return (self.size, badge(self.view, self.notice), bool(self.view.running), self.view.waiting,
                    self.glow.kind if self.glow else "")
        return (self.size, self.layout, self.hover, self.notice, self.alert, len(self.alerts),
                tuple(self.chat.drafts), tuple(self.saving), self.quota if self.mode == "list" else None)

    def paint(self, target):
        key = self._key()
        if not self.frame or self.frame_key != key:
            if self.frame and self.size != (self.frame.width, self.frame.height):
                self.frame.close()
                self.frame = None
            if not self.frame:
                self.frame = Canvas(target, *self.size, self.scale, self.icon)
            draw(self.frame, self.art, self.layout, self.hover, self.notice,
                 self.alert, self.chat, self.saving, len(self.alerts),
                 self.glow.kind if self.glow else "", self.quota)
            self.frame_key = key
        self.frame.blit(target)
        if self.spark and self.mode == "orb":
            t = (time.monotonic() - self.spark) / SPARK_SECONDS
            if 0 <= t < 1:
                angle = 2.45 + t * 2.58
                size = 4 + 13 * math.sin(t * math.pi)
                x = 22 + 17.75 * math.cos(angle) - size / 2
                y = 22 + 17.75 * math.sin(angle) - size / 2
                px = self.frame.px
                self.art.paint(target, "spark", px(x), px(y), px(size), px(size))

    def motion_allowed(self):
        flag = W.BOOL()
        if (self.u.SystemParametersInfoW(0x1042, 0, C.byref(flag), 0)
                and not flag.value):  # SPI_GETCLIENTAREAANIMATION
            return False
        power = (W.BYTE * 12)()
        # SYSTEM_POWER_STATUS.SystemStatusFlag bit zero is battery saver.
        return not (C.windll.kernel32.GetSystemPowerStatus(power) and power[3] & 1)

    def flash(self):
        now = time.monotonic()
        if (not self.hwnd or self.mode != "orb" or self.dragged or self.spark
                or now - self.last_spark < 1.25 or not self.motion_allowed()):
            return
        if self.u.SetTimer(self.hwnd, _SPARK_TIMER, 45, None):
            self.spark = self.last_spark = now
            self.redraw()

    def stop_flash(self):
        if self.spark:
            self.u.KillTimer(self.hwnd, _SPARK_TIMER)
            self.spark = 0.
            self.redraw()

    def flip(self, steps):
        new = Layout(self.view, self.layout.page + steps, self.available, self.mode,
                     show_quota=bool(self.quota_reader))
        if new.page != self.layout.page:
            self.layout, self.hover = new, ""
            self.redraw()

    def click(self, target):
        if target == "collapse":
            self.enter("orb")
        elif target == "expand":
            self.enter("list")
        elif target == "settings":
            self.enter("settings")
        elif target == "back":
            self.enter({"chat": "list", "exit": "settings"}.get(self.mode, self.return_to))
        elif target == "exit" and self.mode == "settings":
            self.enter("exit")
        elif target == "quit" and self.mode == "exit":
            if self.chat.sending:
                self.warn("正在发送，请稍候")
            else:
                self.engine.stop.set()
                tray.close()
        elif target == "nextAlert" and self.mode == "alert" and self.alerts:
            self.advance_alert()
        elif target == "read" and self.alert:
            self.open_notice(self.alert[0])
        elif self.mode == "chat":
            self.chat.click(target)
        elif self.mode == "settings" and target.startswith("language:"):
            mode = target.partition(":")[2]
            if "language" not in self.saving and mode != self.view.language.mode:
                self.saving.add("language")
                self._submit("language", mode=mode)
                self.redraw()
        elif self.mode == "settings" and target == "font":
            faces = installed_faces()
            if self.view.owner and len(faces) > 1:
                current = faces.index(reading_face(self.view.font))
                self._submit(font=faces[(current + 1) % len(faces)])
        elif self.mode == "settings" and target in ("smaller", "bigger"):
            size = self.view.font_size + (1 if target == "bigger" else -1)
            if self.view.owner and MIN_FONT <= size <= MAX_FONT:
                self._submit(fontSize=size)
        elif self.mode == "settings" and target == "clearCount":
            if self.view.owner and (self.view.total or self.view.completed):
                self._submit("clearCount")
        elif self.mode == "settings" and target in dict(OPTIONS):
            if self.view.owner and target not in self.saving:
                idx = next(i for i, (key, _) in enumerate(OPTIONS) if key == target)
                if idx and not self.view.options[0]:
                    return
                self.saving.add(target)
                if target == "quiet":
                    modes = notices.QUIET_MODES
                    new = modes[(modes.index(self.view.options[idx]) + 1) % len(modes)]
                else:
                    new = not self.view.options[idx]
                self._submit("option", key=target, value=new)
                self.redraw()
        elif target == "board":
            self.enter("orb")
            self.open_ui()
        elif target in ("prev", "next"):
            self.flip(1 if target == "next" else -1)
        elif self.mode == "list":
            if target.startswith("request:"):
                tid = target.partition(":")[2]
                if any(i.tid == tid and i.activity in activity.REQUESTS for i in self.layout.items):
                    self._submit("switch", tid=tid)
                return
            item = next((i for i in self.layout.items if i.tid == target), None)
            if item and item.status == "untracked":
                self._submit("switch", tid=item.tid)
            elif item:
                note = notices.make(self.view.owner, dict(id=item.tid, title=item.title,
                                    model=item.model), "最近一轮", "")
                self.enter("chat", note)

    def track_leave(self, hwnd):
        track = _Track(C.sizeof(_Track), 2, hwnd, 0)
        self.u.TrackMouseEvent(C.byref(track))

    def _stretch(self, point):
        start = self.resize.start
        if not self.dragged and max(abs(a - b) for a, b in zip(point, start)) < 2 * self.scale:
            return
        origin, logical = self.resize.at(point)
        if logical == (self.layout.width, self.layout.height):
            return
        self.dragged = True
        self.enlarged = False
        self.chat_size = logical
        self._bounds(origin, self.layout.page, stretching=True)

    def _finish_stretch(self):
        if self.resize and self.dragged:
            self._submit(chatSize=list(self.chat_size))
        self.resize = None

    def mouse(self, msg, l):
        x, y = C.c_short(l).value, C.c_short(l >> 16).value
        screen = self.xy[0] + x, self.xy[1] + y
        hit = self.chat.hit if self.mode == "chat" else self.layout.hit
        target = hit(x / self.scale, y / self.scale)
        if (self.mode == "alert" and self.alerts and not self.layout.upcoming and target == "read"
                and x / self.scale >= self.layout.width - 93 and y / self.scale >= 43):
            target = "nextAlert"
        if msg == _DOWN:
            if self.mode == "alert":
                self.pause_alert()
            self.pressed, self.dragged, self.start = target, False, (x, y)
            if target.startswith("size:"):
                self.resize = ChatResize(target[5:], screen, self.xy, self.size, self.scale, self.work)
            self.u.SetCapture(self.hwnd)
        elif msg == _MOVE:
            if self.resize:
                self._stretch(screen)
                self.cursor()
                return
            if self.pressed in ("drag", "expand") or (self.mode == "alert" and self.pressed == "read"):
                dx, dy = x - self.start[0], y - self.start[1]
                if self.dragged or max(abs(dx), abs(dy)) > 4 * self.scale:
                    self.stop_flash()
                    self.dragged = True
                    self._bounds((self.xy[0] + dx, self.xy[1] + dy), self.layout.page, moving=True)
                return
            if target != self.hover:
                self.hover = target
                self.track_leave(self.hwnd)
                if target == "expand":
                    self.flash()
                elif self.mode != "orb":
                    if self.mode == "alert" and self.alert[0].kind not in activity.UPDATES:
                        self.pause_alert()
                    self.redraw()
            self.cursor()
        elif msg == _UP:
            if self.resize:
                self._stretch(screen)
                self._finish_stretch()
                self.pressed, self.dragged = "", False
                self.u.ReleaseCapture()
                return
            pressed, dragged = self.pressed, self.dragged
            self.pressed, self.dragged = "", False
            self.u.ReleaseCapture()
            if dragged:
                self._bounds(self.xy, self.layout.page, snap=14, moving=True)
                point = anchor(self.work, self.xy, self.size)
                if self.view.owner:
                    self._submit(position=point)
                else:
                    self.pending_pin = tuple(point)
            elif pressed == target:
                self.click(target)
            if pressed and (dragged or pressed != target):
                self.leave_alert()

    def cursor(self):
        kind = 32646 if self.hover == "drag" else 32649 if self.hover else 32512
        if self.resize or self.hover.startswith("size:"):
            kind = _RESIZE_CURSORS[self.resize.edge if self.resize else self.hover[5:]]
        self.u.SetCursor(self.u.LoadCursorW(None, kind))

    def handle(self, msg, w, l):
        if msg == _WM_PAINT:
            paint = _Paint()
            dc = self.u.BeginPaint(self.hwnd, C.byref(paint))
            try:
                if dc and self.size:
                    self.paint(dc)
                    if self.mode == "chat":
                        self.chat.acknowledge()
            finally:
                self.u.EndPaint(self.hwnd, C.byref(paint))
        elif msg == _WM_ACTIVATE and (w & 0xffff) and self.mode == "chat":
            # A background refresh becomes readable when the user returns.
            self.redraw()
            return self.u.DefWindowProcW(self.hwnd, msg, w, l)
        elif msg in (0x133, 0x138) and self.mode == "chat":
            return self.chat.field_color(w, l)
        elif (msg == 0x111 and w >> 16 == 0x300 and self.mode == "chat"
              and l and l == self.chat.editor):  # WM_COMMAND / EN_CHANGE
            self.chat.defer_editor()
        elif (msg == 0x4E and w == nativereader.CONTROL_ID and l
              and self.mode == "chat" and self.chat.document):
            return self.chat.document.notify(l)
        elif msg == _WM_ERASEBKGND:
            return 1
        elif msg == _WM_MOUSEACTIVATE:
            return 1 if self.mode == "chat" else 3
        elif msg == 0x205:  # WM_RBUTTONUP
            if self.mode in ("orb", "list", "alert"):
                self.enter("settings")
        elif msg == _WM_SETCURSOR:
            if w != self.hwnd and self.mode == "chat":
                return 0
            self.cursor()
            return 1
        elif msg in (_DOWN, _MOVE, _UP):
            if msg == _MOVE and self.pressed and not (w & 1):
                # A non-activating window may lose mouse-up outside its bounds.
                self._finish_stretch()
                self.pressed, self.dragged = "", False
                self.u.ReleaseCapture()
            self.mouse(msg, l)
        elif msg in (_CANCEL, _CAPTURECHANGED):
            interrupted = bool(self.pressed)
            self._finish_stretch()
            self.pressed, self.dragged = "", False
            # ReleaseCapture during mouse-up also sends this message synchronously.
            if interrupted:
                self.leave_alert()
        elif msg == _LEAVE:
            self.hover = ""
            self.leave_alert()
            if self.mode != "orb":
                self.redraw()
        elif msg == _WHEEL and self.mode == "list":
            self.flip(-1 if C.c_short(w >> 16).value > 0 else 1)
        elif msg == _WHEEL and self.mode == "chat" and self.chat.document:
            self.chat.document.send(msg, w, l)
        elif msg == nativeinput.ESCAPE and self.mode == "chat":
            if self.enlarged:
                self.toggle_reading()
            else:
                self.enter("orb")
        elif msg == _WM_CLOSE:
            self.enter("orb")
        elif msg == _TIMER and w == _QUOTA_TIMER:
            self.u.KillTimer(self.hwnd, _QUOTA_TIMER)
            if self.mode == "list":
                self.refresh_quota()
        elif msg == _TIMER and w == _ALERT_TIMER:
            if self.mode == "alert" and self.expires:
                left = self.expires - time.monotonic()
                if left <= .02:
                    self.advance_alert()
                else:
                    self.u.SetTimer(self.hwnd, _ALERT_TIMER, round(1000 * left), None)
        elif msg in (_DISPLAYCHANGE, _SETTINGCHANGE, _DPI) and not self.sizing and self.size:
            self._bounds(self.pin, self.layout.page)
        elif msg == _TIMER and w == _WARNING_TIMER:
            self.u.KillTimer(self.hwnd, _WARNING_TIMER)
            self.notice = ""
            self._outline()
            self.redraw()
        elif msg == _TIMER and w == _GLOW_TIMER:
            left = self.glow_until - time.monotonic()
            if left <= .02:
                self.clear_glow()
            else:
                self.u.SetTimer(self.hwnd, _GLOW_TIMER, round(1000 * left), None)
        elif msg == _TIMER and w == _SPARK_TIMER:
            if self.spark and time.monotonic() - self.spark < SPARK_SECONDS:
                self.redraw()
            else:
                self.stop_flash()
        else:
            return self.u.DefWindowProcW(self.hwnd, msg, w, l)
        return 0
