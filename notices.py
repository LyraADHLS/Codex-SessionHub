"""Per-account, memory-only notifications for human-visible Codex messages."""
from collections import deque
from dataclasses import dataclass, replace
from functools import cached_property
from copy import copy
import sqlite3
import time
import uuid

import activity
import history
import typography
from messages import STARTS, ENDS, STOPPED, child_event, event_time, identifier, terminal_status, visible

QUIET_MODES = ("auto", "always", "never")
DEFAULTS = dict(enabled=True, mode="B", seconds=6, corner="br", preview=False,
                updates=True, quiet="auto")
# Keep the on-disk A/B values compatible. Both wait for the root completion.
PROGRESS, COMPLETE = "实时进度", "任务完成"
LIMIT = 60


def settings(value=None, *, strict=False):
    if value is None and not strict:
        value = {}
    if isinstance(value, dict):
        config = {**DEFAULTS, "overrides": {}, **value}
        overrides = config["overrides"]
        if (len(config) == len(DEFAULTS) + 1
                and type(config["enabled"]) is bool and type(config["preview"]) is bool
                and type(config["updates"]) is bool and config["quiet"] in QUIET_MODES
                and config["mode"] in ("A", "B")
                and type(config["seconds"]) is int and config["seconds"] in (0, 3, 6, 10)
                and config["corner"] in ("br", "bl", "tr", "tl")
                and isinstance(overrides, dict) and len(overrides) <= 30
                and all(isinstance(i, str) and mode in ("A", "B", "off")
                        for i, mode in overrides.items())):
            config["overrides"] = dict(overrides)
            return config
    if strict:
        raise ValueError("提醒选项无效，请重新设置。")
    return dict(DEFAULTS, overrides={})


def mode_for(config, tid):
    return (config["overrides"].get(tid, config["mode"])
            if config["enabled"] else "off")


def updates_for(config, tid):
    return (config["enabled"] and config["updates"]
            and config["overrides"].get(tid) not in ("B", "off"))


def clip(text, limit=6000):
    text = (text or "").strip().replace("\0", "")
    return text[:limit] + ("…" if len(text) > limit else "")


@dataclass(frozen=True)
class Notice:
    key: str
    owner: str
    tid: str
    title: str
    model: str
    kind: str
    text: str
    at: int
    demo: bool = False
    turn_id: str = ""

    @property
    def pinned(self):
        return self.kind in activity.REQUESTS

    @cached_property
    def excerpt(self):
        return clip(typography.excerpt(self.text), 160)

    def summary(self, preview):
        return dict(key=self.key, title=self.title, model=self.model, kind=self.kind,
                    text=self.excerpt if preview else "", at=self.at, tid=self.tid,
                    native=self.kind in activity.REQUESTS)


@dataclass(frozen=True)
class Signal:
    """Only keep the fields needed to withdraw a full-screen signal."""
    tid: str
    turn_id: str
    kind: str


@dataclass(frozen=True)
class Recap:
    """A presentation of outstanding events. Never a new inbox entry or turn."""
    signals: frozenset[Signal]
    kind = "全屏汇总"
    title = ""
    demo = False

    @property
    def waiting(self):
        return len({s.tid for s in self.signals if s.kind in activity.REQUESTS})

    @property
    def pinned(self):
        return bool(self.waiting)

    def label(self, tr):
        done = sum(s.kind == COMPLETE for s in self.signals)
        parts = []
        if self.waiting:
            parts.append(tr("待回应 {n}", n=self.waiting))
        if done:
            parts.append(tr("已完成 {n}", n=done))
        return "  ·  ".join(parts)


def make(owner, row, kind, text, turn_id=""):
    return Notice(uuid.uuid4().hex, owner, row["id"], row["title"], row.get("model") or "",
                  kind, clip(text), int(time.time()), turn_id=turn_id)


def sample(owner, mode):
    return Notice(uuid.uuid4().hex, owner, "", "消息提醒示例", "演示",
                  PROGRESS if mode == "A" else COMPLETE,
                  "两版封面已整理好。第一版留白更多，第二版突出标题。你更喜欢哪一版？",
                  int(time.time()), True)


