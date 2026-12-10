"""Фасад LLM: один вход для vision и чата, провайдер — из Config.LLM_PROVIDER.

Сюда ходят personality/brain/main и не знают, локальная модель под капотом или
облачная. Транспортные сбои — типизированные LLM* исключения, чтобы «сервер
закрыт» и «не успела за 90с» не выглядели одинаковым молчаливым None.
"""

from config import Config


class LLMError(RuntimeError):
    """LLM-запрос не дошёл: сервер недоступен, таймаут или HTTP-ошибка."""


class LLMUnavailable(LLMError):
    """Сервер не слушает порт (Ollama закрыта) или нет сети/ключа (GigaChat)."""


class LLMTimeout(LLMError):
    """Сервер не ответил в отведённое время (GPU забит игрой/OBS)."""


class LLMHTTPError(LLMError):
    """Сервер ответил HTTP-ошибкой."""


class LLMQuotaExceeded(LLMHTTPError):
    """Квота или лимит запросов исчерпаны (HTTP 429)."""


def _backend():
    if Config.LLM_PROVIDER == "gigachat":
        from core import gigachat
        return gigachat
    from core import ollama
    return ollama


def chat(
    messages: list,
    model: str,
    max_tokens: int,
    temperature: float,
    extra_options: dict | None = None,
    timeout: int = 60,
) -> str | None:
    """Ответ модели или None (модель ответила пустотой).

    `model` понимает только Ollama: у GigaChat модели заданы в конфиге
    (GIGACHAT_MODEL / GIGACHAT_VISION_MODEL), параметр игнорируется.
    """
    return _backend().chat(
        messages, model, max_tokens, temperature, extra_options, timeout
    )


def health(timeout: float = 2.0) -> bool:
    """Отвечает ли провайдер. Дёшево: модель не трогаем."""
    return _backend().health(timeout)


def ensure_server(wait: float = 25.0) -> bool:
    """Провайдер доступен; локальную Ollama при необходимости поднимаем."""
    return _backend().ensure_server(wait)
