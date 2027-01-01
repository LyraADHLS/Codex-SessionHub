"""Read-only discovery of local Codex user threads and their bounded log tails.

This module never edits a session, starts a turn or treats a quiet log as success.
The optional owner parameter is a fingerprint, not an email or an access token.
"""

import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

import brief
import references
from messages import STARTS, ENDS, STOPPED, child_event, event_time, terminal_status, visible
from account import fingerprint


STALE_SECONDS = 15 * 60
TAIL_LIMIT = 3 * 1024 * 1024
HEADER_LIMIT = 1024 * 1024
PREVIEW_LIMIT = 1000


def _home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()


def _db(home, *, timeout=1):
    versions = [(int(m[1]), path) for path in home.glob("state_*.sqlite")
                if (m := re.fullmatch(r"state_(\d+)\.sqlite", path.name))]
    if not versions:
        raise FileNotFoundError("未找到 Codex 本地对话数据库")
    database = max(versions)[1]
    return sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=timeout)


def _names(home):
    names = {}
    try:
        with (home / "session_index.jsonl").open("rb") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                    if isinstance(record.get("thread_name"), str):
                        names[record["id"]] = record["thread_name"]
                except (ValueError, TypeError, KeyError, AttributeError):
                    continue
    except OSError:
        pass
    return names


def _inventory(home, owner, thread_id=None, *, selected=None, reply_context=False):
    if (owner is not None and not owner) or (selected is not None and not selected):
        return []
    with closing(_db(home)) as db:
        db.row_factory = sqlite3.Row
        columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
        required = {"id", "rollout_path", "archived", "creator_user_id", "creator_account_id"}
        if not required <= columns:
            raise RuntimeError("对话数据库缺少归属字段，请检查 Codex 版本")
        optional = {"source", "thread_source", "agent_path", "attached_thread_parent_id"}
        if selected is None:
            optional.update(("title", "name", "cwd", "updated_at", "updated_at_ms",
                             "model", "model_provider", "reasoning_effort"))
        elif reply_context:
            optional.update(("cwd", "reasoning_effort"))
        select = ", ".join(sorted(required | (columns & optional)))
        query = f"SELECT {select} FROM threads WHERE archived=0"
        params = ()
        if selected is not None:
            # The fast poll has at most 30 IDs and needs no names or previews.
            params = tuple(selected)
            query += " AND id IN (" + ",".join("?" for _ in params) + ")"
        elif thread_id is not None:
            query += " AND id=?"
            params = (thread_id,)
        records = db.execute(query, params)
        rows = []
        names = None
        for record in records:
            row = dict(record)
            if row.get("agent_path") or row.get("attached_thread_parent_id"):
                continue
            if row.get("thread_source"):
                if row["thread_source"] != "user":
                    continue
            elif row.get("source") not in {"vscode", "cli", "exec", "appServer", "app_server"}:
                continue
            key = fingerprint(row["creator_user_id"], row["creator_account_id"])
            if not key or (owner is not None and key != owner):
                continue
            if selected is not None:
                entry = {"id": row["id"], "owner": key, "_path": row["rollout_path"]}
                if reply_context:
                    entry["cwd"] = row.get("cwd") if isinstance(row.get("cwd"), str) else ""
                    effort = row.get("reasoning_effort")
                    entry["reasoning_effort"] = effort.strip() if isinstance(effort, str) else ""
                rows.append(entry)
                continue
            title = row.get("name")
            if not title:
                if names is None:
                    names = _names(home)
                title = names.get(row["id"]) or row.get("title") or "未命名对话"
            rows.append({
                "id": row["id"],
                "owner": key,
                "title": " ".join(title.split())[:150],
                "cwd": row.get("cwd") or "",
                **{key: row[key].strip()[:120] for key in
                   ("model", "model_provider", "reasoning_effort")
                   if isinstance(row.get(key), str) and row[key].strip()},
                "updated": int((row.get("updated_at_ms") or 0) // 1000
                               or row.get("updated_at") or 0),
                "_path": row["rollout_path"],
            })
    return rows if selected is not None else sorted(rows, key=lambda r: r["updated"], reverse=True)


def list_threads(owner=None):
    """Return metadata only; pass the active account fingerprint for scoped reads."""
    rows = _inventory(_home(), owner)
    for row in rows:
        del row["_path"]
    return rows


