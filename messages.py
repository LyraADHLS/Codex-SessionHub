"""Shared extraction of human-visible events for both previews and history."""
from datetime import datetime
import time

STARTS = ("task_started", "turn_started")
ENDS = ("task_complete", "turn_complete")
STOPPED = ("task_aborted", "turn_aborted", "turn_failed", "task_failed",
           "turn_cancelled", "task_cancelled", "turn_canceled", "task_canceled")


def identifier(value):
    return value.strip() if isinstance(value, str) else ""


def event_time(value):
    """Accept an explicit Unix time or a clock with a timezone. Never infer from file age."""
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            value = parsed.timestamp() if parsed.tzinfo else 0
        except (ValueError, OSError, OverflowError):
            return 0
    if type(value) not in (float, int):
        return 0
    if 10**12 <= value < 10**13:
        value /= 1000
    return int(value) if 946684800 <= value <= time.time() + 5 else 0


def child_event(payload, turn):
    """A delegated turn cannot finish its parent task."""
    attribution = payload.get("turn_attribution")
    if not isinstance(attribution, dict):
        attribution = {}
    roots = (payload.get("root_turn_id"), attribution.get("root_turn_id"))
    parent = payload.get("parent_turn_id") or attribution.get("parent_turn_id")
    return bool(identifier(parent) or any(identifier(r) and identifier(r) != turn for r in roots))


def terminal_status(payload):
    """Use the same outcome for the task list, notification and signal."""
    kind = payload.get("type")
    status = payload.get("status")
    if payload.get("will_retry") or status in ("running", "pending", "inProgress", "retrying"):
        return "running"
    if kind in ("task_failed", "turn_failed", "error"):
        return "error"
    if kind in STOPPED or status in ("aborted", "interrupted", "cancelled", "canceled"):
        return "aborted"
    if payload.get("error") or payload.get("success") is False or status in ("error", "failed"):
        return "error"
    if (kind in ENDS and identifier(payload.get("turn_id"))
            and status in (None, "completed", "success", "succeeded")):
        return "completed"
    return "unknown"


def message_text(item):
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type", "")
        if kind in ("Text", "text", "input_text", "output_text", ""):
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
        elif kind in ("image", "local_image", "input_image", "localImage", "Image"):
            parts.append("〔图片附件〕")
        elif kind in ("file", "input_file"):
            parts.append("〔文件附件〕")
    return "\n".join(parts)


def visible(payload):
    kind = payload.get("type")
    if kind == "item_completed":
        item = payload.get("item")
        if not isinstance(item, dict):
            return
        k = item.get("type")
        if k in ("UserMessage", "user_message"):
            return "user", message_text(item), item.get("id")
        if k in ("AgentMessage", "agent_message"):
            phase = item.get("phase")
            if phase in (None, "final_answer", "final", "commentary"):
                return ("progress" if phase == "commentary" else "assistant",
                        message_text(item), item.get("id"))
    elif kind == "user_message":
        text = payload.get("message")
        if isinstance(text, str):
            if payload.get("images") or payload.get("local_images"):
                text += ("\n" if text else "") + "〔图片附件〕"
            return "user", text, payload.get("id")
    elif kind == "agent_message" and payload.get("phase") in (
            None, "final", "final_answer", "commentary"):
        return ("progress" if payload.get("phase") == "commentary" else "assistant",
                payload.get("message"), payload.get("id"))
    elif kind in ("task_complete", "turn_complete"):
        return "assistant", payload.get("last_agent_message"), None
