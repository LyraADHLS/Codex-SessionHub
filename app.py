"""Codex SessionHub desktop launcher. All assets are local; only a loopback socket is bound."""
import ctypes
import json
import os
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import tray
import floatwindow
import displaymode
import nativereader
import popups
import pictures
import localization
import quota
from engine import Engine, Invalid

ROOT = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/i18n.js": ("i18n.js", "text/javascript; charset=utf-8"),
          "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
          "/input.js": ("input.js", "text/javascript; charset=utf-8"),
          "/input.css": ("input.css", "text/css; charset=utf-8"),
          "/board.js": ("board.js", "text/javascript; charset=utf-8"),
          "/board.css": ("board.css", "text/css; charset=utf-8"),
          "/references.js": ("references.js", "text/javascript; charset=utf-8"),
          "/shortcuts.js": ("shortcuts.js", "text/javascript; charset=utf-8"),
          "/tools.css": ("tools.css", "text/css; charset=utf-8"),
          "/notices.css": ("notices.css", "text/css; charset=utf-8"),
          "/notices.js": ("notices.js", "text/javascript; charset=utf-8"),
          "/reader.js": ("reader.js", "text/javascript; charset=utf-8"),
          "/reader.css": ("reader.css", "text/css; charset=utf-8"),
          "/logo.svg": ("logo.svg", "image/svg+xml")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def language(self):
        choice = getattr(self.server.engine, "language", None)
        return choice if isinstance(choice, localization.Language) else localization.DEFAULT

    def reply(self, code, payload, mime="application/json; charset=utf-8"):
        if isinstance(payload, dict):
            if "state" in payload:
                language = self.language()
                payload["language"] = language.info()
                state = payload["state"]
                if isinstance(state, dict) and state.get("keyError"):
                    state["keyError"] = language.feedback(state["keyError"])
            if "message" in payload:
                payload["message"] = self.language().feedback(payload["message"])
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=True).encode()
        self.send_response(code)
        for key, value in {
            "Content-Type": mime, "Content-Length": str(len(payload)),
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                                        "object-src 'none'; base-uri 'none'; form-action 'none'"),
        }.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority or self.path not in STATIC:
            return self.reply(404, {})
        name, mime = STATIC[self.path]
        body = (ROOT / "web" / name).read_bytes()
        if name == "i18n.js":
            # Bootstrap synchronously so static labels are ready before the first render.
            args = json.dumps([localization.EN, self.language().info()], ensure_ascii=True)
            body += ("\nSessionHubLanguage.init(..." + args + ");\n").encode("ascii")
        self.reply(200, body, mime)

    def do_POST(self):
        server = self.server
        if (self.path != "/api" or self.headers.get("Host") != server.authority
                or self.headers.get("Origin") != "http://" + server.authority
                or self.headers.get_content_type() != "application/json"
                or not secrets.compare_digest(self.headers.get("X-SessionHub", "").encode(),
                                              server.key.encode())):
            self.reply(403, {"message": "请从 Codex SessionHub 托盘图标重新打开"})
            # On Windows an unread POST can reset the connection before a stale
            # dashboard receives the error. Discard at most one small chunk
            # after rejecting it. Never parse or dispatch the rejected body.
            try:
                size = int(self.headers.get("Content-Length", 0))
                if 0 < size <= 8192:
                    self.connection.settimeout(0.1)
                    self.rfile.read1(size)
            except (ValueError, OSError):
                pass
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= pictures.MAX_REQUEST:
                raise Invalid("提交的内容过长")
            self.connection.settimeout(10)
            data = json.loads(self.rfile.read(size))
            action = data["action"]
            if size > 524288 and action != "send":
                raise Invalid("提交的内容过长")
            result = []
            if action == "lifetime":
                # Let just our own pages close when the orb exits. Bound
                # the number and duration of waiters left by a tab reload.
                if not server.watchers.acquire(blocking=False):
                    return self.reply(429, {})
                try:
                    return self.reply(200, {"closed": server.engine.stop.wait(25)})
                finally:
                    server.watchers.release()
            if action == "language":
                setting = server.engine.set_language(data.get("language"))
                return self.reply(200, {"language": setting})
            if action == "notice":
                return self.reply(200, {"message": server.engine.notification_action(data)})
            if action == "keyCapture":
                return self.reply(200, {"combo": server.engine.capture_key(data)})
            if action == "follow":
                return self.reply(200, {"message": server.engine.follow(data)})
            if action == "history":
                result = server.engine.transcript(data)
                self.reply(200, result)
                return
            if action in ("floating", "orbSettings"):
                tray.post_notice("settings_page" if action == "orbSettings" else "reveal", None)
                return self.reply(200, {"state": server.engine.snapshot(), "result": []})
            if action == "exit":
                raise Invalid("请在悬浮球设置中确认退出。")
            if action != "state":
                result = server.engine.transaction(action, data)
            self.reply(200, {"state": server.engine.snapshot(), "result": result})
        except Invalid as exc:
            self.reply(400, {"message": str(exc)})
        except (ConnectionError, TimeoutError):
            return
        except Exception:
            self.reply(500, {"message": "本地请求未完成，请查看 Codex 原会话。"})

class DashboardServer(ThreadingHTTPServer):
    # Chromium may request all local styles and scripts in a single burst.
    request_queue_size = 32


