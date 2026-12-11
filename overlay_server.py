from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import os
import queue
import time

from config import Config
from logger import logger

_STATE_PATH = Config.OVERLAY_STATE
# Команды из панели (тестовая фраза): main забирает их в отдельной задаче.
command_queue: queue.Queue[str] = queue.Queue(maxsize=8)
# Локальный шрифт (SIL OFL): кириллица + офлайн, без CDN.
_FONT_PATH = os.path.join(
    os.path.dirname(__file__), "assets", "fonts", "JetBrainsMono-Regular.ttf"
)

# Дизайн — общий язык с overlay/MRTHN/WEB (SPEC / CAM_BADGE / SIGNAL_LOST):
#   кислотный #befd00 + красный #ff4444 на чёрном, monospace-капс с трекингом,
#   красные «ключи»-подписи, разделители |, CRT-скан-линии, плоские плашки.
#   Шапка — сплошная зелёная полоса с логотипом-кругом (как CAM_BADGE),
#   тело — чёрный терминал: текст ПЕЧАТАЕТСЯ по буквам с курсором █,
#   за текстом — большой эквалайзер, реагирующий на голос (energy).
#   Статус бота: TRANSMITTING (говорит) / RENDERING (печатает) /
#   LISTENING (пусто) / STANDBY. Бэкенд может прислать своё поле
#   "status" в состоянии — оно имеет приоритет над выводимым.
# Разметка и скрипт оверлея — отдельным файлом: правится без Python.
_OVERLAY_PATH = os.path.join(
    os.path.dirname(__file__), "assets", "overlay.html"
)
with open(_OVERLAY_PATH, encoding="utf-8") as _f:
    _OVERLAY_HTML = _f.read().encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: OBS поллит /state 8 раз/сек
    def do_GET(self):
        # OBS и браузеры добавляют cache-busting (?_=123): режем query,
        # иначе /state с хвостом отдаёт 404 и оверлей молча пустеет.
        path = self.path.split("?", 1)[0]
        if path == "/state":
            try:
                with open(_STATE_PATH, encoding="utf-8") as f:
                    body = f.read()
            except OSError:
                body = json.dumps({"text": "", "emotion": "neutral",
                                   "speaking": False, "energy": 0.0,
                                   "timestamp": time.time()}, ensure_ascii=False)
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        elif path in ("/overlay", "/", "/overlay/"):
            raw = _OVERLAY_HTML
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        elif path == "/font":
            try:
                with open(_FONT_PATH, "rb") as f:
                    raw = f.read()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "font/ttf")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(raw)
        else:
            self.send_error(404)

    def _json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json({"error": "bad length"}, 400)
            return
        if length > 64 * 1024:
            self._json({"error": "too large"}, 413)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "bad json"}, 400)
            return

        if path == "/say":
            text = str(data.get("text") or "").strip()
            if not text:
                self._json({"error": "empty text"}, 400)
                return
            try:
                command_queue.put_nowait(text)
            except queue.Full:
                self._json({"error": "queue full"}, 429)
                return
            logger.info(f"Панель: тестовая фраза в очереди ({len(text)} симв.)")
            self._json({"queued": True})
        elif path == "/prompts/reload":
            try:
                from core import prompts

                prompts.reload()
            except Exception as e:
                logger.error(f"prompts reload: {type(e).__name__}: {e}")
                self._json({"error": str(e)}, 500)
                return
            logger.info("Панель: промпты перечитаны")
            self._json({"reloaded": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *a):
        pass  # /state поллится 8 раз/сек — не спамим в stderr/bot.log


def main(host: str = "127.0.0.1", port: int = 9733) -> None:
    """Запуск оверлей-сервера (используется и из main.py)."""
    # Threading: OBS + вкладки поллят /state параллельно, один медленный
    # /font не должен подвешивать опрос состояния.
    try:
        httpd = ThreadingHTTPServer((host, port), _Handler)
    except OSError as e:
        print(f"Overlay: порт {port} занят ({e}) — сервер уже запущен?")
        return
    print(f"Overlay: http://{host}:{port}/overlay")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