def _turn_start(lines, turn):
    for raw in reversed(lines):
        if len(raw) > 65536:
            continue
        head = raw[:512]
        if b'"task_started"' not in head and b'"turn_started"' not in head:
            continue
        try:
            record = json.loads(raw)
            payload = record.get("payload")
            if (record.get("type") == "event_msg" and payload.get("type") in STARTS
                    and payload.get("turn_id") == turn and not child_event(payload, turn)):
                return event_time(payload.get("started_at")) or event_time(record.get("timestamp"))
        except (ValueError, AttributeError, RecursionError):
            continue
    return 0


def _parse(tail, truncated, *, timing=None):
    """Estimate the latest turn from structured events, newest first.

    A partial write, malformed record or new user/agent activity masks any older
    terminal event. Never use response text or file age to infer completion.
    """
    if not tail.endswith(b"\n"):
        return "unknown", "", "", "", ""
    state, turn_id, preview, role, prompt = "", "", "", "", ""
    endings = ENDS + STOPPED + ("error",)
    lines = tail.split(b"\n")
    records = reversed(lines[int(truncated):])
    for raw in records:
        if not raw.strip():
            continue
        record = json.loads(raw)
        payload = record.get("payload") or {}
        category = record.get("type")
        kind = payload.get("type")
        if category == "event_msg":
            if kind == "thread_rolled_back":
                # A bounded reverse scan cannot reconstruct older turn boundaries.
                # Do not surface removed answers or use them to trigger a rule.
                return "unknown", "", "", "", ""
            current = payload.get("turn_id") or ""
            if not isinstance(current, str):
                return "unknown", "", "", "", ""
            if current and child_event(payload, current):
                continue
            if current and turn_id and current != turn_id:
                break
            if not turn_id and current:
                turn_id = current
            message = visible(payload)
            if message and isinstance(message[1], str) and message[1].strip():
                if message[0] == "user":
                    prompt = message[1]
                elif not preview:
                    role, preview = message[:2]
            if kind in endings:
                if not state:
                    state = terminal_status(payload)
                    if state == "completed" and not preview:
                        # Older clients may have kept the answer only as an item.
                        continue
                break
            if kind in {"task_started", "turn_started", "user_message"}:
                state = state or "running"
                break
            if kind == "item_completed":
                state = state or "running"
                item = payload.get("item") or {}
                if item.get("type") in {"UserMessage", "user_message"}:
                    break
            elif kind == "agent_message":
                state = state or "running"
            elif kind not in {"token_count", "thread_settings_applied", "thread_name_updated"}:
                state = state or "unknown"
        elif category == "response_item":
            state = state or "running"
        elif category == "turn_context":
            turn_id = turn_id or payload.get("turn_id") or ""
            state = state or "running"
            break
        elif category not in {"token_usage_record", "session_meta", "world_state"}:
            state = state or "unknown"
        if state and turn_id and preview:
            break
    # Only decode candidates for the last public user message. Never surface
    # raw model input, internal phases or tools, even in a short preview.
    if not prompt:
        for raw in records:
            head = raw[:1024]
            if b'"thread_rolled_back"' in head:
                break
            if b'"UserMessage"' not in head and b'"user_message"' not in head:
                continue
            record = json.loads(raw)
            if record.get("type") != "event_msg":
                continue
            message = visible(record.get("payload") or {})
            if message and message[0] == "user":
                prompt = message[1]
                break
    if timing is not None and state == "running" and turn_id:
        timing["turn_started"] = _turn_start(lines[int(truncated):], turn_id)
    return state or "unknown", turn_id, preview.strip(), role, prompt


@contextmanager
def owned_log(home, row, path, *, after=None):
    """Match both DB and rollout identities before reading a single message."""
    if os.name == "nt":
        path = path.removeprefix("\\\\?\\")
    path = Path(path).resolve()
    if path.suffix != ".jsonl" or not path.is_relative_to((home / "sessions").resolve()):
        raise ValueError("日志位置不正确")
    with path.open("rb") as stream:
        if after is not None and os.fstat(stream.fileno()).st_size <= after:
            # Nothing to consume. Rotation is handled by the normal scan.
            yield None
            return
        header = json.loads(stream.readline(HEADER_LIMIT))
        meta = header.get("payload") or {}
        if (header.get("type") != "session_meta" or meta.get("id") != row["id"]
                or not row["owner"]
                or fingerprint(meta.get("creator_user_id"), meta.get("creator_account_id"))
                != row["owner"]):
            raise ValueError("日志归属无法核验")
        yield stream


