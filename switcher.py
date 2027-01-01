"""Small, immutable view for the always-on-top conversation switcher."""
from dataclasses import dataclass
import time

import activity
import localization

FACES = ("Noto Sans SC", "MiSans", "Microsoft YaHei UI")
MIN_FONT, MAX_FONT = 14, 20
DEFAULTS = dict(enabled=True, compact=True, position=None, chatSize=None, font=FACES[0], fontSize=16)
WIDTH, HEADER, ROW, FOOTER = 316, 50, 43, 44
QUOTA_HEIGHT = 56
SETTINGS_WIDTH = 248
COMPACT = (44, 44)
MAX_ROWS = 6
NEXT_HEIGHT = 31
OPTIONS = (("enabled", "任务提醒"), ("progress", "实时进度提醒"),
           ("preview", "显示消息摘要"), ("sound", "播放提示音"),
           ("updates", "提问与异常"), ("quiet", "只亮灯"),
           ("links", "蓝色链接提醒"), ("stages", "持续模式阶段回复"))
OPTIONS_TOP, OPTION_HEIGHT = 53, 36
EXTRAS_TOP, EXTRAS_GAP = OPTIONS_TOP + (len(OPTIONS) - 2) * OPTION_HEIGHT, 23
LANGUAGE_TOP = OPTIONS_TOP + len(OPTIONS) * OPTION_HEIGHT + EXTRAS_GAP
LANGUAGE_BUTTONS = (("auto", 14, 65), ("zh-CN", 81, 84), ("en", 167, 67))
TYPE_TOP = LANGUAGE_TOP + 48
OPTIONS_END = TYPE_TOP + 72
QUIET_LABELS = {"auto": "全屏时", "always": "始终", "never": "关闭"}
CHAT_MIN = (356, 360)
CHAT_DEFAULT = (540, 588)
PAGES = {"orb": COMPACT, "alert": (284, 70), "chat": CHAT_DEFAULT,
         "settings": (SETTINGS_WIDTH, OPTIONS_END + 103), "exit": (SETTINGS_WIDTH, 174)}


def preferences(values):
    if not isinstance(values, dict):
        return DEFAULTS.copy()
    result = DEFAULTS.copy()
    if type(values.get("compact")) is bool:
        result["compact"] = values["compact"]
    if values.get("font") in FACES:
        result["font"] = values["font"]
    point = values.get("fontSize")
    if type(point) is int and MIN_FONT <= point <= MAX_FONT:
        result["fontSize"] = point
    pos = values.get("position")
    if (isinstance(pos, (list, tuple)) and len(pos) == 2
            and all(type(x) is int and abs(x) < 1000000 for x in pos)):
        result["position"] = list(pos)
    size = values.get("chatSize")
    if (isinstance(size, (list, tuple)) and len(size) == 2
            and all(type(x) is int and lo <= x <= 16384 for x, lo in zip(size, CHAT_MIN))):
        result["chatSize"] = list(size)
    return result


@dataclass(frozen=True)
class Item:
    tid: str
    title: str
    model: str
    combo: str
    status: str
    completed: int
    context: str = ""
    activity: str = ""
    since: int = 0


