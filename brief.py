"""Bounded, local card previews. Only call after checking DB and log ownership."""

import json
import re
import sqlite3
from contextlib import closing

from messages import event_time, message_text

# Explicit requests only. A question mark alone is weak evidence, especially
# in code, fiction, links, quoted instructions or an optional follow-up.
ASK = re.compile(
    r"(?:请(?:你|先|再|帮我|明确|直接)?(?:确认|选择|决定|提供|授权|上传|回复|告诉我|指定|补充|批准|选一个|给我)"
    r"|请(?:你|先|用|在)?.{0,64}?(?:扫码登录|扫码授权|手动登录|重新登录|勾选协议|扫描二维码)"
    r"|(?:还需要|需要|等|等待|麻烦)你(?:先|来|帮我|手动|再|亲自)?(?:确认|选择|决定|提供|授权|上传|回复|指定|批准|点|登录|操作|补充|选|给)"
    r"|你(?:希望|想|要(?!怎么|怎样|如何)|更倾向|倾向|更喜欢|偏好|更推荐|打算|选|能否|是否|愿意).{0,55}[?？]"
    r"|(?:是否|能否|可不可以|要不要|可以让我).{0,42}[?？]"
    r"|(?:选哪|哪个方案|用哪|哪一种|哪一个|哪一版|哪份文件|哪个版本|确认继续).{0,35}[?？]"
    r"|\b(?:please (?:confirm|choose|approve|provide|upload|select)|i need your (?:input|approval|confirmation)"
    r"|(?:would you (?:prefer|like)|could you |can you |which (?:one|option)|should i ).{0,90}\?))", re.I)
SKIP = re.compile(
    r"(?:无需|不用|不再需要|不需要|不必|不要求|不等你|不用再|不需你|不需要再|"
    r"无需再|已经确认|已确认|已解决|如果你|若你|如有需要|如果需要|如需|假如|示例|例如|举例|"
    r"do(?:es)? not need|no need|if you (?:want|like)|for example)", re.I)
BLOCK = re.compile(r"(?:无法继续|暂时无法完成|未能完成|缺少必要权限|权限不足|被阻止|"
                   r"(?:编译|构建|测试|登录|下载|部署|验证)失败|(?:卡|阻塞)在|"
                   r"\b(?:cannot proceed|permission denied|blocked (?:by|on)|failed to (?:build|deploy))\b)", re.I)


def signal(text):
    """Return a verbatim excerpt, with no inference about actual turn state."""
    if not text:
        return "", ""
    snippet = text[-12000:]
    candidates = []
    code = False
    for line in snippet.splitlines():
        line = line.strip()
        if line.startswith(("\x60\x60\x60", "~~~")):
            code = not code
            continue
        if code or line.startswith((">", "“", '"', "「", "‘")):
            continue
        for part in re.split(r"(?<=[。！？?!])|(?<=\.)\s+", line):
            part = part.strip()
            if not part or SKIP.search(part):
                continue
            for name, rule in (("ask", ASK), ("block", BLOCK)):
                match = rule.search(part)
                if match:
                    if name == "block" and re.search(
                            r"(?:已(?:经)?(?:修复|修好|恢复|通过|解决)|复测通过|卡在哪[里儿])", part):
                        continue
                    start = max(0, match.start() - 24) if len(part) > 156 else 0
                    excerpt = ("…" if start else "") + part[start:start+156]
                    candidates.append((name, excerpt + ("…" if start+156 < len(part) else "")))
                    break
    for name, quote in reversed(candidates):
        if name == "ask":
            return name, quote
    return candidates[-1] if candidates else ("", "")


def request_text(text, limit=500):
    """Remove generated attachment envelopes only from the short card."""
    text = text.strip()
    if "## My request:" in text and text.startswith(("# Files mentioned", "## Files mentioned")):
        text = text.partition("## My request:")[2].strip()
    text = re.sub(r"<image\b[^>]{0,1500}>\s*</image>", "〔图片附件〕", text)
    return text[:limit]


def _index_path(home):
    paths = [(int(m[1]), p) for p in home.glob("thread_history_*.sqlite")
             if (m := re.fullmatch(r"thread_history_(\d+)\.sqlite", p.name))]
    if not paths:
        return
    path = max(paths)[1].resolve()
    if path.parent == home:
        return path


def started(home, tid, turn):
    """One indexed lookup when the start of a running turn predates the bounded tail."""
    try:
        path = _index_path(home)
        if path:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
                db.set_progress_handler(lambda: 1, 75000)
                row = db.execute("SELECT started_at FROM thread_turns WHERE thread_id=? AND turn_id=?",
                                 (tid, turn)).fetchone()
                if row:
                    return event_time(row[0])
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        pass
    return 0


def indexed(home, tid, turn, need_reply):
    """Fast fallback when a large tool result pushed a prompt out of the tail.

    Read only the last public user item and, if missing, the same turn's reply.
    An absent index, old schema or a lagging projection is never a status signal.
    """
    path = _index_path(home)
    if not path:
        return "", "", ""
    prompt, reply, phase = "", "", ""
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.08)) as db:
            # Bound work even on clients without the expected partial indexes.
            db.set_progress_handler(lambda: 1, 75000)
            user = db.execute("""SELECT rollout_ordinal, substr(item_json,1,262144)
                FROM thread_items WHERE thread_id=? AND item_type='userMessage'
                ORDER BY rollout_ordinal DESC LIMIT 1""", (tid,)).fetchone()
            if not user:
                return "", "", ""
            obj = json.loads(user[1])
            if obj.get("type") != "userMessage":
                return "", "", ""
            prompt = message_text(obj)
            if need_reply and turn:
                agent = db.execute("""SELECT turn_id, substr(item_json,1,262144)
                    FROM thread_items WHERE thread_id=? AND item_type='agentMessage'
                    AND rollout_ordinal>? ORDER BY rollout_ordinal DESC LIMIT 1""",
                    (tid, user[0])).fetchone()
                if agent and agent[0] == turn:
                    obj = json.loads(agent[1])
                    if (obj.get("type") == "agentMessage" and isinstance(obj.get("text"), str)
                            and obj.get("phase") in (None, "commentary", "final", "final_answer")):
                        reply = obj["text"]
                        phase = "progress" if obj.get("phase") == "commentary" else "assistant"
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, RecursionError):
        pass
    return prompt, reply, phase
