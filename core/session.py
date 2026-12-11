"""Память сессии: смерти, заходы в меню, эвакуация.

Даёт второй стадии факты вида «смертей — 3», чтобы фраза могла опереться
на историю, а не только на текущий кадр. Счётчики живут в процессе бота
и сбрасываются при перезапуске.
"""

import re
import time

# Стилизованные/смешанные метки («MENЮ», «ГАЙМПЛЕЙ») приводим к кириллице.
_LOOKALIKE = str.maketrans({
    "M": "М", "E": "Е", "H": "Н", "O": "О", "A": "А", "P": "Р",
    "C": "С", "X": "Х", "Y": "У", "K": "К", "T": "Т", "B": "В",
    "N": "Н", "R": "Р", "D": "Д", "F": "Ф", "G": "Г", "L": "Л",
    "S": "С", "U": "У", "V": "В", "Z": "З",
})


def scene_type(scene: str) -> str:
    """Тип экрана из первой метки описания (menu/gameplay/death/loading/"")."""
    first = re.split(r"[\s:—–-]+", (scene or "").strip(), maxsplit=1)[0]
    token = first.translate(_LOOKALIKE).upper()
    if "СМЕРТ" in token:
        return "death"
    if "МЕН" in token:
        return "menu"
    if "ЗАГРУЗ" in token:
        return "loading"
    if "ГЕЙМ" in token or "ГАЙМ" in token or "ГЕЙТ" in token:
        return "gameplay"
    return ""


class SessionMemory:
    def __init__(self):
        self.deaths = 0
        self.menus = 0
        self.evacuations = 0
        self._last_type = ""
        self._last_death = 0.0
        self._last_evac = 0.0

    def observe(self, scene: str) -> None:
        kind = scene_type(scene)
        now = time.time()
        # Смерть считаем по переходу: экран смерти висит несколько кадров.
        if kind == "death" and self._last_type != "death":
            self.deaths += 1
            self._last_death = now
        if kind == "menu" and self._last_type != "menu":
            self.menus += 1
        # Эвакуацию упоминают в описании, но не чаще раза в 2 минуты.
        if "эвакуац" in (scene or "").lower() and now - self._last_evac > 120:
            self.evacuations += 1
            self._last_evac = now
        self._last_type = kind

    def prompt_line(self) -> str:
        """Одна строка фактов для промпта второй стадии ("" — нечего сказать)."""
        parts = []
        if self.deaths:
            parts.append(f"смертей — {self.deaths}")
        if self.menus >= 2:
            parts.append(f"заходов в меню — {self.menus}")
        if self.evacuations:
            parts.append(f"упоминаний эвакуации — {self.evacuations}")
        if not parts:
            return ""
        line = "Факты за сессию: " + ", ".join(parts) + "."
        if self.deaths and time.time() - self._last_death < 90:
            line += " Последняя смерть только что."
        return line


SESSION = SessionMemory()
