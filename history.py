"""Read the human-visible transcript from an owned, append-only Codex log.

Only published message events count. Raw model inputs, reasoning, tool calls and
their results are not a transcript. They are never included as a fallback.
"""

from datetime import datetime
import json
import os
import re

import activity
import threads
from messages import child_event, identifier, visible as _visible

BLOCK = 256 * 1024
MESSAGE_RECORD_LIMIT = 32 * 1024 * 1024
# Reject an unusually large response rather than silently truncating it.
TEXT_LIMIT = 32 * 1024 * 1024
EVENT_TYPES = (b'"UserMessage"', b'"AgentMessage"', b'"agent_message"', b'"user_message"',
               b'"task_complete"', b'"turn_complete"', b'"thread_rolled_back"',
               b'"task_started"', b'"turn_started"')
EVENT = re.compile(rb'"type"\s*:\s*"event_msg"')
ITEM_TYPE = re.compile(rb'"item"\s*:\s*\{\s*"type"\s*:\s*"([^"]+)"')


class HistoryError(Exception):
    pass


def _events(stream, end, flags, event_types=EVENT_TYPES, *, signals=False, requests=()):
    """Read up to one fixed snapshot boundary. Never load entire tool blobs."""
    remaining = end - stream.tell()
    tracked = set(requests)
    while remaining > 0:
        part = stream.readline(min(BLOCK, remaining))
        if not part:
            raise HistoryError("读取期间本机记录有变动，请刷新重试")
        remaining -= len(part)
        head = part[:1024]
        if signals and (marker := activity.marker(part, tracked)):
            yield marker, ""
            continue
        candidate = EVENT.search(head) and any(t in head for t in event_types)
        if candidate and (match := ITEM_TYPE.search(head)):
            candidate = match[1] in (b"UserMessage", b"AgentMessage",
                                     b"user_message", b"agent_message")
        keep = [part] if candidate else None
        size = len(part)
        while remaining and not part.endswith(b"\n"):
            part = stream.readline(min(BLOCK, remaining))
            if not part:
                raise HistoryError("读取期间本机记录有变动，请刷新重试")
            remaining -= len(part)
            if keep:
                size += len(part)
                if size > MESSAGE_RECORD_LIMIT:
                    flags["skipped"] += 1
                    keep = None
                else:
                    keep.append(part)
        if not part.endswith(b"\n"):
            flags["partial"] = True
            break
        if not keep:
            continue
        try:
            row = json.loads(b"".join(keep))
            if (isinstance(row, dict) and row.get("type") == "event_msg"
                    and isinstance(row.get("payload"), dict)):
                payload = row["payload"]
                stamp = row.get("timestamp")
                stamp = stamp if isinstance(stamp, str) else ""
                if signals and identifier(payload.get("type")) in activity.DIRECT:
                    # Approval event bodies can include commands and paths.
                    if child_event(payload, identifier(payload.get("turn_id"))):
                        continue
                    key = payload.get("call_id") or payload.get("id")
                    if (isinstance(key, str) and key.isascii() and 0 < len(key) <= 256
                            and len(tracked) < 64):
                        tracked.add(key)
                        request = dict(type=payload["type"], call_id=key, turn_id=payload.get("turn_id"))
                        if payload["type"] == "request_user_input":
                            request["question_title"] = activity.question_title(payload)
                        yield request, stamp
                    continue
                yield payload, stamp
        except (ValueError, RecursionError):
            flags["skipped"] += 1


def notice_events(tid, owner, start, end, *, positions=False, requests=()):
    """Stream only published messages and lifecycle events in the new segment."""
    extra = (b'"task_aborted"', b'"turn_aborted"', b'"turn_failed"', b'"task_failed"',
             b'"turn_cancelled"', b'"task_cancelled"', b'"turn_canceled"', b'"task_canceled"', b'"error"')
    home = threads._home()
    row, = threads._inventory(home, owner, selected=(tid,))
    with threads.owned_log(home, row, row["_path"]) as stream:
        if not stream.tell() <= start <= end <= os.fstat(stream.fileno()).st_size:
            raise HistoryError("消息读取位置已变化")
        stream.seek(start - 1)
        if stream.read(1) != b"\n":
            raise HistoryError("消息边界已变化")
        flags = {"skipped": 0}
        for payload, stamp in _events(stream, end, flags, EVENT_TYPES + extra + activity.EVENTS,
                                      signals=True, requests=requests):
            if stamp:
                payload["_recorded_at"] = stamp
            yield (stream.tell(), payload) if positions else payload
        if flags.get("partial"):
            raise HistoryError("消息仍在写入")


