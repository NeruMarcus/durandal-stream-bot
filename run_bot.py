"""Супервизор запуска: перезапускает main.py с бэкоффом и не даёт
бесконечного крэш-лупа при фатальной ошибке.

Запускается из run.bat вместо прямого вызова main.py.
"""

import os
import subprocess
import sys
import time

BACKOFF = (5, 15, 30, 60)
MAX_FAILS = len(BACKOFF)


def after_exit(uptime: float, fails: int) -> tuple[int, float | None]:
    """Что делать после выхода: (новый счётчик, задержка).

    Задержка None — остановиться. Сессия дольше минуты считается успешной
    и сбрасывает счётчик падений.
    """
    if uptime >= 60:
        fails = 0
    else:
        fails += 1
    if fails > MAX_FAILS:
        return fails, None
    delay = 5.0 if fails == 0 else float(BACKOFF[min(fails - 1, len(BACKOFF) - 1)])
    return fails, delay


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else "main.py"
    target_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), target)
    fails = 0
    while True:
        started = time.monotonic()
        try:
            code = subprocess.call([sys.executable, target_path])
        except KeyboardInterrupt:
            return 0
        uptime = time.monotonic() - started
        fails, delay = after_exit(uptime, fails)
        if delay is None:
            print(
                f"[ERROR] бот падает сразу после старта ({fails} раз подряд) — "
                "остановлен. Смотри bot.log и crash.log."
            )
            return 1
        print(
            f"[WARN] бот завершился (код {code}, работал {uptime:.0f}с), "
            f"рестарт через {delay:.0f}с... (Ctrl+C — стоп)"
        )
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