class Cursor:
    """Keep the lifetime total separate from this run's outstanding signals."""

    def __init__(self, offset, row):
        self.offset = offset
        self.generation = object()
        self.rewound = self.lifecycle = False
        self.turn = identifier(row.get("turn_id"))
        self.started_at = row.get("turn_started", 0)
        self.ended = set()
        self.children = set()
        self.child_scope = set()
        self.requests = activity.Requests()
        self.completed = 0
        self.signals = set()
        self.watching = set()
        self.checked = None
        self.seen = deque(maxlen=128)
        self.last = None
        self.final = ""
        if self.turn and row.get("status") in ("completed", "aborted"):
            self.ended.add(self.turn)
        if row.get("preview"):
            self.last = ("baseline", row.get("reply_kind"), hash(row["preview"]))

    def staged(self):
        # A partial append or sharing violation cannot commit half a batch.
        new = copy(self)
        new.ended, new.children, new.seen = self.ended.copy(), self.children.copy(), self.seen.copy()
        new.signals, new.watching = self.signals.copy(), self.watching.copy()
        new.requests, new.child_scope = self.requests.staged(), self.child_scope.copy()
        return new

    @property
    def request(self):
        label = self.requests.label
        return (self.turn, label, self.requests.group) if label else None

    def parse(self, events, mode, row, *, updates=False, preview=False):
        batch = deque(maxlen=LIMIT)
        previous = self.request
        self.rewound = self.lifecycle = False
        for payload in events:
            kind = payload.get("type")
            if not isinstance(kind, str):
                continue
            if kind == "thread_rolled_back":
                # Withdraw invalidated cards. A past completion is still a past event.
                batch.clear()
                self.rewound = self.lifecycle = True
                self.generation = object()
                self.turn, self.final, self.last = "", "", None
                self.started_at = 0
                self.requests = activity.Requests()
                self.child_scope.clear()
                continue
            turn = identifier(payload.get("turn_id"))
            if turn and child_event(payload, turn):
                self.children.add(turn)
            if turn and turn in self.children:
                if kind in STARTS:
                    self.child_scope.add(turn)
                elif kind in ENDS + STOPPED:
                    self.child_scope.discard(turn)
                continue
            if turn and turn in self.ended:
                continue
            if kind in activity.DIRECT or kind in (activity.ASYNC, "_request_result"):
                if (updates and mode != "off" and self.turn and self.turn not in self.ended
                        and (turn == self.turn or (not turn and not self.child_scope))):
                    title = payload.get("question_title", "") if preview and kind == "request_user_input" else ""
                    self.requests.consume(payload, title)
                continue
            if kind in STOPPED + ENDS:
                # Require a positive terminal event with its own identity. A final
                # message, a quiet log or an unkeyed summary is not a completion.
                status = terminal_status(payload)
                if not turn or status in ("running", "unknown"):
                    continue
                self.ended.add(turn)
                self.lifecycle = True
                if status == "completed":
                    self.completed += 1
                    self.signals.add(turn)
                    self.watching.add(turn)
                    self.checked = None
                    if mode != "off":
                        text = payload.get("last_agent_message")
                        text = clip(text) if isinstance(text, str) else ""
                        final = self.final if not self.turn or self.turn == turn else ""
                        batch.append((COMPLETE, text or final or "任务已完成。", turn))
                elif (updates and mode != "off" and status in ("aborted", "error")
                      and "cancel" not in kind and payload.get("status") not in ("cancelled", "canceled")
                      and payload.get("reason") not in ("user_cancelled", "user_canceled", "user_interrupt")):
                    # No raw error text, exit codes or tool output in a card.
                    label = activity.FAILED if status == "error" else activity.INTERRUPTED
                    batch.append((label, "", turn))
                    self.watching.add(turn)
                    self.checked = None
                if self.turn == turn:
                    self.final = ""
                    self.started_at = 0
                    self.requests = activity.Requests()
                    self.child_scope.clear()
                continue
            if kind in STARTS or (turn and turn != self.turn):
                self.lifecycle |= kind in STARTS
                if turn != self.turn:
                    self.requests = activity.Requests()
                    self.child_scope.clear()
                    self.started_at = 0
                if kind in STARTS and not self.started_at:
                    self.started_at = (event_time(payload.get("started_at"))
                                       or event_time(payload.get("_recorded_at")) or int(time.time()))
                self.turn, self.last, self.final = turn, None, ""
            if mode == "off":
                continue
            if (updates and self.turn and (turn == self.turn or (not turn and not self.child_scope))
                    and (key := activity.published(payload))):
                # The async card and its tool acknowledgement share one call ID.
                # Never treat its text as a final answer or progress preview.
                title = activity.question_title(payload["item"]) if preview else ""
                self.requests.consume(dict(type="_published_question", call_id=key,
                                           _recorded_at=payload.get("_recorded_at")), title)
                continue
            item = visible(payload)
            if not item:
                continue
            role, text, key = item
            if role == "user":
                if self.requests.pending:
                    user = payload.get("item")
                    typed = (turn == self.turn and isinstance(user, dict)
                             and bool(identifier(user.get("client_id"))))
                    self.requests.answer(text, typed=typed)
                self.last, self.final = None, ""
                continue
            if not isinstance(text, str) or not text.strip():
                continue
            if key and isinstance(key, str):
                if (turn or self.turn, role, key) in self.seen:
                    continue
                self.seen.append((turn or self.turn, role, key))
            digest = hash(text.strip())
            if self.last and kind != self.last[0] and self.last[2] == digest:
                if self.last[1] == role or (kind == "agent_message"
                                            and payload.get("phase") is None):
                    continue
            self.last = (kind, role, digest)
            if role == "assistant":
                # Persistent may publish several final_answer items before it ends.
                self.final = clip(text)
            elif role == "progress" and mode == "A":
                source = turn or self.turn
                if source and source not in self.watching:
                    self.watching.add(source)
                    self.checked = None
                batch.append((PROGRESS, clip(text), source))
        # A request answered or superseded within the same scan never flashes.
        if self.request and self.request != previous and updates and mode != "off":
            batch.append((self.requests.label, self.requests.title, self.turn))
        return batch


