import logging
import logging.handlers
import os
import sys


_LOG_FILE = os.path.join(os.path.dirname(__file__), "bot.log")


def setup_logger(name: str = "durandal") -> logging.Logger:
    # Корневой трогаем только уровнем: раньше здесь стоял DEBUG, и весь
    # DEBUG-шум requests/twitchio/PIL лился в bot.log. Наши DEBUG — через
    # именованный логгер в тот же файл, чужие отсекаются уровнем root=INFO.
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    fmt = logging.Formatter(
        "[%(asctime)s] %(levelname)s %(message)s",
        # Дата обязательна: bot.log ротируется по 2 МБ, и две сессии в разные
        # дни иначе неразличимы (маркер «=== запуск ===» для этого и завели).
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    for h in root.handlers[:]:
        root.removeHandler(h)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)

    fh = logging.handlers.RotatingFileHandler(
        _LOG_FILE, encoding="utf-8", maxBytes=2 * 1024 * 1024, backupCount=3
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    root.addHandler(console)
    root.addHandler(fh)

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)

    return logger


logger = setup_logger()
