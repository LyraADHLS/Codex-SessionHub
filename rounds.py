"""One public turn at a time. Read the owned log header before any projection."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import re
import sqlite3

import history
import threads
from messages import message_text, visible

# Keep a missing or lagging SQLite projection from causing a multi-GB scan.
TAIL = 16 * 1024 * 1024
MAX_ITEMS = 512
MAX_CHARS = 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
STARTS = ("task_started", "turn_started")
ENDS = ("task_complete", "turn_complete")


def _boundary(stream, offset, limit):
    if not (type(offset) is int and 0 < offset < limit):
        return None
    stream.seek(offset - 1)
    if stream.read(1) != b"\n":
        return None
    try:
        record = json.loads(stream.readline(64 * 1024))
        p = record.get("payload")
        if record.get("type") == "event_msg" and p.get("type") in STARTS:
            return p.get("turn_id")
    except (ValueError, AttributeError, RecursionError):
        pass
    return None


def _index_path(home):
    paths = [(int(m[1]), p) for p in home.glob("thread_history_*.sqlite")
             if (m := re.fullmatch(r"thread_history_(\d+)\.sqlite", p.name))]
    if not paths:
        return
    path = max(paths)[1].resolve()
    return path if path.parent == home else None


def _index(home, tid, stream, floor, size, before):
    path = _index_path(home)
    if not path:
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        db.set_progress_handler(lambda: 1, 350000)
        db.execute("BEGIN")
        state = db.execute("""SELECT next_rollout_byte_offset FROM thread_history_projection_state
                              WHERE thread_id=?""", (tid,)).fetchone()
        if not state or state[0] != size:
            return
        cursor = before or size
        turns = db.execute("""SELECT turn_id, rollout_byte_offset, rollout_end_byte_offset
            FROM thread_turns WHERE thread_id=? AND rollout_byte_offset < ?
            ORDER BY rollout_ordinal DESC LIMIT 2""", (tid, cursor)).fetchall()
        if not turns:
            return
        turn, start, end = turns[0]
        if not turn or start < floor or _boundary(stream, start, size) != turn:
            return
        if before and not db.execute("""SELECT 1 FROM thread_turns WHERE thread_id=?
                AND rollout_byte_offset=?""", (tid, before)).fetchone():
            raise history.HistoryError("前后记录已变化，请回到最新一轮。")
        if end is not None and not start < end <= cursor:
            return
        # Only completed, human-facing items. Never use a tool or raw input as text.
        records = db.execute("""SELECT item_type, substr(item_json,1,?), created_at_ms
            FROM thread_items WHERE thread_id=? AND turn_id=? AND completed_at_ms IS NOT NULL
            AND item_type IN ('userMessage','agentMessage')
            ORDER BY rollout_ordinal DESC LIMIT ?""", (MAX_JSON, tid, turn, MAX_ITEMS + 1))
        messages, length, clipped = [], 0, False
        for kind, raw, created in records:
            item = json.loads(raw)
            if item.get("type") != kind:
                return
            if kind == "userMessage":
                role, text = "user", message_text(item)
            else:
                phase = item.get("phase")
                if phase not in (None, "final_answer", "final", "commentary"):
                    continue
                role = "progress" if phase == "commentary" else "assistant"
                text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            if len(messages) == MAX_ITEMS or length + len(text) > MAX_CHARS:
                clipped = True
                break
            length += len(text)
            at = datetime.fromtimestamp(created / 1000, timezone.utc).isoformat() if created else ""
            messages.append(dict(role=role, text=text, at=at))
        if not messages:
            return
        previous = turns[1][2] if len(turns) == 2 else floor
        # Offset of the preceding completed turn allows a safe read acknowledgement
        # even when metadata records occur between consecutive turns.
        covered = previous if type(previous) is int and floor <= previous <= start else start
        return dict(messages=messages[::-1], turn_id=turn, start=start, earlier=len(turns) > 1,
                    covered=covered, partial=False, skipped=0, clipped=clipped)


def _tail(stream, floor, stop):
    """Legacy clients and projection lag. Scan bounded chunks from the end."""
    flags = dict(partial=False, skipped=0)
    left, lower, width = stop, max(floor, stop - TAIL), 256 * 1024
    chunks, marker, legacy = [], None, None
    while left > lower:
        pos = max(lower, left - width)
        stream.seek(pos)
        if pos > floor:
            stream.seek(pos - 1)
            if stream.read(1) != b"\n":
                # Never treat an interior fragment of a tool record as a message.
                stream.readline(left - pos)
        first = stream.tell()
        events = []
        for payload, stamp in history._events(stream, left, flags):
            end = stream.tell()
            kind = payload.get("type")
            if kind == "thread_rolled_back":
                events.clear()
                events.append((None, None, None, "rollback"))
            elif kind in STARTS:
                events.append((payload, stamp, end, "start"))
            elif (msg := visible(payload)) and isinstance(msg[1], str) and msg[1].strip():
                events.append((payload, stamp, end, msg[0]))
        chunks.append(events)
        if any(e[3] in ("start", "rollback") for e in events):
            break
        if first == left and pos > lower:
            # A single large line spans this entire piece. Retry from farther back.
            width = min(TAIL, width * 2)
            continue
        left = first
        width = min(TAIL, width * 2)
        if pos == lower:
            break
    source = [event for block in reversed(chunks) for event in block]
    for index in range(len(source) - 1, -1, -1):
        _, _, _, role = source[index]
        if role == "start":
            marker = index
            break
        if role == "rollback":
            raise history.HistoryError("对话已回退，请刷新或在原会话中查看。")
        if role == "user" and legacy is None:
            legacy = index
    start_index = marker if marker is not None else legacy
    chosen = source[start_index or 0:]
    if not chosen:
        if lower > floor:
            raise history.HistoryError("这段记录较大，本地索引尚未就绪。请刷新或打开原会话。")
        return dict(messages=[], start=floor, earlier=False, covered=floor,
                    clipped=False, **flags)
    # Recover the exact byte offset of the start record. The current snapshot
    # may have an older sibling, so do not round up to the next record.
    end = chosen[0][2]
    start = _line_start(stream, end, floor)
    messages, seen, last, length = [], set(), "", 0
    clipped = start_index is None and lower > floor
    for payload, stamp, end, role in chosen:
        if role == "start":
            continue
        kind = payload.get("type")
        _, text, key = visible(payload)
        if key and isinstance(key, str):
            if (role, key) in seen:
                continue
            seen.add((role, key))
        if messages and messages[-1]["role"] == role and (
                kind in ENDS or (last != kind and text == messages[-1]["text"])):
            continue
        length += len(text)
        messages.append(dict(role=role, text=text, at=stamp, end=end))
        last = kind
    drop = max(0, len(messages) - MAX_ITEMS)
    length -= sum(len(m["text"]) for m in messages[:drop])
    while drop < len(messages) and length > MAX_CHARS:
        length -= len(messages[drop]["text"])
        drop += 1
    if drop:
        clipped = True
        messages = messages[drop:]
    earlier = bool(start_index) or first > floor
    turn = chosen[0][0].get("turn_id") if marker is not None else None
    return dict(messages=messages, turn_id=turn, start=start, earlier=earlier and start > floor,
                covered=start if earlier else floor, clipped=clipped, **flags)


def _line_start(stream, end, floor):
    limit = end - 1
    while limit > floor:
        pos = max(floor, limit - 65536)
        stream.seek(pos)
        mark = stream.read(limit - pos).rfind(b"\n")
        if mark >= 0:
            return pos + mark + 1
        limit = pos
    return floor


def read_turn(tid, owner, before=None):
    if not tid or not owner:
        raise history.HistoryError("缺少对话归属信息")
    home = threads._home()
    rows = threads._inventory(home, owner, tid)
    if len(rows) != 1:
        raise history.HistoryError("对话已归档或不属于当前账号")
    row = rows[0]
    with threads.owned_log(home, row, row["_path"]) as stream:
        floor = stream.tell()
        stat = os.fstat(stream.fileno())
        size = stat.st_size
        if before is not None:
            if type(before) is not int or not floor < before < size:
                raise history.HistoryError("阅读位置已变化，请回到最新一轮。")
            stream.seek(before - 1)
            if stream.read(1) != b"\n":
                raise history.HistoryError("记录已变化，请回到最新一轮。")
        try:
            result = _index(home, tid, stream, floor, size, before)
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError,
                OverflowError, RecursionError):
            result = None
        if not result:
            result = _tail(stream, floor, before or size)
        latest = os.fstat(stream.fileno())
        if latest.st_size < size or (size == latest.st_size and
                                     latest.st_mtime_ns != stat.st_mtime_ns):
            raise history.HistoryError("读取期间记录有变化，请刷新。")
        result.update(through=before or size, updated=int(stat.st_mtime),
                      newer=latest.st_size > size, older=before is not None)
        return result
