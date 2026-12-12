import os

from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


class Config:
    COMMENT_INTERVAL: int = _env_int("COMMENT_INTERVAL", 45)
    # 0 — основной монитор (нормальный дефолт: игра обычно на нём). На системах
    # с несколькими мониторами индекс можно поднять.
    MONITOR_INDEX: int = _env_int("MONITOR_INDEX", 0)
    # Игра, которую комментируем: vision работает только когда её окно на
    # переднем плане. Пустое значение — комментировать любой экран. Без этой
    # проверки бот язвил про Discord и рабочий стол («фразы не про игру»).
    GAME_WINDOW_TITLE: str = os.getenv("GAME_WINDOW_TITLE", "Marathon").strip()
    # LLM: локальный Ollama (дефолт) или облако GigaChat — см. LLM_PROVIDER.
    # Ollama: без VPN, без лимитов, без интернета, но занимает VRAM.
    LLM_BASE_URL: str = os.getenv(
        "LLM_BASE_URL", "http://localhost:11434/v1"
    ).rstrip("/")
    # Одна модель на vision + chat (см. Modelfile): ollama pull gemma3:4b
    LLM_MODEL: str = os.getenv("LLM_MODEL", "durandal-gemma")
    # Если сервер Ollama закрыт (трей/перезагрузка) — vision молча уходит в
    # заготовки, пока его не поднимут руками. С true бот сам поднимает
    # `ollama serve` и ждёт до 25с.
    OLLAMA_AUTOSTART: bool = os.getenv("OLLAMA_AUTOSTART", "true").lower() == "true"
    # Провайдер LLM: "ollama" (локально, по умолчанию) или "gigachat" (облако
    # Сбера). gigachat снимает GPU-нагрузку: vision+текст уходят в облако,
    # а освободившийся VRAM можно отдать RVC. Требует GIGACHAT_AUTH_KEY.
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
    # GigaChat: auth-key (base64 client_id:client_secret из личного кабинета),
    # модель текста и vision-модель, и корневые сертификаты Минцифры
    # (без них api.giga.chat отдаёт SSL CERTIFICATE_VERIFY_FAILED).
    GIGACHAT_AUTH_KEY: str = os.getenv("GIGACHAT_AUTH_KEY", "")
    GIGACHAT_MODEL: str = os.getenv("GIGACHAT_MODEL", "GigaChat-2")
    # Квоты freemium разбиты по моделям: Lite 250M, Pro 40M, Max 25M токенов.
    # Vision ест ~1500 токенов на кадр, поэтому Pro (40M) даёт ~+60% запаса
    # против Max при сопоставимом качестве описания кадра.
    GIGACHAT_VISION_MODEL: str = os.getenv("GIGACHAT_VISION_MODEL", "GigaChat-2-Pro")
    GIGACHAT_CA_BUNDLE: str = os.getenv(
        "GIGACHAT_CA_BUNDLE",
        os.path.join(os.path.dirname(__file__), "assets", "certs", "russian_trusted_ca.pem"),
    )
    TEMP_DIR: str = os.path.join(os.path.dirname(__file__), "temp")
    OVERLAY_STATE: str = os.path.join(TEMP_DIR, "overlay_state.json")
    # В коде дефолт true (боевой голос Durandal). В .env.example — false,
    # чтобы новый пользователь стартовал на чистом edge-tts без rvc_env.
    USE_RVC: bool = os.getenv("USE_RVC", "true").lower() == "true"
    # Устройство RVC-демона: "cpu" или "cuda:0". CPU — дефолт с 2026-10-16:
    # под нагрузкой игры VRAM забит (10.6/12.2 ГБ), CUDA-демон встаёт на
    # загрузке rmvpe и каждая реплика идёт без конверсии; на CPU та же
    # модель (fp32) даёт тот же тембр за ~11-20с и разгружает видеокарту.
    RVC_DEVICE: str = os.getenv("RVC_DEVICE", "cpu").strip().lower()
    # Параметры цепочки RVC — в одном месте (tts.py и warmup в main.py
    # обязаны ехать одинаково, иначе греется другой путь, чем боевой).
    RVC_F0METHOD: str = "rmvpe"
    RVC_INDEX_RATE: float = 0.0
    RVC_PROTECT: float = 0.33
    RVC_RESAMPLE_SR: int = 24000
    RVC_RMS_MIX_RATE: float = 0.33

    TWITCH_TOKEN: str = os.getenv("TWITCH_TOKEN", "")
    TWITCH_REFRESH_TOKEN: str = os.getenv("TWITCH_REFRESH_TOKEN", "")
    TWITCH_CLIENT_ID: str = os.getenv("TWITCH_CLIENT_ID", "")
    TWITCH_CLIENT_SECRET: str = os.getenv("TWITCH_CLIENT_SECRET", "")
    TWITCH_BOT_ID: str = os.getenv("TWITCH_BOT_ID", "")
    TWITCH_CHANNEL_ID: str = os.getenv("TWITCH_CHANNEL_ID", "")
    TWITCH_CHANNEL: str = os.getenv("TWITCH_CHANNEL", "")
    CHAT_COOLDOWN: float = _env_float("CHAT_COOLDOWN", 3.0)

    # Голоса edge-tts по приоритету: "голос[:сдвиг_RVC]" через запятую.
    # Первый — основной российский голос (родное произношение); конкретный
    # голос у Microsoft периодически «замолкает» (сервис отдаёт пустой ответ,
    # NoAudioReceived) — бот молча переходит к следующему.
    # Второй — тоже родной русский (Svetlana), но женский: RVC транспонирует
    # его на октаву вниз. Мультиязычные голоса — последний резерв: по-русски
    # они говорят с лёгким акцентом и дают «кашу» после конверсии.
    TTS_VOICES: str = os.getenv(
        "TTS_VOICES",
        "ru-RU-DmitryNeural,ru-RU-SvetlanaNeural:-11,"
        "en-US-AndrewMultilingualNeural,en-US-BrianMultilingualNeural",
    )
    # Темп edge-tts: "-20%" — между обычной речью и театральной паузой.
    # Меняется в .env без правки кода: +0%, -10%, -15%, -20%, -25%...
    TTS_RATE: str = os.getenv("TTS_RATE", "-20%")
    # Пауза между предложениями, сек. 0 — синтезировать фразу целиком.
    TTS_PAUSE: float = _env_float("TTS_PAUSE", 0.45)

    @classmethod
    def llm_label(cls, vision: bool = False) -> str:
        """Провайдер + модель для логов: название модели зависит от провайдера,
        иначе в bot.log светится durandal-gemma при работе на GigaChat."""
        if cls.LLM_PROVIDER == "gigachat":
            model = cls.GIGACHAT_VISION_MODEL if vision else cls.GIGACHAT_MODEL
            return f"gigachat {model}"
        return f"ollama {cls.LLM_MODEL}"


# Валидация: бессмысленные значения молча убили бы бота (цикл 0 сек, <0 и т.д.)
if Config.COMMENT_INTERVAL < 10:
    Config.COMMENT_INTERVAL = 10
if Config.CHAT_COOLDOWN < 0:
    Config.CHAT_COOLDOWN = 0.0
if Config.MONITOR_INDEX < 0:
    Config.MONITOR_INDEX = 0
if Config.TTS_PAUSE < 0:
    Config.TTS_PAUSE = 0.0
if Config.TTS_PAUSE > 2.0:
    Config.TTS_PAUSE = 2.0
