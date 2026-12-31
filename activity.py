"""Small, transient status signals. Never copy tool arguments or answers into a notice."""
from collections import deque
import json
import re
import time

from messages import event_time, identifier

QUESTION, PERMISSION = "有新提问", "有授权请求"
FAILED, INTERRUPTED = "任务失败", "任务中断"
REQUESTS = (QUESTION, PERMISSION)
UPDATES = REQUESTS + (FAILED, INTERRUPTED)
DIRECT = {"request_user_input": QUESTION, "request_permissions": PERMISSION,
          "exec_approval_request": PERMISSION, "apply_patch_approval_request": PERMISSION}
EVENTS = tuple(f'"{name}"'.encode() for name in DIRECT)
ASYNC = "request_user_input_async"
REPLY = re.compile(r"<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>", re.S)


def marker(line, tracked):
    """Reduce a bounded record to a call ID and lifecycle flag before dispatch.

    A matching acknowledgement or a published question confirms an async call.
    The remaining tool traffic is not part of the visible transcript.
    """
    if (len(line) > 65536 or not line.endswith(b"\n")
            or b'"response_item"' not in line[:160] or b'"function_call' not in line[:260]):
        return
    result = b'"function_call_output"' in line[:260]
    if result and (not tracked or not any(k.encode("utf8") in line[:2048] for k in tracked)):
        return
    if not result and b'"request_user_input' not in line and b'"request_permissions"' not in line:
        return
    try:
        record = json.loads(line)
        if not isinstance(record, dict) or record.get("type") != "response_item":
            return
        p = record.get("payload")
        if not isinstance(p, dict):
            return
        key = identifier(p.get("call_id"))
        if not key or len(key) > 256 or not key.isascii():
            return
        if p.get("type") == "function_call_output":
            if key not in tracked:
                return
            tracked.discard(key)
            raw = p.get("output")
            accepted = False
            if isinstance(raw, str) and len(raw) <= 512 and "accepted" in raw:
                try:
                    answer = json.loads(raw)
                    accepted = isinstance(answer, dict) and answer.get("accepted") is True
                except (ValueError, RecursionError):
                    pass
            return dict(type="_request_result", call_id=key, accepted=accepted)
        if p.get("type") == "function_call" and p.get("status") in (None, "completed", "in_progress"):
            name = p.get("name")
            if name in (ASYNC, "request_user_input", "request_permissions"):
                if len(tracked) >= 64:
                    return
                tracked.add(key)
                return dict(type=name, call_id=key)
    except (ValueError, RecursionError):
        return


def answered(text):
    """Match only a structured reply from a public user item, never free-form prose."""
    if not isinstance(text, str) or len(text) > 65536:
        return
    match = REPLY.fullmatch(text.strip())
    if not match:
        return
    try:
        answers = json.loads(match[1])
        if isinstance(answers, list):
            for item in answers:
                if not isinstance(item, dict):
                    continue
                ref = json.loads(item.get("questionItemId", ""))
                if (isinstance(ref, list) and len(ref) >= 2 and ref[0] == ASYNC
                        and isinstance(ref[1], str)):
                    yield ref[1]
    except (ValueError, TypeError, RecursionError):
        return


def published(payload):
    """The public question item can arrive even when the tool envelope was missed."""
    item = payload.get("item")
    if (payload.get("type") != "item_completed" or not isinstance(item, dict)
            or item.get("type") not in ("AgentMessage", "agent_message")
            or item.get("delivery") != "async"):
        return
    questions = item.get("questions")
    if (isinstance(questions, list) and questions
            and all(isinstance(q, dict) and identifier(q.get("title")) for q in questions)):
        key = identifier(item.get("id"))
        if key and len(key) <= 256 and key.isascii():
            return key


def question_title(item):
    """Use only a public, structured question. Never inspect arguments or option text."""
    questions = item.get("questions")
    if not isinstance(questions, list) or not questions or not isinstance(questions[0], dict):
        return ""
    q = questions[0]
    label = identifier(q.get("title"))
    if item.get("type") == "request_user_input":
        label = identifier(q.get("question")) or label
    # Plain text only. Screen controls and bidi overrides don't belong on an alert.
    label = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", " ", label[:512])
    label = " ".join(label.split())
    return label if len(label) <= 160 else label[:159] + "…"


class Requests:
    """One non-repeating indicator for the current main turn's open requests."""

    def __init__(self):
        self.pending = {}
        self.since = {}
        self.titles = {}
        self.seen = deque(maxlen=128)
        self.group = ""

    def staged(self):
        other = Requests()
        other.pending, other.seen = self.pending.copy(), self.seen.copy()
        other.since, other.titles = self.since.copy(), self.titles.copy()
        other.group = self.group
        return other

    @property
    def label(self):
        return next((kind for kind in REQUESTS if kind in self.pending.values()), "")

    @property
    def current(self):
        label = self.label
        return next((k for k, kind in self.pending.items() if kind == label), "")

    @property
    def title(self):
        return self.titles.get(self.current, "")

    def remove(self, key):
        self.pending.pop(key, None)
        self.since.pop(key, None)
        self.titles.pop(key, None)

    def consume(self, payload, title=""):
        kind = payload.get("type")
        key = identifier(payload.get("call_id")) or identifier(payload.get("id"))
        if not key or len(key) > 256 or not key.isascii():
            return
        previous = self.label
        if kind == "_request_result":
            if self.pending.get(key) in (ASYNC, QUESTION) and payload.get("accepted") is True:
                self.pending[key] = QUESTION
            else:
                self.remove(key)
        elif kind == "_published_question" and self.pending.get(key) == ASYNC:
            self.pending[key] = QUESTION
        elif (kind in (ASYNC, "_published_question") or kind in DIRECT) and key not in self.seen:
            if len(self.pending) >= 64:
                return
            self.seen.append(key)
            self.pending[key] = QUESTION if kind == "_published_question" else DIRECT.get(kind, ASYNC)
        if self.pending.get(key) in REQUESTS:
            if key not in self.since:
                self.since[key] = event_time(payload.get("_recorded_at")) or int(time.time())
            if title and self.pending[key] == QUESTION:
                self.titles[key] = title
        if self.label != previous:
            self.group = self.current

    def answer(self, text, *, typed=False):
        previous = self.label
        for key in answered(text):
            if self.pending.get(key) in (ASYNC, QUESTION):
                self.remove(key)
        # A plain, client-authored reply carries no question ID. Retire only
        # a single unambiguous question indicator, never an approval request.
        if (typed and len(self.pending) == 1 and self.label == QUESTION
                and isinstance(text, str) and text.strip() and not text.lstrip().startswith("<")):
            self.remove(self.current)
        if self.label != previous:
            self.group = self.current
