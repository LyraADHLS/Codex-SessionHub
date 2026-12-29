"""Validate per-profile functional and conversation shortcuts before registration."""

import re
from time import monotonic

DEFAULTS = {
    "summon": "",
    "board": "Alt+1",
    "focus": "Alt+2",
    "news": "Alt+3",
    "results": "Alt+4",
    "layout": "Alt+L",
    "search": "Ctrl+F",
    "refresh": "Alt+R",
    "keys": "Alt+K",
}
_MOD = {"Ctrl": 2, "Alt": 1, "Shift": 4}
_RESERVED = {
    "Ctrl+A", "Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+Z", "Ctrl+Y", "Ctrl+S",
    "Ctrl+N", "Ctrl+O", "Ctrl+P", "Ctrl+R", "Ctrl+T", "Ctrl+W", "Ctrl+L",
    "Ctrl+Shift+N", "Ctrl+Shift+T", "Ctrl+Shift+W", "Ctrl+Shift+I",
    "Ctrl+Shift+J", "Ctrl+Shift+C", "Ctrl+Shift+R", "Alt+F4", "Alt+Enter",
}


def _check(value, used, global_key=False):
    if not isinstance(value, str) or not re.fullmatch(
            r"(?:Ctrl\+)?(?:Alt\+)?(?:Shift\+)?(?:[A-Z0-9]|F(?:[1-9]|10|11)|Enter)", value):
        raise ValueError("请使用修饰键加字母、数字、F1 至 F11 或 Enter。")
    *mods, key = value.split("+")
    if not ("Ctrl" in mods or "Alt" in mods) or value in _RESERVED:
        raise ValueError("请使用包含 Ctrl 或 Alt 且不与常用系统操作冲突的组合。")
    if global_key and (len(mods) < 2 or key == "Enter"):
        raise ValueError("全局键需要两个修饰键加字母、数字或功能键，如 Ctrl + Alt + 1。")
    if value in used:
        raise ValueError(f"{value} 已被另一个对话或功能使用。")
    used.add(value)


def validate(mapping):
    if not isinstance(mapping, dict) or mapping.keys() != DEFAULTS.keys():
        raise ValueError("快捷键设置不完整，请重新打开窗口。")
    used = set()
    for action, value in mapping.items():
        if value != "":
            _check(value, used, action == "summon")
    return dict(mapping)


def validate_threads(mapping, shortcuts):
    if not isinstance(mapping, dict):
        raise ValueError("请重新设置对话快捷键。")
    used = set(shortcuts.values())
    result = {}
    for tid, item in mapping.items():
        if (not isinstance(tid, str) or not re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", tid)
                or not isinstance(item, dict) or item.keys() != {"combo", "mode"}
                or item["mode"] not in ("codex", "board")):
            raise ValueError("对话或打开方式不正确，请重新选择。")
        _check(item["combo"], used, item["mode"] == "codex")
        result[tid] = dict(item)
    return result


def routes(owner, shortcuts, bindings, catalog):
    """Only Windows shortcuts are registered. Archived targets remain dormant."""
    result = {}
    if shortcuts["summon"]:
        result[shortcuts["summon"]] = (owner, "")
    for tid, item in bindings.items():
        if tid in catalog and item["mode"] == "codex":
            result[item["combo"]] = (owner, tid)
    return result


def windows_pair(value):
    if not value:
        return 0, 0
    *mods, key = value.split("+")
    return (sum(_MOD[k] for k in mods),
            ord(key) if len(key) == 1 else 0x6F + int(key[1:]))


class Bindings:
    """One profile's global routes. The engine lock serializes these operations."""

    def __init__(self, register):
        self.register = register or (lambda routes: next(iter(routes), ""))
        self.active = {}
        self.wanted = {}
        self.warning = ""
        self.listening = ""
        self.captured = ""
        self.until = 0

    def sync(self, routes, *, strict=False):
        if not strict and routes == self.wanted:
            return
        pending = dict(routes)
        blocked = []
        while bad := self.register(pending):
            if strict:
                raise ValueError(f"{bad} 已被其他程序占用，请换一个组合。原设置保留。")
            # A conflict at startup should not disable unrelated shortcuts.
            blocked.append(bad)
            del pending[bad]
        self.wanted, self.active = routes, pending
        self.warning = ("全局键 " + "、".join(blocked) + " 已被占用，请重新设置。"
                        if blocked else "")
        self.listening = self.captured = ""

    def listen(self, ticket, stop):
        """Redirect only Codex SessionHub's own registered WM_HOTKEYs while editing a field."""
        now = monotonic()
        if stop:
            if self.listening == ticket:
                self.listening = self.captured = ""
            return ""
        if self.listening != ticket or now >= self.until:
            self.captured = ""
        self.listening, self.until = ticket, now + 1.5
        value, self.captured = self.captured, ""
        return value

    def accept(self, combo, owner, tid):
        if self.active.get(combo) != (owner, tid):
            return False
        if self.listening and monotonic() < self.until:
            self.captured = self.captured or combo
            return False
        return True
