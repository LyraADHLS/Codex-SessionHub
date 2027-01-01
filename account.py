"""Windows Codex account lookup. Identity comes only from the local app-server."""

import hashlib
import json
import os
import subprocess
import threading
from functools import lru_cache
from pathlib import Path


class AccountError(RuntimeError):
    """A generic, displayable error. Never expose raw RPC traffic or credentials."""


def fingerprint(user_id, account_id):
    """Use the same pair of IDs as the local thread owner columns."""
    if not all(isinstance(x, str) and x and x.strip() == x
               for x in (user_id, account_id)):
        return ""
    data = json.dumps(["CodexSessionHub:1", user_id, account_id], separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def parse_account(result):
    """Convert account/read result to a local workspace identifier without contact or billing details."""
    if not isinstance(result, dict):
        raise AccountError("Codex 账户响应无效")
    account = result.get("account")
    if not isinstance(account, dict) or account.get("type") != "chatgpt":
        raise AccountError("请在 Codex 中使用 ChatGPT 账户登录")
    routing = result.get("workspaceRouting")
    account_id = routing.get("chatgptAccountId") if isinstance(routing, dict) else None
    key = fingerprint(result.get("userId"), account_id)
    if not key:
        raise AccountError("无法验证当前用户与工作区，请检查 Codex 登录状态及版本")
    return {"id": key}


def active_identity(result, *, workspace_id=None):
    """Confirm exactly one current local login and its selected workspace.

    This is only a fast check against a previous full account/read result.
    Never infer an identity from an email, session order or a workspace name.
    """
    if not isinstance(result, dict) or not isinstance(result.get("sessions"), list):
        return ""
    sessions = [s for s in result["sessions"] if isinstance(s, dict) and s.get("isActive") is True]
    if len(sessions) != 1:
        return ""
    session = sessions[0]
    sid = session.get("sessionId")
    workspace = session.get("selectedWorkspaceAccountId")
    if workspace_id is not None and workspace_id != workspace:
        return ""
    workspaces = session.get("workspaces")
    if not (isinstance(sid, str) and sid and sid == result.get("activeSessionId")
            and isinstance(workspaces, list)):
        return ""
    matching = [w for w in workspaces if isinstance(w, dict) and w.get("accountId") == workspace]
    if len(matching) != 1 or matching[0].get("isDeactivated") is True or \
            matching[0].get("canAccessWithSession") is False:
        return ""
    return fingerprint(session.get("userId"), workspace)


@lru_cache(maxsize=1)
def _package_cli():
    # Explorer does not necessarily inherit the app's PATH. Resolve the installed
    # Windows package instead of executing an arbitrary codex.exe in the cwd.
    shell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-AppxPackage -Name OpenAI.Codex | "
        "Where-Object { $_.PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0' } | "
        "Select-Object -First 1 -ExpandProperty InstallLocation"
    )
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=25, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        path = Path(result.stdout.decode("utf-8-sig").strip()) / "app/resources/codex.exe"
        if path.is_absolute() and path.is_file():
            return str(path)
    except (subprocess.SubprocessError, OSError, UnicodeError):
        pass
    raise AccountError("找不到 Windows 版 Codex，请确认已安装并登录")


def cli_path():
    path = _package_cli()
    if not Path(path).is_file():
        _package_cli.cache_clear()
        path = _package_cli()
    return path


def _write(proc, request):
    proc.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
    proc.stdin.flush()


def _read(proc, request_id):
    for line in proc.stdout:
        message = json.loads(line)
        if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
            if "error" in message or "result" not in message:
                raise AccountError("Codex 未接受请求，请检查账户及客户端状态")
            return message["result"]
    raise AccountError("Codex 未返回请求结果，请核对后再试")


def get_account(timeout=40, followup=None, *, active=None):
    """Use a fresh process. Check the live session before reusing display metadata."""
    try:
        proc = subprocess.Popen(
            [cli_path(), "app-server", "--stdio"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise AccountError("无法启动 Codex 账户检查") from None
    timer = threading.Timer(timeout, proc.kill)
    timer.daemon = True
    timer.start()
    try:
        _write(proc, {
            "id": 1, "method": "initialize",
            "params": {
                "clientInfo": {"name": "codex-sessionhub", "version": "1.20.0"},
                "capabilities": {"experimentalApi": True},
            },
        })
        _read(proc, 1)
        _write(proc, {"method": "initialized"})
        request_id = 1

        def request(method, params):
            nonlocal request_id
            request_id += 1
            _write(proc, {"id": request_id, "method": method, "params": params})
            return _read(proc, request_id)

        checked = ""
        if active and active.get("id"):
            try:
                checked = active_identity(request("accountSession/list", {
                    "refreshWorkspaceMetadata": False}))
            except AccountError:
                # Older clients lack this RPC. Only a full check may authorize use.
                pass
        if checked and checked == active["id"]:
            account = dict(active)
        else:
            account = parse_account(request("account/read", {"refreshToken": False}))
            if checked and checked != account["id"]:
                raise AccountError("当前登录与工作区不一致，请重新核验")
        return followup(account, request) if followup else account
    except (OSError, ValueError):
        raise AccountError("Codex 账户检查未完成，请稍后重试") from None
    finally:
        timer.cancel()
        try:
            proc.stdin.close()
            proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait()
        finally:
            proc.stdout.close()
