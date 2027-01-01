"""Local profile, account-scoped conversation monitor and manual replies."""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import account
import activity
import history
import keymap
import localization
import notices
import pictures
import receipts
import references
import rounds
import switcher
import threads
import typography


SIGNAL_INTERVAL = 2.0


class Invalid(RuntimeError):
    pass


def require(condition, message="输入无效，请刷新后重试"):
    if not condition:
        raise Invalid(message)


def prompt(value):
    require(isinstance(value, str) and value.strip() and "\0" not in value
            and len(value) <= 6000, "请输入回复或添加图片。")
    value.encode("utf-8")
    return value


def context_key(row):
    """Only visible context matters. Background tool writes must not block a reply."""
    fields = ("id", "title", "turn_id", "status", "prompt", "preview", "reply_kind",
              "quote", "model", "reasoning_effort", "model_provider", "cwd",
              "more", "prompt_cut")
    links = [(r["label"], r["target"]) for r in row.get("extra_refs", [])]
    return hashlib.sha256(json.dumps(([row.get(k) for k in fields], links)).encode()).hexdigest()


def pending(owner_ids):
    """Only read queue identifiers. Content is not needed for the dashboard."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    try:
        files = [(int(m[1]), p) for p in home.glob("queue_*.sqlite")
                 if (m := re.fullmatch(r"queue_(\d+)\.sqlite", p.name))]
        if not files:
            return None
        with closing(sqlite3.connect(max(files)[1].as_uri() + "?mode=ro",
                                     uri=True, timeout=1)) as conn:
            rows = conn.execute("SELECT thread_id, id FROM queued_items")
            out = {i: [] for i in owner_ids}
            for target, item in rows:
                if target in out:
                    out[target].append(item)
            return out
    except (sqlite3.Error, OSError):
        return None


def enqueue(rpc, tid, body, images):
    """One submission so a picture and its caption cannot land in different turns."""
    items = [{"type": "text", "text": body}] if body else []
    items.extend({"type": "image", "url": url} for url in images)
    item = rpc("thread/queue/add", {"threadId": tid, "clientUserMessageId": str(uuid.uuid4()),
                                   "input": items})
    key = item["queuedSubmission"]["id"]
    require(isinstance(key, str) and key)
    return key, "已入队"


class Engine:
    def __init__(self, folder, register=None, float_changed=None, notify=None, fullscreen=None):
        self.inbox = notices.Inbox(notify, fullscreen)
        self.language = localization.Language.read(folder)
        self.floating_view = switcher.View(enabled=True, compact=True, language=self.language)
        self.float_changed = float_changed
        self.folder = Path(folder)
        self.links = references.LinkPass()
        self.keys = keymap.Bindings(register)
        self.key_error = ""
        self.lock = threading.RLock()
        self.operation = threading.Lock()
        self.history_lock = threading.Lock()
        self.stop = threading.Event()
        self.identity = None
        self.error = "正在核对本机 Codex 账号…"
        self.profile = None
        self.rows = {}
        self.catalog = {}
        self.checked = self.synced = 0
        self.problem = ""
        self.revision = 0
        self.queue = None
        self.last_sent = {}
        self.seen = set()
        self.poll_cache = {}
        self.launched_at = time.time()

    def save(self):
        path = self.folder / (self.identity["id"] + ".json")
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        # Always restart at the orb. Keep the anchor and reading size per workspace.
        data = dict(self.profile, floating=dict(self.profile["floating"], compact=True))
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        self.publish_floating()

    def publish_floating(self):
        # The tray reads only this immutable value. It must never take the
        # engine lock while an HWND registration is pending on its thread.
        view = switcher.project(self.identity, self.profile, self.catalog, self.rows,
                                self.problem if self.identity else self.error, self.language)
        if view != self.floating_view:
            self.floating_view = view
            if self.float_changed:
                self.float_changed()

    def set_language(self, mode):
        """Local UI setting, independent of login, notification rules and conversation revisions."""
        with self.lock:
            require(not self.stop.is_set() and mode in localization.MODES, "请选择界面语言。")
            selected = localization.Language.resolve(mode)
            if selected != self.language:
                try:
                    selected.save(self.folder)
                except OSError:
                    raise Invalid("无法保存语言设置，原设置已保留。") from None
                self.language = selected
                self.publish_floating()
            return self.language.info()

    def set_floating(self, owner, **changes):
        with self.lock:
            require(self.identity and self.identity["id"] == owner and not self.stop.is_set(),
                    "当前账号已变化，请重新打开悬浮窗。")
            previous = self.profile["floating"]
            proposed = dict(previous, **changes)
            require(proposed.keys() == switcher.DEFAULTS.keys()
                    and all(type(proposed[k]) is bool for k in ("enabled", "compact"))
                    and type(proposed["fontSize"]) is int and isinstance(proposed["font"], str)
                    and proposed == switcher.preferences(proposed), "悬浮窗设置无效。")
            if proposed == previous:
                return
            self.profile["floating"] = switcher.preferences(proposed)
            if all(previous[key] == proposed[key] for key in ("position", "chatSize", "font", "fontSize")):
                self.publish_floating()
                return
            try:
                self.save()
            except OSError:
                self.profile["floating"] = previous
                raise Invalid("无法保存悬浮窗设置，请检查本机配置目录。") from None

    def orb_option(self, owner, key, value):
        """Change one option, preserving the other notification and per-chat choices."""
        with self.lock:
            require(self.identity and self.identity["id"] == owner and not self.stop.is_set(),
                    "当前账号已变化，请重新打开设置。")
            require((key in ("enabled", "progress", "preview", "sound", "updates", "links", "stages")
                     and type(value) is bool)
                    or (key == "quiet" and value in notices.QUIET_MODES))
            prefs = self.profile
            cfg = dict(prefs["notifications"])
            if key == "progress":
                cfg["mode"] = "A" if value else "B"
            elif key != "sound":
                cfg[key] = value
            self.configure("notifications", dict(notifications=cfg,
                           sound=value if key == "sound" else prefs["sound"]))

    def clear_completed(self, owner):
        """Clear only this run's signals. Keep the observed boundaries and task IDs."""
        with self.lock:
            require(self.identity and self.identity["id"] == owner and not self.stop.is_set())
            for cursor in self.inbox.cursors.values():
                cursor.completed = 0
                cursor.signals.clear()
            for row in self.rows.values():
                row["completed"] = row["signals"] = 0
            if self.inbox.post:
                self.inbox.post("countsCleared", (owner, None))
            self.publish_floating()

    def attach(self, who):
        if not self.identity or self.identity["id"] != who["id"]:
            self.rows, self.catalog, self.queue = {}, {}, None
            self.poll_cache.clear()
            path = self.folder / (who["id"] + ".json")
            p = dict(ids=[], seconds=15, sound=True, dense=True)
            if path.exists():
                p.update(json.loads(path.read_text(encoding="utf-8")))
            # Retire only SessionHub's local read markers. Never modify a Codex log.
            for retired in ("viewed", "countSince", "readRanges"):
                p.pop(retired, None)
            p["floating"] = switcher.preferences(p.get("floating"))
            p["floating"]["compact"] = True
            p["notifications"] = notices.settings(p.get("notifications"))
            start = self.launched_at if self.launched_at is not None else time.time()
            self.inbox.reset(who["id"], {tid: start for tid in p["ids"]})
            self.launched_at = None
            try:
                mapped = dict(keymap.DEFAULTS, **p.get("shortcuts", {}))
                mapped.pop("review", None)  # Never reinterpret an old confirmation key as send.
                p["shortcuts"] = keymap.validate(mapped)
            except (ValueError, TypeError):
                p["shortcuts"] = keymap.DEFAULTS.copy()
            try:
                p["threadKeys"] = keymap.validate_threads(p.get("threadKeys", {}), p["shortcuts"])
            except ValueError:
                p["threadKeys"] = {}
            self.keys.sync({})
            self.key_error = ""
            self.keys.sync(keymap.routes(who["id"], p["shortcuts"], p["threadKeys"], {}))
            self.links = references.LinkPass()
            self.profile, self.identity = p, who
            # Preserve old profile data for rollback. No rule executor exists in this version.
            for rule in p.get("rules", []):
                if isinstance(rule, dict) and rule.get("active"):
                    rule.update(active=False, reason="重新连接后已暂停")
            self.save()
            self.synced = 0
            self.revision += 1
        self.identity, self.checked, self.error = who, time.time(), ""

    def disconnect(self, reason):
        self.keys.sync({})
        self.key_error = ""
        self.links = references.LinkPass()
        self.identity = self.profile = None
        self.inbox.reset()
        self.catalog, self.rows, self.queue = {}, {}, None
        self.poll_cache.clear()
        self.error = reason
        self.publish_floating()
        self.revision += 1

    def verify(self, periodic=False):
        try:
            who = (account.get_account(active=self.identity) if periodic and self.identity
                   else account.get_account())
            with self.lock:
                self.attach(who)
        except Exception as exc:
            with self.lock:
                self.disconnect(str(exc) if isinstance(exc, account.AccountError)
                                else "本机配置无法读取，请检查数据目录")

    def scan(self, only=None, *, periodic=False):
        owner = self.identity["id"]
        if periodic:
            meta, samples = threads.poll_threads(owner, self.profile["ids"], self.poll_cache)
        else:
            # User actions and context checks always use fresh observations.
            if only is None:
                self.poll_cache.clear()
            else:
                for tid in only:
                    self.poll_cache.pop(tid, None)
            meta = threads.list_threads(owner)
        self.catalog = {r["id"]: {k: r[k] for k in ("id", "title", "updated", "model",
                        "model_provider", "reasoning_effort", "cwd") if k in r}
                        for r in meta}
        self.keys.sync(keymap.routes(owner, self.profile["shortcuts"],
                                     self.profile["threadKeys"], self.catalog))
        previous = self.rows
        self.rows = {}
        keys = [i for i in self.profile["ids"] if i in self.catalog]
        self.queue = pending(keys)
        self.inbox.restrict(keys)
        boundaries = receipts.lookup(owner, keys)
        notified = False
        for i in keys:
            if only is not None and i not in only and i in previous:
                cached = previous[i]
                self.rows[i] = dict(cached, pending=(
                    len(self.queue[i]) if self.queue is not None else None))
                self.inbox.reconcile(self.rows[i], boundaries.get(i))
                continue
            row = samples[i] if periodic else threads.inspect_thread(i, owner)
            row.pop("owner", None)
            old = previous.get(i, {})
            end = row.pop("log_end", None)
            notified |= self.inbox.observe(row, end, self.profile["notifications"], boundaries.get(i))
            row["pending"] = len(self.queue[i]) if self.queue is not None else None
            row["context"] = context_key(row)
            if row.get("extra_refs"):
                self.links.authorize(row["extra_refs"], row, owner)
            for field in ("prompt", "preview", "quote"):
                key = field + "_refs"
                text = row.get(field) or ""
                if row["context"] == old.get("context") and key in old:
                    row[key] = old[key]
                else:
                    cut = (field == "preview" and row.get("more") or
                           field == "prompt" and row.get("prompt_cut") or
                           field == "quote" and text.endswith("…"))
                    row[key] = self.links.collect(text, row, owner, clipped=bool(cut))
            self.rows[i] = row
        self._sound(notified)
        if only is None:
            self.synced, self.problem = int(time.time()), ""
        self.publish_floating()

    def _sound(self, notified):
        if notified and self.profile["sound"]:
            try:
                import winsound
                winsound.MessageBeep()
            except (ImportError, RuntimeError):
                pass

    def check_signals(self):
        """Between board refreshes, advance the same cursors over new bytes only."""
        with self.operation, self.lock:
            if not self.identity or not self.rows or self.stop.is_set():
                return
            cursors = self.inbox.cursors
            offsets = {tid: cur.offset for tid, cur in cursors.items() if tid in self.rows}
            # A chat can switch to or from Persistent between board scans. Reuse
            # the live inventory instead of classifying a reply with stale settings.
            cfg = self.profile["notifications"]
            context = {} if cfg["enabled"] and (cfg["stages"] or cfg["links"]) else None
            changes = threads.changed_ends(self.identity["id"], offsets, context=context)
            watching = {tid for tid in offsets if cursors[tid].watching}
            boundaries = receipts.lookup(self.identity["id"], watching | changes.keys())
            # Confirm any delayed final answers against the same account and file
            # before release. No extra work for idle chats or a normal task end.
            refresh = [tid for tid in offsets if tid not in changes
                       and (reply := cursors[tid].pending_link) and time.monotonic() >= reply.due]
            notified, changed = False, False
            for tid in watching - changes.keys():
                changed |= bool(self.inbox.reconcile(self.rows[tid], boundaries.get(tid)))
            for tid, end in changes.items():
                sample = self.rows[tid].copy()
                if context is not None:
                    sample.update(context[tid])
                notified |= self.inbox.observe(sample, end, cfg, boundaries.get(tid))
                # The quick poll may be the only scan between a question and
                # its answer. Publish its clickable state in the same transaction.
                for field in ("completed", "signals", "activity", "state_since"):
                    self.rows[tid][field] = sample[field]
                if cursors[tid].offset == end and cursors[tid].lifecycle:
                    refresh.append(tid)
            self._sound(notified)
            if refresh:
                # Refresh lifecycle transitions and delayed links once. The
                # cursor consumes each pending reply before the next scan.
                self.scan(only=refresh)
            elif changed or changes:
                self.publish_floating()

    def snapshot(self):
        with self.lock:
            if not self.identity:
                return {"error": self.error}
            # Detach the response before releasing the lock.
            # Only the local account key is needed to reject stale browser actions.
            now = int(time.time())
            # Keep labels localizable when the dashboard language changes between polls.
            def label(key, **values):
                return [key, values]
            rows = [dict(row, elapsed=switcher.elapsed_text(switcher.state_start(row),
                         bool(row.get("activity")), label, now)) for row in self.rows.values()]
            data = dict(self.profile, account={"id": self.identity["id"]}, rows=rows,
                        catalog=list(self.catalog.values()), synced=self.synced,
                        problem=self.problem, rev=self.revision,
                        keyError=self.key_error or self.keys.warning,
                        defaultKeys=keymap.DEFAULTS)
            data["signalSeconds"] = int(SIGNAL_INTERVAL)
            data["recentNotices"] = [
                n.summary(self.profile["notifications"]["preview"]) for n in self.inbox.recent]
            for retired in ("rules", "templates", "events"):
                data.pop(retired, None)
            return json.loads(json.dumps(data))

    def transcript(self, data):
        """One explicit, read-only request. Do not put history in polling data."""
        tid, owner, after = data.get("tid"), data.get("owner"), data.get("after")
        before = data.get("before")
        require(after is None and (before is None or (type(before) is int and before > 0)),
                "阅读位置无效，请打开最近一轮。")

        def permitted():
            with self.lock:
                require(self.identity and owner == self.identity["id"]
                        and isinstance(tid, str) and tid in self.catalog
                        and not self.stop.is_set(), "对话不可用，请刷新并重新核验账号")

        permitted()
        with self.history_lock:
            permitted()
            try:
                # Local history can be much larger than the normal preview.
                # Neither account verification nor disk I/O holds the scheduler lock.
                who = account.get_account(active=self.identity)
                require(who["id"] == owner, "账号已切换，请在平台设置中重新核验")
                permitted()
                result = rounds.read_turn(tid, owner, before)
                result.pop("turn_id", None)  # Native view receipts stay out of the web API.
            except history.HistoryError as exc:
                raise Invalid(str(exc)) from None
            except account.AccountError:
                raise Invalid("暂时无法核验本机账号，请确认 Codex 已登录并重试") from None
            except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
                raise Invalid("本地对话暂不可读或无法确认归属，请在 Codex 内检查") from None
            permitted()
            with self.lock:
                source, links = self.catalog[tid], self.links
            for item in result["messages"]:
                if isinstance(item, dict) and item.get("text"):
                    refs = links.collect(item["text"], source, owner)
                    if refs:
                        item["refs"] = refs
                    if item.get("role") in ("assistant", "progress"):
                        blocks = typography.board(item["text"], refs)
                        if blocks:
                            item["blocks"] = blocks
            with self.lock:
                permitted()
                if tid in self.rows and "through" in result:
                    if ("covered" in result and not result.get("older")
                            and result["through"] > self.rows[tid].get("scanned", 0)):
                        self.scan(only=[tid])
                        permitted()
                        require(tid in self.rows, "对话已移除，请刷新。")
                    if "covered" in result:
                        result["context"] = self.rows[tid]["context"]
                        if not result.get("older") and self.rows[tid].get("scanned", 0) > result["through"]:
                            result["newer"] = True
            return result

    def notification_action(self, data):
        """A demonstration, history or clearing action can never submit a message."""
        with self.lock:
            owner = data.get("owner")
            require(self.identity and self.identity["id"] == owner and not self.stop.is_set(),
                    "账号已变化，请重新打开设置。")
            require(self.inbox.post, "此运行环境没有 Windows 提醒窗口。")
            op = data.get("operation")
            if op == "preview":
                try:
                    config = notices.settings(data.get("notifications"), strict=True)
                except ValueError as exc:
                    raise Invalid(str(exc)) from None
                if self.inbox.light_only(config):
                    config["lightOnly"] = True
                sample = notices.sample(owner, "B" if config.get("lightOnly") else config["mode"])
                self.inbox.post("show", (sample, config, False))
                return "已在悬浮球上显示示例，不会发送消息。"
            if op == "clear":
                self.inbox.recent.clear()
                self.inbox.post("dismiss", owner)
                return "已清空本次运行的通知。"
            require(op == "open")
            note = self.inbox.find(data.get("key"))
            require(note and note.tid in self.rows, "通知已过期，请刷新列表。")
            self.inbox.post("show", (note, self.profile["notifications"].copy(), True))
            return "已请求打开原会话。" if note.kind in activity.REQUESTS else "已在悬浮球里打开对话。"

    def open_request(self, owner, key):
        """Only an explicit click on a live question may navigate to its own thread."""
        with self.lock:
            note = self.inbox.find(key)
            require(note and note.owner == owner and note.kind in activity.REQUESTS
                    and note.tid in self.rows and self.rows[note.tid].get("activity") == note.kind,
                    "这条提醒已结束。")
            return self.switch_thread(owner, note.tid)

    def quick_view(self, note):
        """Read the latest public turn for the orb, never the full conversation."""
        owner, tid = note.owner, note.tid
        def permitted():
            require(self.identity and self.identity["id"] == owner
                    and not note.demo and tid in self.rows and not self.stop.is_set(),
                    "对话已变化，请返回列表检查。")

        with self.lock:
            permitted()
            active = self.identity
            cursor = self.inbox.cursors.get(tid)
            generation = cursor.generation if cursor else None
        try:
            require(account.get_account(active=active)["id"] == owner,
                    "账号已切换，请重新核验。")
            with self.history_lock:
                current = threads.inspect_thread(tid, owner)
                require(current.get("id") == tid, "无法确认目标会话。")
                end = current.get("log_end")
                require(end or current.get("status") != "unknown",
                        "暂时无法读取完整记录，请稍后刷新。")
                snapshot = rounds.read_turn(tid, owner) if end else None
        except (account.AccountError, OSError, sqlite3.Error, KeyError, history.HistoryError):
            raise Invalid("暂时无法核对这条对话，请刷新或打开原会话。") from None

        parts = []
        if snapshot:
            require(snapshot["through"] == end and not snapshot.get("newer"),
                    "对话刚有更新，请刷新。")
            labels = {"user": "你", "progress": "进度", "assistant": "Codex"}
            for item in snapshot["messages"]:
                if item["role"] in labels and item["text"].strip():
                    parts.append((labels[item["role"]] + "\n" + item["text"].strip(), False))
        has_reply = any(part.startswith("Codex\n") for part, _ in parts)
        if not parts:
            if current.get("prompt"):
                parts.append(("你\n" + current["prompt"], current.get("prompt_cut")))
            if current.get("preview"):
                parts.append(("Codex\n" + current["preview"], current.get("more")))
                has_reply = current.get("reply_kind") == "assistant"
        previous_result = (note.kind in notices.COMPLETIONS and note.turn_id
                           and note.turn_id != current.get("turn_id"))
        target = typography.focus_index(parts, note.text) if note.text and not previous_result else None
        if note.text and target is None:
            parts.insert(0, ("提醒 · " + note.kind + "\n" + note.text, note.text.endswith("…")))
            target = 0
        if not parts:
            parts.append(("暂无公开回复，可以在下方输入消息。", False))
        sections = []
        text, refs, clipped = references.orb_text(parts, current.get("cwd", ""), sections=sections,
                                                  translate=self.language)
        text, refs, styles = typography.orb(text, refs, sections)
        # Only the selected public reply goes in the initial viewport. Re-parse
        # its ranges so an identical link in the question cannot be activated.
        focus = target if target is not None else len(parts) - 1
        selected = parts[focus]
        reading = None
        if selected[0].startswith(("Codex\n", "进度\n", "提醒 · ")):
            marks = []
            body, links, _ = references.orb_text([selected], current.get("cwd", ""),
                                                  sections=marks, translate=self.language)
            reading = typography.orb(body, links, marks, standalone=True)
        with self.lock:
            permitted()
            self.links.authorize(refs, current, owner, native=True)
            if reading:
                self.links.authorize(reading[1], current, owner, native=True)
            view = dict(content=text, refs=refs, styles=styles, title=current["title"],
                        reading=reading, context=bool(reading and len(parts) > 1),
                        status=current.get("status", "unknown"), turn=note.turn_id or current.get("turn_id"),
                        model=current.get("model", ""), expected=context_key(current), rev=self.revision)
            # Fetching is not reading. Give the native reader one specific, already
            # signalled turn to acknowledge only after the content reaches the screen.
            turn = current.get("turn_id")
            if previous_result:
                turn = note.turn_id if note.text and reading and not clipped else None
            elif (current.get("status") != "completed" or not snapshot
                  or (note.kind not in notices.COMPLETIONS and
                      (focus != len(parts) - 1 or not selected[0].startswith("Codex\n")))
                  or (snapshot.get("turn_id") and snapshot["turn_id"] != turn)
                  or not (has_reply or (note.kind in notices.COMPLETIONS and note.text and not clipped))):
                turn = None
            cur = self.inbox.cursors.get(tid)
            if (turn and cur and cur.generation is generation and turn in cur.signals
                    and snapshot and not snapshot.get("partial") and not snapshot.get("skipped")):
                view["receipt"] = (generation, turn)
            return view

    def viewed_result(self, owner, tid, receipt):
        """An old window must not acknowledge a later turn or a reattached account."""
        with self.lock:
            generation, turn = receipt
            cur = self.inbox.cursors.get(tid)
            if (not self.identity or owner != self.identity["id"] or self.stop.is_set()
                    or tid not in self.rows or not cur or cur.generation is not generation
                    or turn not in cur.signals):
                return
            self.inbox.mark_read(self.rows[tid], {turn})
            self.publish_floating()

    def quick_follow(self, note, ref):
        """Open only a signed destination issued to this local conversation."""
        owner, tid = note.owner, note.tid
        kind, target = ref.get("kind"), ref.get("target")
        with self.lock:
            require(not note.demo and self.identity and self.identity["id"] == owner
                    and tid in self.rows and not self.stop.is_set(), "对话已变化，请刷新。")
            if kind == "web":
                try:
                    self.links.validate(owner, tid, target, ref.get("ticket"))
                except references.LinkError as exc:
                    raise Invalid(str(exc)) from None
                require(references.destination(target) == ("web", target), "网页地址无效。")
            else:
                require(kind == "file")
        if kind == "file":
            return self.follow(dict(what="open", owner=owner, tid=tid,
                                    target=target, ticket=ref.get("ticket")))
        try:
            os.startfile(target, "open")
            return "已请求在浏览器中打开"
        except OSError:
            raise Invalid("无法打开网页，请检查默认浏览器。") from None

    def quick_send(self, note, view, body, images=()):
        require(not note.demo, "示例通知不能发送消息。")
        result = self.transaction("send", {
            "owner": note.owner, "rev": view["rev"], "request": str(uuid.uuid4()),
            "ids": [note.tid], "expected": view["expected"], "body": body,
            "images": list(images)})
        require(len(result) == 1, "未确认入队，请查看 Codex 原会话。")
        return result[0]["result"]

    def capture_key(self, data):
        with self.lock:
            ticket = data.get("ticket")
            require(self.identity and self.identity["id"] == data.get("owner")
                    and isinstance(ticket, str) and re.fullmatch(r"[a-f0-9-]{36}", ticket),
                    "快捷键录入已结束，请重新打开设置。")
            return self.keys.listen(ticket, data.get("stop") is True)

    def hotkey(self, combo, owner, tid, summon):
        """A Windows shortcut has exactly two destinations. Neither submits text."""
        with self.lock:
            if (self.stop.is_set() or not self.identity or self.identity["id"] != owner
                    or not self.keys.accept(combo, owner, tid)):
                return
            if tid:
                try:
                    self.switch_thread(owner, tid)
                    self.key_error = ""
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    self.key_error = str(exc) if isinstance(exc, Invalid) else "对话暂时无法打开。"
                return
        summon()

    def switch_thread(self, owner, tid, *, floating=False):
        """Open a specific, still-visible account thread without starting a turn."""
        with self.lock:
            require(self.identity and self.identity["id"] == owner and tid in self.catalog
                    and not self.stop.is_set(), "对话已变化，请刷新。")
            if floating:
                require(self.floating_view.enabled
                        and any(item.tid == tid for item in self.floating_view.items),
                        "悬浮窗已关闭，请重新打开。")
            require(any(r["id"] == tid for r in threads.list_threads(owner)),
                    "对话已归档或不再可用，请刷新。")
            return self.follow(dict(what="thread", owner=owner, tid=tid))

    def follow(self, data):
        """Open only a displayed file or local account thread. Never submit a prompt."""
        with self.lock:
            owner, tid = data.get("owner"), data.get("tid")
            require(self.identity and self.identity["id"] == owner and not self.stop.is_set()
                    and isinstance(tid, str) and tid in self.catalog, "对话已变化，请刷新。")
            if data.get("what") == "thread":
                require(references.destination("codex://threads/" + tid) == ("thread", tid),
                        "无法定位原对话。")
                path = None
            else:
                require(data.get("what") in ("open", "reveal"))
                path = data.get("target")
                try:
                    self.links.validate(owner, tid, path, data.get("ticket"))
                except references.LinkError as exc:
                    raise Invalid(str(exc)) from None
        if path is None:
            try:
                os.startfile("codex://threads/" + tid)
                return "已请求在 Codex 中打开原对话"
            except OSError:
                raise Invalid("无法打开 Codex，请检查本机应用或复制会话链接。") from None
        try:
            return references.open_file(path, data.get("what") == "reveal")
        except references.LinkError as exc:
            raise Invalid(str(exc)) from None

    def targets(self, ids, all_threads=False):
        allowed = self.catalog if all_threads else self.rows
        require(isinstance(ids, list) and len(ids) <= 30 and len(set(ids)) == len(ids)
                and all(i in allowed and str(uuid.UUID(i)) == i for i in ids),
                "请选择当前账号下的有效对话，最多 30 个")
        if not all_threads:
            require(ids, "请先选择对话")
        return ids

    def configure(self, action, data):
        p = self.profile
        if action == "manage":
            ids = self.targets(data["ids"], True)
            p["ids"] = ids
            old_modes = p["notifications"]["overrides"]
            p["notifications"]["overrides"] = {i: old_modes[i] for i in ids if i in old_modes}
        elif action == "density":
            require(type(data.get("dense")) is bool)
            p["dense"] = data["dense"]
        elif action == "shortcuts":
            old, previous = p["shortcuts"], p["threadKeys"]
            try:
                new = keymap.validate(data.get("shortcuts"))
                bindings = keymap.validate_threads(data.get("threadKeys", previous), new)
                # A dormant binding can be cleared or left alone, never reassigned
                # to an unknown or different account's conversation.
                require(all(i in self.catalog or previous.get(i) == item
                            for i, item in bindings.items()), "对话已变化，请重新打开快捷键设置。")
                routes = keymap.routes(self.identity["id"], new, bindings, self.catalog)
                self.keys.sync(routes, strict=True)
            except ValueError as exc:
                raise Invalid(str(exc)) from None
            p["shortcuts"], p["threadKeys"] = new, bindings
            try:
                self.save()
            except OSError:
                p["shortcuts"], p["threadKeys"] = old, previous
                self.keys.sync(keymap.routes(self.identity["id"], old, previous, self.catalog))
                raise Invalid("无法保存快捷键，请检查本机配置目录。") from None
            self.key_error = ""
            self.revision += 1
            return
        elif action == "notifications":
            try:
                config = notices.settings(data.get("notifications"), strict=True)
            except ValueError as exc:
                raise Invalid(str(exc)) from None
            # A global switch can be changed while the first scan is still in
            # progress. It must not alter or drop existing per-thread choices.
            require(config["overrides"] == p["notifications"]["overrides"]
                    or set(config["overrides"]) <= self.rows.keys(),
                    "有对话已移除，请重新打开通知设置。")
            require(type(data.get("sound")) is bool)
            before = p["notifications"], p["sound"]
            p.update(notifications=config, sound=data["sound"])
            try:
                self.save()
            except OSError:
                p["notifications"], p["sound"] = before
                raise Invalid("通知设置保存失败，原设置已保留。") from None
            if self.inbox.post and before[0] != config:
                self.inbox.apply_settings(self.rows, config)
                self.inbox.post("settings", (self.identity["id"], config.copy()))
                self.publish_floating()
            self.revision += 1
            return
        elif action == "prefs":
            require(data["seconds"] in [5, 15, 30, 60, 120])
            p.update(seconds=data["seconds"], sound=bool(data["sound"]))
        else:
            raise Invalid("未知操作")
        self.save()
        self.revision += 1

    def deliver(self, who, rpc, tid, body, images, expected):
        row = threads.inspect_thread(tid, who["id"])
        require(row["id"] == tid and expected == context_key(row),
                "对话已更新，草稿已保留。请查看新消息后再发。")
        require(not self.stop.is_set(), "Codex SessionHub 已退出，未发送。")
        # Only identical retries on the same visible turn are suppressed. A
        # different reply can go through as soon as the previous queue clears.
        signature = hashlib.sha256(body.encode("utf-8"))
        for image in images:
            signature.update(b"\x00")
            signature.update(image.encode("ascii"))
        stamp = (expected, signature.digest())
        previous, when = self.last_sent.get(tid, (None, 0))
        if previous == stamp and time.time() - when < 30:
            result = "刚刚发送过相同内容，请查看原会话。"
        else:
            try:
                q = rpc("thread/queue/list", {"threadId": tid})
                if q["data"] or q.get("nextCursor"):
                    result = "已有消息排队，草稿已保留。"
                elif expected != context_key(threads.inspect_thread(tid, who["id"])):
                    result = "对话已更新，未入队。草稿已保留。"
                elif self.stop.is_set():
                    result = "Codex SessionHub 已退出，未发送。"
                else:
                    self.last_sent[tid] = stamp, time.time()
                    _, result = enqueue(rpc, tid, body, images)
            except Exception:
                result = "入队未确认，请先查看 Codex，勿重复发送。"
        return [{"title": row["title"], "result": result}]

    def transaction(self, action, data):
        with self.operation:
            if action == "verify":
                self.verify()
                with self.lock:
                    if self.identity:
                        self.scan()
                return []
            with self.lock:
                require(self.identity and data["owner"] == self.identity["id"],
                        "账号已变化，请刷新")
                require(data.get("rev") == self.revision, "设置有变动，请刷新后再操作")
                if action != "send":
                    self.scan()
                if action == "refresh":
                    return []
                if action != "send":
                    self.configure(action, data)
                    if action == "manage":
                        self.scan()
                    return []
                ids = self.targets(data["ids"])
                expected = data.get("expected")
                require(len(ids) == 1 and not data.get("wake")
                        and isinstance(expected, str) and expected,
                        "请选择单个对话回复。")
                try:
                    images = pictures.validate(data.get("images", []))
                except ValueError as exc:
                    raise Invalid(str(exc)) from None
                raw = data.get("body", "")
                require(isinstance(raw, str) and len(raw) <= 6000, "回复最多 6000 个字符。")
                body = "" if images and not raw.strip() else prompt(raw)
                token = str(uuid.UUID(data["request"]))
                require(token not in self.seen, "请勿重复操作")
                self.seen.add(token)
                active = self.identity

            def verified(who, rpc):
                with self.lock:
                    self.attach(who)
                    require(who["id"] == data["owner"], "登录账号已变化，本次操作已取消")
                    try:
                        result = self.deliver(who, rpc, ids[0], body, images, expected)
                    except (KeyError, Invalid) as exc:
                        self.scan(only=ids)
                        if isinstance(exc, KeyError):
                            raise Invalid("目标已不可用，请刷新后检查。") from None
                        raise
                    # A send does not edit preferences. Other open replies keep
                    # their version and verify their own context and queue.
                    self.scan(only=ids)
                    return result

            try:
                return account.get_account(timeout=75, followup=verified, active=active)
            except account.AccountError:
                with self.lock:
                    self.disconnect("账号校验或队列请求失败，请重新连接并查看原会话。")
                raise Invalid(self.error) from None

    def cycle(self):
        with self.operation:
            if time.time() - self.checked >= 90:
                self.verify(periodic=True)
            with self.lock:
                if not self.identity:
                    return
                self.scan(periodic=True)

    def run(self, on_poll=None):
        due = 0.
        while not self.stop.is_set():
            try:
                if time.monotonic() >= due or time.time() - self.checked >= 90:
                    self.cycle()
                    with self.lock:
                        interval = self.profile["seconds"] if self.profile else 30
                    due = time.monotonic() + interval
                else:
                    self.check_signals()
                if on_poll:
                    on_poll()
            except Exception:
                with self.lock:
                    self.problem = "暂时无法读取本地数据，稍后自动重试。"
                    self.publish_floating()
                if due <= time.monotonic():
                    due = time.monotonic() + SIGNAL_INTERVAL
            with self.lock:
                active = bool(self.identity and self.rows)
            interval = max(.1, due - time.monotonic())
            if active:
                interval = min(interval, SIGNAL_INTERVAL)
            self.stop.wait(interval)
