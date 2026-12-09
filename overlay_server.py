from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import os
import time

from config import Config

_STATE_PATH = Config.OVERLAY_STATE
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

    def log_message(self, *a):
        pass  # /state поллится 8 раз/сек — не спамим в stderr/bot.log


def main(host: str = "127.0.0.1", port: int = 9733) -> None:
    """Запуск оверлей-сервера (используется и из main.py)."""
    # Threading: OBS + вкладки поллят /state параллельно, один медленный
    # /font не должен подвешивать опрос состояния.
    httpd = ThreadingHTTPServer((host, port), _Handler)
    print(f"Overlay: http://{host}:{port}/overlay")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