def _observe(home, row, cache=None):
    path = row.pop("_path")
    row.update(status="unknown", turn_id="", preview="")
    previous = cache.pop(row["id"], None) if cache is not None else None
    try:
        with owned_log(home, row, path) as stream:
            before = os.fstat(stream.fileno())
            if cache is not None:
                # This is only a polling optimization. Even a hit rechecks both
                # DB ownership and the current session header. Never cache a tail.
                stamp = (home, path, row["owner"], row.get("cwd"), before.st_dev,
                         before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                if previous and previous[0] == stamp and time.monotonic() < previous[1]:
                    cache[row["id"]] = previous
                    row.update(previous[2])
                    row["extra_refs"] = [ref.copy() for ref in row["extra_refs"]]
                    if row["status"] == "running" and time.time() - before.st_mtime > STALE_SECONDS:
                        row["status"] = "stale"
                    return row
            start = max(0, before.st_size - TAIL_LIMIT)
            stream.seek(start)
            tail = stream.read(TAIL_LIMIT)
            timing = {}
            state, turn, preview, role, prompt = _parse(tail, bool(start), timing=timing)
            after = os.fstat(stream.fileno())
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                return row
        if state == "running" and time.time() - after.st_mtime > STALE_SECONDS:
            state = "stale"
        if tail.endswith(b"\n"):
            row["log_end"] = after.st_size
            if start and state == "running" and turn and not timing.get("turn_started"):
                timing["turn_started"] = brief.started(home, row["id"], turn)
            if ((state != "unknown" or turn) and
                    (not prompt or (turn and not preview and state in ("running", "completed", "stale")))):
                user, reply, phase = brief.indexed(home, row["id"], turn, not preview)
                prompt = prompt or user
                if not preview:
                    preview, role = reply, phase
        flag, quote = brief.signal(preview)
        extras = references.after_preview(preview, row.get("cwd", ""), PREVIEW_LIMIT)
        visible_prompt = brief.request_text(prompt, 501)
        summary = dict(updated=int(after.st_mtime), status=state, turn_id=turn, **timing,
                   preview=preview[:PREVIEW_LIMIT], reply_kind=role,
                   extra_refs=extras, more=len(preview) > PREVIEW_LIMIT,
                   prompt_cut=len(visible_prompt) > 500,
                   prompt=visible_prompt[:500], flag=flag, quote=quote)
        row.update(summary)
        if cache is not None and "log_end" in row and state != "unknown":
            # An incomplete history index can catch up independently of the log.
            seconds = 300 if prompt and preview else 30
            summary["log_end"] = row["log_end"]
            summary["extra_refs"] = [ref.copy() for ref in extras]
            cache[row["id"]] = (stamp, time.monotonic() + seconds, summary)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        # Logs can rotate, be in the middle of a write, or change schema.
        pass
    return row


def changed_ends(owner, offsets, *, context=None):
    """Cheap live check. Validate ownership, then inspect only size and the newline."""
    if not offsets:
        return {}
    home = _home()
    changed = {}
    for row in _inventory(home, owner, selected=offsets, reply_context=context is not None):
        tid = row["id"]
        if tid not in offsets:
            continue
        try:
            with owned_log(home, row, row["_path"], after=offsets[tid]) as stream:
                if stream is None:
                    continue
                size = os.fstat(stream.fileno()).st_size
                if size <= offsets[tid] or size <= stream.tell():
                    continue  # Let the normal scan handle rotation and replacement.
                stream.seek(size - 1)
                if stream.read(1) == b"\n":
                    changed[tid] = size
                    if context is not None:
                        context[tid] = {k: row[k] for k in ("cwd", "reasoning_effort")}
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            continue
    return changed


def poll_threads(owner, selected, cache):
    """Take a single account-scoped inventory for one background scan."""
    home = _home()
    catalog = _inventory(home, owner)
    tracked = set(selected)
    samples = {}
    for meta in catalog:
        tid = meta["id"]
        if tid in tracked:
            samples[tid] = _observe(home, meta.copy(), cache)
        meta.pop("_path")
    for tid in cache.keys() - samples.keys():
        del cache[tid]
    return catalog, samples


def inspect_thread(thread_id, owner=None):
    """Return a safe snapshot or raise KeyError if the target is no longer visible."""
    home = _home()
    rows = _inventory(home, owner, thread_id)
    if not rows:
        raise KeyError("对话不存在、已归档或不属于当前账户")
    return _observe(home, rows[0])


def inspect_threads(owner=None):
    """Scan local user threads once, sorted by actual rollout modification time."""
    home = _home()
    rows = [_observe(home, row) for row in _inventory(home, owner)]
    return sorted(rows, key=lambda r: r["updated"], reverse=True)
