"""Локальная панель управления Дюрандалем.

Запуск: run.bat panel  ->  http://127.0.0.1:9740
Только 127.0.0.1, без внешнего доступа. Бота можно поднять кнопкой СТАРТ
(панель запускает run_bot.py и запоминает PID) или отдельно через run.bat;
внешний бот показывается как ONLINE · EXT и останавливается в консоли.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import Config

_ROOT = os.path.dirname(os.path.abspath(__file__))
_PROMPTS_DIR = os.path.join(_ROOT, "prompts")
_PID_FILE = os.path.join(_ROOT, ".panel_bot.pid")
# ThreadingHTTPServer: два быстрых клика СТАРТ иначе поднимут двух ботов.
_bot_lock = threading.RLock()
_PROMPT_FILES = (
    "scene.txt",
    "phrase.txt",
    "chat.txt",
    "fallbacks_vision.txt",
    "fallbacks_chat.txt",
)
_LOG_PATH = os.path.join(_ROOT, "bot.log")
_FONT_PATH = os.path.join(_ROOT, "assets", "fonts", "JetBrainsMono-Regular.ttf")
_PANEL_PATH = os.path.join(_ROOT, "assets", "panel.html")
_BOT = "http://127.0.0.1:9733"

with open(_PANEL_PATH, "rb") as _f:
    _PANEL_HTML = _f.read()


def _bot_online() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 9733), timeout=0.5):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    """Жив ли процесс (tasklist, без psutil)."""
    if pid <= 0:
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return str(pid) in out


def _managed_pid() -> int | None:
    """PID бота, запущенного этой панелью (если он ещё жив)."""
    try:
        with open(_PID_FILE, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    if _pid_alive(pid):
        return pid
    try:
        os.remove(_PID_FILE)
    except OSError:
        pass
    return None


def _clear_pid() -> None:
    try:
        os.remove(_PID_FILE)
    except OSError:
        pass


def _bot_start() -> tuple[int, dict]:
    if _bot_online():
        return 409, {"error": "бот уже запущен"}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.join(_ROOT, "run_bot.py")],
            cwd=_ROOT, creationflags=flags,
        )
    except OSError as e:
        return 500, {"error": f"не удалось запустить: {e}"}
    with open(_PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if _bot_online():
            return 200, {"started": True, "pid": proc.pid}
        if proc.poll() is not None:
            _clear_pid()
            return 500, {"error": "бот завершился при старте — смотри bot.log"}
        time.sleep(0.5)
    # Не оставляем осиротевший процесс: таймаут = неудачный старт.
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    _clear_pid()
    return 500, {"error": "бот не поднял оверлей за 40с — смотри bot.log"}


def _bot_stop() -> tuple[int, dict]:
    pid = _managed_pid()
    if pid is None:
        if _bot_online():
            return 409, {"error": "бот запущен вне панели — останови его в консоли"}
        return 200, {"stopped": False, "reason": "уже остановлен"}
    try:
        res = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return 500, {"error": f"не удалось остановить: {e}"}
    if res.returncode != 0 and _bot_online():
        # PID-файл не трогаем: иначе бота уже не остановить из панели.
        return 500, {"error": f"taskkill не сработал (код {res.returncode})"}
    _clear_pid()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _bot_online():
            return 200, {"stopped": True}
        time.sleep(0.3)
    return 500, {"error": "порт 9733 всё ещё занят"}


def _bot_post(path: str, payload: dict, timeout: float = 5.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        _BOT + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8") or "{}")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send(self, raw: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/panel"):
            self._send(_PANEL_HTML, "text/html; charset=utf-8")
        elif path == "/font":
            try:
                with open(_FONT_PATH, "rb") as f:
                    raw = f.read()
            except OSError:
                self.send_error(404)
                return
            self._send(raw, "font/ttf", "public, max-age=86400")
        elif path == "/api/status":
            state = {}
            try:
                with open(Config.OVERLAY_STATE, encoding="utf-8") as f:
                    state = json.load(f)
            except (OSError, ValueError):
                pass
            pid = _managed_pid()
            self._json({
                "online": _bot_online(),
                "managed": pid is not None,
                "pid": pid,
                "state": state,
            })
        elif path == "/api/log":
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            try:
                lines = max(20, min(1000, int(query.get("lines", ["200"])[0])))
            except ValueError:
                lines = 200
            try:
                with open(_LOG_PATH, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    size = f.tell()
                    f.seek(max(0, size - 256 * 1024))
                    raw = f.read().decode("utf-8", "replace")
            except OSError:
                raw = ""
            self._json({"text": "\n".join(raw.splitlines()[-lines:])})
        elif path == "/api/prompts":
            files = {}
            for name in _PROMPT_FILES:
                try:
                    with open(os.path.join(_PROMPTS_DIR, name), encoding="utf-8") as f:
                        files[name] = f.read()
                except OSError:
                    files[name] = ""
            self._json({"files": files})
        else:
            self.send_error(404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json({"error": "bad length"}, 400)
            return
        if length > 200 * 1024:
            self._json({"error": "too large"}, 413)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "bad json"}, 400)
            return

        if path == "/api/bot":
            action = str(data.get("action") or "")
            with _bot_lock:
                if action == "start":
                    status, resp = _bot_start()
                elif action == "stop":
                    status, resp = _bot_stop()
                elif action == "restart":
                    status, resp = _bot_stop()
                    if status == 200:
                        status, resp = _bot_start()
                else:
                    status, resp = 400, {"error": "action: start|stop|restart"}
            self._json(resp, status)
        elif path == "/api/say":
            text = str(data.get("text") or "").strip()
            if not text:
                self._json({"error": "пустая фраза"}, 400)
                return
            if not _bot_online():
                self._json({"error": "бот не запущен"}, 503)
                return
            try:
                status, resp = _bot_post("/say", {"text": text})
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                self._json({"error": f"бот не ответил: {e}"}, 502)
                return
            self._json(resp, status)
        elif path == "/api/prompts":
            name = str(data.get("name") or "")
            content = data.get("content")
            if name not in _PROMPT_FILES:
                self._json({"error": "неизвестный файл"}, 400)
                return
            if not isinstance(content, str) or not content.strip():
                self._json({"error": "пустой текст"}, 400)
                return
            try:
                with open(os.path.join(_PROMPTS_DIR, name), "w",
                          encoding="utf-8", newline="\n") as f:
                    f.write(content.rstrip() + "\n")
            except OSError as e:
                self._json({"error": f"не записалось: {e}"}, 500)
                return
            reloaded = False
            error = None
            if _bot_online():
                try:
                    _, resp = _bot_post("/prompts/reload", {})
                    reloaded = bool(resp.get("reloaded"))
                except (urllib.error.URLError, TimeoutError, OSError) as e:
                    error = str(e)
            self._json({"saved": True, "reloaded": reloaded, "error": error})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *a):
        pass


def main(host: str = "127.0.0.1", port: int = 9740) -> None:
    try:
        httpd = ThreadingHTTPServer((host, port), _Handler)
    except OSError as e:
        print(f"Panel: порт {port} занят ({e}) — панель уже запущена?")
        return
    print(f"Panel: http://{host}:{port}/")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