def make_server(engine):
    server = DashboardServer(("127.0.0.1", 0), Handler)
    server.authority = f"127.0.0.1:{server.server_port}"
    server.engine = engine
    server.key = secrets.token_urlsafe(32)
    server.watchers = threading.BoundedSemaphore(6)
    return server

def restore_panel():
    """Raise our existing Chromium app window, preserving any open drafts."""
    from ctypes import wintypes as w
    u = ctypes.WinDLL("user32")
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    u.EnumWindows.argtypes = (callback, w.LPARAM)
    u.GetWindowTextW.argtypes = u.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
    for f in (u.IsWindowVisible, u.IsIconic, u.SetForegroundWindow):
        f.argtypes = (w.HWND,)
    u.ShowWindow.argtypes = (w.HWND, ctypes.c_int)
    windows = []

    @callback
    def match(hwnd, _):
        buffer = ctypes.create_unicode_buffer(128)
        if u.IsWindowVisible(hwnd) and u.GetClassNameW(hwnd, buffer, len(buffer)):
            if buffer.value == "Chrome_WidgetWin_1" and u.GetWindowTextW(hwnd, buffer, len(buffer)):
                if buffer.value.startswith(("Codex SessionHub · 会话中枢", "Codex SessionHub · Dashboard")):
                    windows.append(hwnd)
                    return False
        return True

    u.EnumWindows(match, 0)
    if not windows:
        return False
    if u.IsIconic(windows[0]):
        u.ShowWindow(windows[0], 9)
    u.SetForegroundWindow(windows[0])
    return True


def launch(url, first=False):
    if not first and restore_panel():
        return
    for env, rel in [("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
                     ("ProgramFiles", "Google/Chrome/Application/chrome.exe")]:
        if os.environ.get(env):
            path = Path(os.environ[env]) / rel
            if path.is_file():
                try:
                    subprocess.Popen([str(path), "--app=" + url, "--window-size=1360,900"],
                                     creationflags=subprocess.CREATE_NO_WINDOW)
                    return
                except OSError:
                    pass
    webbrowser.open(url)


class Dashboard:
    """Start the loopback server only if a board window is actually requested."""

    def __init__(self, engine):
        self.engine = engine
        self.server = None
        self.lock = threading.Lock()

    def open(self):
        # The tray and a global shortcut can both request the first window.
        with self.lock:
            if self.engine.stop.is_set():
                return
            first = self.server is None
            if first:
                server = make_server(self.engine)
                try:
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                except Exception:
                    server.server_close()
                    raise
                self.server = server
            url = "http://" + self.server.authority + "/#" + self.server.key
        launch(url, first=first)

    def close(self):
        self.engine.stop.set()
        with self.lock:
            server, self.server = self.server, None
        if server:
            server.shutdown()
            server.server_close()


def main():
    import msvcrt
    if getattr(sys, "frozen", False):
        # Avoid imposing bundled DLLs on external Codex and browser processes.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    if sys.argv[1:] == ["--check"]:
        import tempfile
        # Check the native libraries for the floating panel and notifications.
        user, _, _ = tray._apis()
        popups.setup(user)
        nativereader.library()
        floatwindow.native(user)
        from winpaint import Artwork
        art = Artwork()
        try:
            for name in art.names:
                art.get(name)
        finally:
            art.close()
        with tempfile.TemporaryDirectory() as tmp:
            probe = Engine(tmp)
            probe.transaction("verify", {})
            if not probe.identity or not all((ROOT / "web" / file).is_file()
                                             for file, _ in STATIC.values()):
                raise SystemExit(1)
            with make_server(probe):
                pass
        return
    # The legacy --floating shortcut and a plain EXE launch share the same entry.
    folder = Path(os.environ["LOCALAPPDATA"]) / "CodexSessionHub"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "running.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if not tray.request_existing():
                tr = localization.Language.read(folder / "profiles")
                ctypes.windll.user32.MessageBoxW(None, tr("Codex SessionHub 正在启动。请从托盘图标打开。"), "Codex SessionHub", 64)
            return
        engine = Engine(folder / "profiles", register=tray.bind_hotkeys,
                        float_changed=tray.refresh_floating, notify=tray.post_notice,
                        fullscreen=displaymode.fullscreen)
        board = Dashboard(engine)
        panel = floatwindow.Panel(engine, quota_reader=quota.read)

        def ready():
            threading.Thread(target=engine.run, args=(panel.check_display,), daemon=True).start()

        def summon():
            tray.post_notice("reveal", None)

        try:
            tray.run(board.open, engine.stop.set, str(ROOT / "sessionhub.ico"), ready=ready,
                     on_hotkey=lambda *args: engine.hotkey(*args, summon),
                     panel=panel)
        finally:
            board.close()

if __name__ == "__main__":
    try:
        main()
    except Exception:
        if sys.argv[1:] == ["--check"]:
            raise SystemExit(2)
        if sys.platform == "win32":
            tr = localization.Language.read(Path(os.environ["LOCALAPPDATA"]) / "CodexSessionHub" / "profiles")
            ctypes.windll.user32.MessageBoxW(None, tr("Codex SessionHub 未能启动，请检查本机数据目录和 Windows 托盘。"), "Codex SessionHub", 16)
        else:
            raise
