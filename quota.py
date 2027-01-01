"""Read only Codex usage windows for the verified local workspace."""
from dataclasses import dataclass
import time

import account


@dataclass(frozen=True)
class Window:
    minutes: int
    remaining: int
    reset: int


def parse(result, now):
    """Prefer the general Codex bucket. A model-specific limit is not a substitute."""
    if not isinstance(result, dict):
        return ()
    buckets = result.get("rateLimitsByLimitId")
    limits = buckets.get("codex") if isinstance(buckets, dict) else None
    if limits is None:
        limits = result.get("rateLimits")
        if buckets and isinstance(limits, dict) and limits.get("limitId") != "codex":
            return ()
    if not isinstance(limits, dict) or limits.get("limitId") not in (None, "codex"):
        return ()
    windows = {}
    for key in ("primary", "secondary"):
        raw = limits.get(key)
        if not isinstance(raw, dict):
            continue
        minutes = raw.get("windowDurationMins")
        used = raw.get("usedPercent")
        reset = raw.get("resetsAt")
        if type(used) is not int or not 0 <= used <= 100:
            continue
        if minutes is not None and (type(minutes) is not int or not 0 < minutes <= 525600):
            continue
        if reset is not None and (type(reset) is not int or not now < reset < 32503680000):
            continue
        windows.setdefault(minutes or 0, Window(minutes or 0, 100 - used, reset or 0))
    return tuple(windows[k] for k in sorted(windows))


def read(owner):
    def query(identity, rpc):
        if identity["id"] != owner:
            return ()
        result = rpc("account/rateLimits/read", {})
        if not isinstance(result, dict):
            return ()
        # Discard the response if the active login or workspace changed mid-request.
        sessions = rpc("accountSession/list", {"refreshWorkspaceMetadata": False})
        if account.active_identity(sessions, workspace_id=result.get("accountId")) != owner:
            return ()
        return parse(result, time.time())

    return account.get_account(timeout=20, active={"id": owner}, followup=query)


def period(minutes, tr):
    if not minutes:
        return tr("额度")
    if minutes == 10080:
        return tr("周额度")
    if minutes % 1440 == 0:
        return tr("{n} 天额度", n=minutes // 1440)
    if minutes % 60 == 0:
        return tr("{n} 小时额度", n=minutes // 60)
    return tr("{n} 分钟额度", n=minutes)