def elapsed_text(start, waiting, tr, now):
    """Minute precision, shared by the open session list and the local dashboard."""
    if not start or start > now:
        return ""
    minutes = (now - start) // 60
    if not minutes:
        return tr("刚刚") if waiting else tr("刚开始")
    if minutes < 60:
        return tr("等待 {n} 分钟", n=minutes) if waiting else tr("运行 {n} 分钟", n=minutes)
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return tr("{h} 小时 {m} 分", h=hours, m=minutes)
    return tr("{d} 天 {h} 小时", d=hours // 24, h=hours % 24)


def state_start(row):
    if row.get("activity") in activity.REQUESTS or row.get("status") == "running":
        return row.get("state_since", 0)
    return 0


@dataclass(frozen=True)
class View:
    owner: str = ""
    enabled: bool = False
    compact: bool = False
    position: tuple = ()
    items: tuple = ()
    problem: bool = False
    counts: tuple = ()
    options: tuple = ()
    chat_size: tuple = ()
    total: int = 0
    waiting: bool = False
    language: localization.Language = localization.DEFAULT
    font: str = FACES[0]
    font_size: int = 16

    @property
    def completed(self):
        """Completions remaining after reads in Codex or the floating conversation."""
        return self.counts[0] if self.counts else sum(item.completed for item in self.items)

    @property
    def running(self):
        return self.counts[1] if self.counts else sum(
            item.status == "running" and item.activity not in activity.REQUESTS for item in self.items)


def project(identity, profile, catalog, rows, problem="", language=localization.DEFAULT):
    """Keep message bodies, paths, rule text and authentication data out of the panel."""
    if not identity:
        return View(enabled=True, compact=True, problem=bool(problem), language=language)
    owner = identity["id"]
    prefs = profile["floating"]
    chat_size = tuple(prefs.get("chatSize") or ())
    reading = dict(font=prefs.get("font", FACES[0]), font_size=prefs.get("fontSize", 16))
    cfg = profile.get("notifications", {})
    options = (cfg.get("enabled", True), cfg.get("mode", "B") == "A",
               cfg.get("preview", False), profile.get("sound", True),
               cfg.get("updates", True), cfg.get("quiet", "auto"),
               cfg.get("links", False), cfg.get("stages", False))
    total = sum(int(row.get("completed", 0)) for row in rows.values())
    waiting = any(row.get("activity") in activity.REQUESTS for row in rows.values())
    if prefs["compact"]:
        # The orb has no conversation targets. Neither sorting the catalog nor
        # publishing its names is necessary until someone opens the list.
        completed = sum(int(row.get("signals", row.get("completed", 0))) for row in rows.values())
        running = sum(row.get("status") == "running" and row.get("activity") not in activity.REQUESTS
                      for row in rows.values())
        return View(owner, True, True, tuple(prefs["position"] or ()),
                    problem=bool(problem), counts=(completed, running), options=options,
                    chat_size=chat_size, total=total, waiting=waiting, language=language, **reading)
    # Dashboard order is stable while replies stream in. Untracked chats stay
    # reachable without adding them to the dashboard or inspecting their logs.
    order = [tid for tid in profile["ids"] if tid in catalog]
    extra = catalog.keys() - set(order)
    order.extend(sorted(extra, key=lambda tid: (catalog[tid]["title"].casefold(), tid)))
    titles = {}
    for tid in order:
        name = catalog[tid]["title"]
        titles[name] = titles.get(name, 0) + 1
    items = []
    for tid in order:
        meta, row = catalog[tid], rows.get(tid, {})
        name = meta["title"]
        if titles[name] > 1:
            name = tid[-6:] + " · " + name
        model = (row.get("model") or meta.get("model") or "")
        model = model.replace("gpt-", "GPT-").replace("-astra", " Astra")
        binding = profile["threadKeys"].get(tid, {})
        combo = binding.get("combo", "") if binding.get("mode") == "codex" else ""
        status = row.get("status", "unknown") if tid in rows else "untracked"
        if row.get("flag") and status not in ("aborted", "error", "running"):
            status = "attention"
        items.append(Item(tid, name, model, combo, status, int(row.get("signals", row.get("completed", 0))),
                          row.get("context", ""), row.get("activity", ""), state_start(row)))
    return View(owner, True, prefs["compact"], tuple(prefs["position"] or ()),
                tuple(items), bool(problem), options=options, chat_size=chat_size, total=total,
                waiting=waiting, language=language, **reading)


def fit_chat(size, work, scale):
    """Fit the current screen without shrinking text or overwriting a saved size."""
    space = ((work[2] - work[0]) / scale, (work[3] - work[1]) / scale)
    return tuple(max(lo, min(int(limit), wanted)) for lo, limit, wanted in
                 zip(CHAT_MIN, space, size or CHAT_DEFAULT))


def resize_edge(width, height, x, y):
    if not (0 <= x < width and 0 <= y < height):
        return ""
    dx, dy = min(x, width - x), min(y, height - y)
    if dx <= 16 and dy <= 16:
        return ("n" if y < height / 2 else "s") + ("w" if x < width / 2 else "e")
    if dx <= 6:
        return "w" if x < width / 2 else "e"
    if dy <= 5:
        return "n" if y < height / 2 else "s"
    return ""


@dataclass(frozen=True)
class ChatResize:
    """Pointer and frame use screen pixels. Only the preference is in logical pixels."""
    edge: str
    start: tuple
    xy: tuple
    size: tuple
    scale: float
    work: tuple

    def at(self, point):
        origin, logical = [], []
        for axis, (low, high) in enumerate((("w", "e"), ("n", "s"))):
            x, length = self.xy[axis], self.size[axis]
            delta = point[axis] - self.start[axis]
            if low in self.edge:
                wanted, limit = length - delta, x + length - self.work[axis]
            elif high in self.edge:
                wanted, limit = length + delta, self.work[axis + 2] - x
            else:
                wanted = limit = length
            value = max(CHAT_MIN[axis], min(16384, round(wanted / self.scale),
                                            round(limit / self.scale)))
            if round(value * self.scale) > limit and value > CHAT_MIN[axis]:
                value -= 1
            logical.append(value)
            origin.append(x + length - round(value * self.scale) if low in self.edge else x)
        return tuple(origin), tuple(logical)


def place(work, size, position=(), snap=0):
    """Keep the entire surface inside the nearest monitor's usable work area."""
    left, top, right, bottom = work
    width, height = size
    xmax, ymax = max(left, right - width), max(top, bottom - height)
    x, y = position or (xmax - 20, (top + ymax) // 2)
    x, y = max(left, min(xmax, x)), max(top, min(ymax, y))
    if x - left <= snap:
        x = left
    elif xmax - x <= snap:
        x = xmax
    if y - top <= snap:
        y = top
    elif ymax - y <= snap:
        y = ymax
    return x, y


def anchor(work, xy, size):
    """Store the corner nearest the screen edge so expansion grows inward."""
    x, y = xy
    w, h = size
    return [x if 2 * x + w <= work[0] + work[2] else x + w - 1,
            y if 2 * y + h <= work[1] + work[3] else y + h - 1]


def anchored(work, size, position):
    if not position:
        return ()
    x, y = position
    w, h = size
    return (x if 2 * x <= work[0] + work[2] else x - w + 1,
            y if 2 * y <= work[1] + work[3] else y - h + 1)


class Layout:
    """Drawing and hit testing share logical pixels and one immutable page."""

    def __init__(self, view, page=0, available=1024, mode=None, chat_size=(), upcoming=None,
                 question=False, show_quota=False):
        self.view = view
        self.mode = mode or ("orb" if view.compact else "list")
        # Reserve the same space during loading and for one or two windows.
        self.quota_height = (QUOTA_HEIGHT if show_quota and self.mode == "list" and view.owner
                             and available >= HEADER + FOOTER + ROW + QUOTA_HEIGHT else 0)
        self.limit = max(1, min(MAX_ROWS, (available - HEADER - FOOTER - self.quota_height) // ROW))
        self.pages = max(1, (len(view.items) + self.limit - 1) // self.limit)
        self.page = min(max(page, 0), self.pages - 1)
        start = self.page * self.limit
        self.items = view.items[start:start + self.limit] if self.mode == "list" else ()
        self.elapsed, self.next_tick = (), 0
        if self.items and not view.problem:
            now = int(time.time())
            self.elapsed = tuple(elapsed_text(item.since, bool(item.activity), view.language, now)
                                 for item in self.items)
            self.next_tick = min((now + 60 - (now - item.since) % 60 for item in self.items
                                  if item.since), default=0)
        n = max(1, min(self.limit, len(view.items)))
        self.width, self.height = PAGES.get(self.mode, (WIDTH, HEADER + n * ROW + FOOTER))
        self.height += self.quota_height
        self.upcoming = upcoming if self.mode == "alert" else None
        self.question = self.mode == "alert" and question
        if self.question:
            self.height += 22  # Two readable lines, same width as the normal card.
        self.card_height = self.height
        if self.upcoming:
            self.height += NEXT_HEIGHT
        if self.mode == "chat":
            self.width, self.height = chat_size or view.chat_size or CHAT_DEFAULT

    def hit(self, x, y):
        if not (0 <= x < self.width and 0 <= y < self.height):
            return ""
        if self.mode == "orb":
            return "expand"
        if self.mode == "alert":
            if self.upcoming and y >= self.card_height:
                return "nextAlert"
            if x >= self.width - 35 and y < 38:
                return "collapse"
            return "read"
        if self.mode in ("settings", "exit"):
            if y < HEADER:
                if x >= self.width - 40:
                    return "collapse"
                return "back" if x < 42 else "drag"
            if self.mode == "exit":
                if 122 <= y < 158:
                    if 14 <= x < 114:
                        return "back"
                    if 126 <= x < self.width - 14:
                        return "quit"
                return ""
            if LANGUAGE_TOP + 7 <= y < LANGUAGE_TOP + 40:
                for mode, left, width in LANGUAGE_BUTTONS:
                    if left <= x < left + width:
                        return "language:" + mode
            if OPTIONS_TOP <= y < LANGUAGE_TOP and self.view.owner:
                if EXTRAS_TOP <= y < EXTRAS_TOP + EXTRAS_GAP:
                    return ""
                if y >= EXTRAS_TOP:
                    y -= EXTRAS_GAP
                index = int((y - OPTIONS_TOP) // OPTION_HEIGHT)
                if index and self.view.options and not self.view.options[0]:
                    return ""
                return OPTIONS[index][0]
            if TYPE_TOP <= y < OPTIONS_END and self.view.owner:
                if y < TYPE_TOP + 36:
                    return "font"
                if 123 <= x < 159:
                    return "smaller"
                if 198 <= x < 234:
                    return "bigger"
                return ""
            if (179 <= x < self.width - 10 and OPTIONS_END + 5 <= y < OPTIONS_END + 39 and self.view.owner
                    and (self.view.total or self.view.completed)):
                return "clearCount"
            return "exit" if 14 <= x < self.width - 14 and OPTIONS_END + 53 <= y < OPTIONS_END + 89 else ""
        if self.mode == "chat":
            return ""  # The reply controls share their own paint and hit geometry.
        if y < HEADER:
            if 7 <= y < 41 and WIDTH - 68 <= x < WIDTH - 36:
                return "settings"
            if 7 <= y < 41 and WIDTH - 36 <= x < WIDTH - 4:
                return "collapse"
            return "drag"
        if y >= self.height - FOOTER:
            if x < 104:
                return "board"
            if self.pages > 1:
                if WIDTH - 110 <= x < WIDTH - 78 and self.page:
                    return "prev"
                if WIDTH - 36 <= x < WIDTH - 4 and self.page < self.pages - 1:
                    return "next"
            return ""
        if y >= self.height - FOOTER - self.quota_height:
            return ""
        i = int((y - HEADER) // ROW)
        if i >= len(self.items):
            return ""
        item = self.items[i]
        if item.activity in activity.REQUESTS and WIDTH - 112 <= x < WIDTH - 6:
            return "request:" + item.tid
        return item.tid
