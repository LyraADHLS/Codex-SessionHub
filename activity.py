"""Small, transient status signals. Never copy tool arguments or answers into a notice."""
from collections import deque
import json
import re

from messages import identifier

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

    Async questions are announced only after a matching positive acknowledgement.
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


class Requests:
    """One non-repeating indicator for the current main turn's open requests."""

    def __init__(self):
        self.pending = {}
        self.seen = deque(maxlen=128)

    def staged(self):
        other = Requests()
        other.pending, other.seen = self.pending.copy(), self.seen.copy()
        return other

    @property
    def label(self):
        return next((kind for kind in REQUESTS if kind in self.pending.values()), "")

    def consume(self, payload):
        kind = payload.get("type")
        key = identifier(payload.get("call_id")) or identifier(payload.get("id"))
        if not key or len(key) > 256 or not key.isascii():
            return
        if kind == "_request_result":
            if self.pending.get(key) in (ASYNC, QUESTION) and payload.get("accepted") is True:
                self.pending[key] = QUESTION
            else:
                self.pending.pop(key, None)
        elif (kind == ASYNC or kind in DIRECT) and key not in self.seen:
            if len(self.pending) >= 64:
                return
            self.seen.append(key)
            self.pending[key] = DIRECT.get(kind, ASYNC)

    def answer(self, text):
        for key in answered(text):
            self.pending.pop(key, None)