def launch_offset(tid, owner, end, since):
    """Include work finishing during sign-in. Skip earlier records without replaying them.

    Walk only the timestamped suffix of a freshly modified log, never its whole
    history. Unknown or out-of-order records fail closed at the older boundary.
    """
    home = threads._home()
    row, = threads._inventory(home, owner, selected=(tid,))
    with threads.owned_log(home, row, row["_path"]) as stream:
        floor = stream.tell()
        if not floor <= end <= os.fstat(stream.fileno()).st_size:
            raise HistoryError("记录边界已变化")
        start, left = end, end
        limit = max(floor, end - 16 * 1024 * 1024)
        block = BLOCK
        while left > limit:
            pos = max(limit, left - block)
            stream.seek(pos)
            data = stream.read(left - pos)
            if len(data) != left - pos or not data.endswith(b"\n"):
                return start
            if pos > floor:
                skip = data.find(b"\n") + 1
                if skip == len(data):
                    if pos == limit:
                        break
                    block *= 2
                    continue
                pos += skip
                data = data[skip:]
            cursor = left
            for raw in reversed(data.split(b"\n")[:-1]):
                match = re.match(rb'\s*\{\s*"timestamp"\s*:\s*"([^"]{1,64})"', raw[:128])
                if not match:
                    return start
                try:
                    stamp = datetime.fromisoformat(match[1].decode("ascii").replace("Z", "+00:00"))
                    if stamp.tzinfo is None or stamp.timestamp() < since:
                        return start
                except (ValueError, OSError, OverflowError):
                    return start
                cursor -= len(raw) + 1
                start = cursor
            left = pos
        return start


def read_history(tid, owner, after=None):
    if not owner or not tid:
        raise HistoryError("缺少对话归属信息")
    home = threads._home()
    rows = threads._inventory(home, owner, tid)
    if len(rows) != 1:
        raise HistoryError("对话归属已变更、已归档或不可用")
    row = rows[0]
    messages, turns, seen = [], [], set()
    flags = {"partial": False, "skipped": 0}
    total = 0
    last_source = ""
    with threads.owned_log(home, row, row["_path"]) as stream:
        stat = os.fstat(stream.fileno())
        if after is not None:
            if type(after) is not int or not stream.tell() <= after <= stat.st_size:
                raise HistoryError("上次阅读位置已变化，请改看全文")
            stream.seek(after-1)
            if stream.read(1) != b"\n":
                raise HistoryError("上次阅读位置失效，请改看全文")
        for payload, stamp in _events(stream, stat.st_size, flags):
            kind = payload.get("type")
            if after is not None and kind in ("task_complete", "turn_complete"):
                # The matching message may be on the other side of the bookmark.
                # A completion summary is not a second copy of the final reply.
                continue
            if kind in ("task_started", "turn_started"):
                turns.append(len(messages))
                last_source = ""
                continue
            if kind == "thread_rolled_back":
                n = payload.get("num_turns")
                if type(n) is not int or not 0 < n <= len(turns):
                    if after is not None:
                        raise HistoryError("对话回退到了上次阅读之前，请改看全文")
                    raise HistoryError("此对话有无法确认的回退记录，请在 Codex 中查看")
                del messages[turns[-n]:]
                del turns[-n:]
                last_source = ""
                continue
            visible = _visible(payload)
            if not visible:
                continue
            role, text, key = visible
            if not isinstance(text, str) or not text.strip():
                continue
            if key and isinstance(key, str):
                if (role, key) in seen:
                    continue
                seen.add((role, key))
            # Some versions expose the same message as both a completed item
            # and a legacy event. Preserve intentional repeated user inputs.
            if messages and last_source:
                prev = messages[-1]
                if kind in ("task_complete", "turn_complete") and prev["role"] == "assistant":
                    continue
                if (kind != last_source and prev["role"] == role
                        and prev["text"] == text):
                    continue
            total += len(text)
            if total > TEXT_LIMIT:
                raise HistoryError("此对话的纯文字超过 32 Mi 字符，请在 Codex 中查看")
            messages.append({"role": role, "text": text, "at": stamp, "end": stream.tell()})
            last_source = kind
        latest = os.fstat(stream.fileno())
        if (latest.st_size < stat.st_size or
                (latest.st_size == stat.st_size and latest.st_mtime_ns != stat.st_mtime_ns)):
            raise HistoryError("读取期间本机记录有变动，请刷新重试")
    return dict(messages=messages, updated=int(stat.st_mtime), through=stat.st_size,
                newer=latest.st_size > stat.st_size, **flags)