class Inbox:
    """The engine lock protects the inbox. The HWND thread receives copies only."""

    def __init__(self, post, fullscreen=None):
        self.post = post
        self.fullscreen = fullscreen
        self.owner = ""
        self.cursors = {}
        self.starting = {}
        self.recent = deque(maxlen=LIMIT)
        self.allowed = frozenset()

    def reset(self, owner="", starting=None):
        self.owner = owner
        self.cursors.clear()
        self.starting = dict(starting or {})
        self.recent.clear()
        self.allowed = frozenset()
        if self.post:
            self.post("reset", owner)

    def restrict(self, tids):
        valid = frozenset(tids)
        if self.allowed == valid:
            return
        self.allowed = valid
        self.starting = {i: t for i, t in self.starting.items() if i in valid}
        self.cursors = {i: c for i, c in self.cursors.items() if i in valid}
        self.recent = deque((n for n in self.recent if n.tid in valid), maxlen=LIMIT)
        if self.post:
            self.post("restrict", (self.owner, valid))

    def forget(self, tid):
        """Never offer a reply to a message that was rolled back or replaced."""
        self.recent = deque((n for n in self.recent if n.tid != tid), maxlen=LIMIT)
        if self.post:
            self.post("forget", (self.owner, tid))

    def settle(self, tid, turn):
        """Withdraw only the old question, not the completion of the same turn."""
        self.recent = deque((n for n in self.recent if not (
            n.tid == tid and n.turn_id == turn and n.kind in activity.REQUESTS)), maxlen=LIMIT)
        if self.post:
            self.post("settled", (self.owner, (tid, turn)))

    def apply_settings(self, rows, config):
        if not config["preview"]:
            self.recent = deque((replace(n, text="") if n.kind == activity.QUESTION and n.text else n
                                 for n in self.recent), maxlen=LIMIT)
        for tid, cur in self.cursors.items():
            if not config["preview"]:
                cur.requests.titles.clear()
            if not updates_for(config, tid):
                if cur.request:
                    self.settle(tid, cur.turn)
                cur.requests = activity.Requests()
                if tid in rows:
                    rows[tid]["activity"] = ""
                    rows[tid]["state_since"] = cur.started_at

    def light_only(self, config):
        return (config["quiet"] == "always" or
                (config["quiet"] == "auto" and bool(self.fullscreen and self.fullscreen())))

    def mark_read(self, row, turns):
        """Withdraw these exact turns locally. Never write a Codex read receipt."""
        tid = row["id"]
        cur = self.cursors[tid]
        cur.signals.difference_update(turns)
        cur.watching.difference_update(turns)
        row["signals"] = len(cur.signals)
        # Viewing a result is never an answer to an open request.
        self.recent = deque((n for n in self.recent if n.tid != tid or n.turn_id not in turns
                             or n.kind in activity.REQUESTS), maxlen=LIMIT)
        if self.post:
            self.post("read", (self.owner, (tid, frozenset(turns))))

    def reconcile(self, row, boundary):
        """Withdraw native reads even when no new bytes were appended to the log."""
        tid = row["id"]
        cur = self.cursors.get(tid)
        read = set()
        if cur and cur.watching and boundary and cur.checked != boundary:
            read, resolved = boundary.covered(tid, cur.watching)
            cur.checked = boundary if resolved else None
            if read:
                self.mark_read(row, read)
        row["signals"] = len(cur.signals) if cur else 0
        row["activity"] = cur.requests.label if cur else ""
        running = (cur and cur.turn and cur.turn not in cur.ended and row.get("status") == "running"
                   and row.get("turn_id") == cur.turn)
        if running and row.get("turn_started"):
            cur.started_at = row["turn_started"]
        row["state_since"] = (cur.requests.since.get(cur.requests.current, 0) if row["activity"]
                              else cur.started_at if running else 0)
        return read

    def observe(self, row, end, config, boundary=None):
        tid = row["id"]
        old = self.cursors.get(tid)
        previous = old.request if old else None
        fresh = self._advance(row, end, config)
        cur = self.cursors.get(tid)
        if previous and previous != cur.request:
            self.settle(tid, previous[0])
        elif previous and old.requests.title != cur.requests.title:
            # An acknowledgement may precede the published title. Update the
            # existing card without changing its key or reopening a dismissed one.
            for i, note in enumerate(self.recent):
                if note.tid == tid and note.turn_id == cur.turn and note.kind == activity.QUESTION:
                    self.recent[i] = replace(note, text=cur.requests.title)
                    self.post("questionPreview", self.recent[i])
                    break
        read = self.reconcile(row, boundary)
        audible, quiet = False, None
        for kind, text, turn in fresh:
            if turn in read and kind not in activity.REQUESTS:
                continue
            note = make(self.owner, row, kind, text, turn)
            # Keep a long-lived card usable while other tasks generate traffic.
            # There is at most one live request per monitored thread (max 30).
            if len(self.recent) == LIMIT and self.recent[-1].kind in activity.REQUESTS:
                expired = next((n for n in reversed(self.recent) if n.kind not in activity.REQUESTS), None)
                if expired:
                    self.recent.remove(expired)
            self.recent.appendleft(note)
            if quiet is None:
                quiet = self.light_only(config)
            prefs = config.copy()
            if quiet:
                prefs["lightOnly"] = True
            self.post("show", (note, prefs, False))
            audible |= not quiet and kind not in activity.UPDATES
        return audible

    def _advance(self, row, end, config):
        """Start at launch or selection, even if an old profile has read positions."""
        tid = row["id"]
        old = self.cursors.get(tid)
        row["completed"] = old.completed if old else 0
        if old:
            row["scanned"] = old.offset
        if end is None:
            return ()
        if old is None:
            since = self.starting.get(tid)
            start = end
            if since is not None and row.get("updated", 0) >= int(since):
                try:
                    start = history.launch_offset(tid, self.owner, end, since)
                except (OSError, sqlite3.Error):
                    return ()
                except (ValueError, KeyError, TypeError, history.HistoryError):
                    pass
            self.starting.pop(tid, None)
            old = self.cursors[tid] = Cursor(start, row if start == end else {})
            row["scanned"] = start
        if end < old.offset:
            self.forget(tid)
            cur = Cursor(end, row)
            cur.ended.update(old.ended)
            cur.completed = old.completed
            cur.signals = old.signals.copy()
            cur.watching = cur.signals.copy()
            self.cursors[tid] = cur
            row["scanned"] = end
            return ()
        if end == old.offset:
            return ()
        cur = old.staged()
        mode = mode_for(config, tid) if self.post else "off"
        try:
            tracking = {"requests": tuple(cur.requests.pending)} if cur.requests.pending else {}
            events = history.notice_events(tid, self.owner, old.offset, end, **tracking)
            fresh = cur.parse(events, mode, row, updates=updates_for(config, tid),
                              preview=config["preview"])
        except (OSError, sqlite3.Error, history.HistoryError):
            return ()
        except (ValueError, KeyError, TypeError):
            # Re-establish a boundary rather than replay a replaced log.
            self.forget(tid)
            old.offset = end
            row["scanned"] = end
            return ()
        cur.offset = end
        self.cursors[tid] = cur
        row.update(completed=cur.completed, scanned=end)
        if cur.rewound:
            self.forget(tid)
        return fresh

    def find(self, key):
        return next((n for n in self.recent if n.key == key and n.owner == self.owner), None)
