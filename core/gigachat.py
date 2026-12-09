"""GigaChat (Сбер) бэкенд LLM: vision + текст через OpenAI-совместимый API.

Отдельный модуль, потому что у GigaChat своя авторизация (OAuth-токен на 30 мин
с Basic-схемой) и картинка передаётся не inline image_url, а загрузкой файла в
хранилище + attachments в сообщении. Плюс российские корневые сертификаты
Минцифры (их нет в стандартном CA-бандле).

Импортирует те же типизированные ошибки из core.ollama — вызывающие (personality,
brain, main) не знают, какой провайдер под капотом, и обрабатывают один таксон.
"""

import base64
import threading
import time
import uuid

import requests

from config import Config
from logger import logger
from core.ollama import LLMError, LLMUnavailable, LLMTimeout, LLMHTTPError

_AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
_API_BASE = "https://api.giga.chat/v1"
_TOKEN_TTL = 30 * 60  # токен действителен 30 минут

_token_lock = threading.Lock()
_token: str | None = None
_token_expires: float = 0.0


def _ca_bundle() -> str | None:
    """Путь к сертификатам Минцифры или None (системный CA)."""
    return Config.GIGACHAT_CA_BUNDLE or None


def _map_error(e: requests.RequestException) -> LLMError:
    if isinstance(e, requests.exceptions.Timeout):
        return LLMTimeout(f"GigaChat таймаут")
    if isinstance(e, requests.exceptions.ConnectionError):
        return LLMUnavailable("GigaChat не доступен (сеть/VPN/сертификат)")
    if isinstance(e, requests.exceptions.HTTPError):
        code = e.response.status_code if e.response is not None else "?"
        return LLMHTTPError(f"GigaChat HTTP {code}")
    return LLMError(type(e).__name__)


def _get_token() -> str:
    global _token, _token_expires
    with _token_lock:
        if _token and time.time() < _token_expires - 60:
            return _token
        try:
            r = requests.post(
                _AUTH_URL,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "RqUID": str(uuid.uuid4()),
                    "Authorization": f"Basic {Config.GIGACHAT_AUTH_KEY}",
                },
                data={"scope": "GIGACHAT_API_PERS"},
                timeout=30,
                verify=_ca_bundle(),
            )
            r.raise_for_status()
        except requests.exceptions.RequestException as e:
            raise _map_error(e) from e
        data = r.json()
        _token = data["access_token"]
        _token_expires = data.get("expires_at", (time.time() + _TOKEN_TTL) * 1000) / 1000
        return _token


def _upload_image(b64: str) -> str:
    """Картинка в хранилище GigaChat -> file_id. Без inline image_url."""
    raw = base64.b64decode(b64)
    try:
        r = requests.post(
            f"{_API_BASE}/files",
            headers={"Authorization": f"Bearer {_get_token()}", "Accept": "application/json"},
            files={"file": ("frame.png", raw, "image/png")},
            data={"purpose": "general"},
            timeout=60,
            verify=_ca_bundle(),
        )
        r.raise_for_status()
    except requests.exceptions.RequestException as e:
        raise _map_error(e) from e
    return r.json()["id"]


def _has_image(messages: list) -> bool:
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list) and any(
            p.get("type") == "image_url" for p in content
        ):
            return True
    return False


def _to_gigachat(messages: list) -> tuple[list, list]:
    """OpenAI-формат -> (сообщения GigaChat, загруженные file_id для очистки)."""
    out = []
    file_ids = []
    for m in messages:
        content = m.get("content", "")
        role = m.get("role", "user")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        texts = [p["text"] for p in content if p.get("type") == "text" and p.get("text")]
        entry = {"role": role, "content": "\n".join(texts)}
        for p in content:
            if p.get("type") == "image_url":
                url = (p.get("image_url") or {}).get("url", "")
                b64 = url.split(",", 1)[1] if "," in url else url
                if b64:
                    fid = _upload_image(b64)
                    entry["attachments"] = [fid]
                    file_ids.append(fid)
                break
        out.append(entry)
    return out, file_ids


def _delete_file(file_id: str) -> None:
    """Убираем картинку из хранилища GigaChat — иначе копятся сотнями за стрим."""
    try:
        requests.post(
            f"{_API_BASE}/files/{file_id}/delete",
            headers={"Authorization": f"Bearer {_get_token()}", "Accept": "application/json"},
            timeout=30,
            verify=_ca_bundle(),
        )
    except Exception:
        pass  # не удалили — мусор в хранилище, но бот не падает


def chat(
    messages: list,
    model: str,
    max_tokens: int,
    temperature: float,
    extra_options: dict | None = None,
    timeout: int = 60,
) -> str | None:
    """Ответ модели или None (модель ответила пустотой). Транспортные сбои —
    через LLMError, как в core.ollama.chat. `model` не используется: у GigaChat
    текст идёт через GIGACHAT_MODEL, кадр — через GIGACHAT_VISION_MODEL."""
    giga_messages, file_ids = _to_gigachat(messages)
    body: dict = {
        # Картинка в сообщении => это vision-вызов, берём vision-модель.
        "model": Config.GIGACHAT_VISION_MODEL if _has_image(messages) else Config.GIGACHAT_MODEL,
        "messages": giga_messages,
        "stream": False,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if extra_options:
        # GigaChat знает repetition_penalty (без presence/frequency penalty).
        if "repeat_penalty" in extra_options:
            body["repetition_penalty"] = extra_options["repeat_penalty"]
    try:
        r = requests.post(
            f"{_API_BASE}/chat/completions",
            headers={"Authorization": f"Bearer {_get_token()}", "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
            verify=_ca_bundle(),
        )
        r.raise_for_status()
    except requests.exceptions.RequestException as e:
        raise _map_error(e) from e
    finally:
        for fid in file_ids:
            _delete_file(fid)
    choices = r.json().get("choices") or []
    content = (choices[0].get("message") or {}).get("content") if choices else None
    if not content or not content.strip():
        return None
    return content.strip()


def health(timeout: float = 2.0) -> bool:
    """Ключ и сеть живы (дёшево: токен кэшируется на 30 мин)."""
    try:
        _get_token()
        return True
    except Exception:
        return False


def ensure_server(wait: float = 25.0) -> bool:
    """Облачный API: «сервер» всегда на месте, если сеть и ключ живут.
    Параметр wait не нужен (нет процесса, который надо поднимать)."""
    return health()
