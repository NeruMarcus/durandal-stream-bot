"""Промпты и заготовки Дюрандаля — во внешних файлах prompts/.

Тексты правятся без изменения кода: тон, запреты и банки фраз лежат в
prompts/*.txt. Читаются при старте (после правки — перезапуск бота).

Файлы:
    scene.txt             — стадия 1: кадр -> фактическое описание
    phrase.txt            — стадия 2: описание -> реплика Дюрандаля
    chat.txt              — ответы в чат Twitch
    fallbacks_vision.txt  — заготовки, если LLM недоступна (по одной на строку)
    fallbacks_chat.txt    — то же для чата
"""

from pathlib import Path

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def _load_prompt(name: str) -> str:
    path = _PROMPTS_DIR / name
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise RuntimeError(f"Не читается промпт {path}: {e}") from e
    if not text:
        raise RuntimeError(f"Пустой промпт: {path}")
    return text


def _load_lines(name: str) -> list[str]:
    path = _PROMPTS_DIR / name
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise RuntimeError(f"Не читается файл заготовок {path}: {e}") from e
    # Комментарии и пустые строки не попадают в банк фраз.
    items = [
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    ]
    if not items:
        raise RuntimeError(f"Пустой файл заготовок: {path}")
    return items


_SCENE_SYSTEM = _load_prompt("scene.txt")
_PHRASE_SYSTEM = _load_prompt("phrase.txt")
_CHAT_SYSTEM = _load_prompt("chat.txt")
_QUICK_FALLBACKS = _load_lines("fallbacks_vision.txt")
_CHAT_FALLBACKS = _load_lines("fallbacks_chat.txt")


def reload() -> None:
    """Перечитать все промпты с диска (панель вызывает без рестарта бота).

    Сначала читаем все файлы, потом подменяем: иначе битый второй файл
    оставил бы бота с наполовину новыми промптами.
    """
    global _SCENE_SYSTEM, _PHRASE_SYSTEM, _CHAT_SYSTEM
    global _QUICK_FALLBACKS, _CHAT_FALLBACKS
    scene = _load_prompt("scene.txt")
    phrase = _load_prompt("phrase.txt")
    chat = _load_prompt("chat.txt")
    vision_fb = _load_lines("fallbacks_vision.txt")
    chat_fb = _load_lines("fallbacks_chat.txt")
    _SCENE_SYSTEM = scene
    _PHRASE_SYSTEM = phrase
    _CHAT_SYSTEM = chat
    _QUICK_FALLBACKS = vision_fb
    _CHAT_FALLBACKS = chat_fb
