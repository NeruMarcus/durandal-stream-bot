"""Durandal smoke check (песочница).

Запуск:  python check.py
Без сети, без токенов, без Twitch/RVC/edge-tts.
Проверяет структуру, синтаксис поведения чистой логики и overlay HTTP.

Exit 0 — всё ок / только предупреждения.
Exit 1 — есть FAIL.
"""

import importlib.util
import json
import os
import sys
import threading
import urllib.request
from http.server import HTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# Песочница обязана работать без сторонних зависимостей:
# подменяем отсутствующие dotenv/requests минимальными заглушками,
# чтобы чистая логика (config/personality/memory/overlay) тестировалась везде.
import types

if importlib.util.find_spec("dotenv") is None:
    _dotenv = types.ModuleType("dotenv")
    _dotenv.load_dotenv = lambda *a, **k: None
    sys.modules["dotenv"] = _dotenv

if importlib.util.find_spec("requests") is None:
    _req = types.ModuleType("requests")

    class _RequestException(Exception):
        pass

    class _HTTPError(_RequestException):
        def __init__(self, *a, response=None, **k):
            super().__init__(*a)
            self.response = response

    class _Timeout(_RequestException):
        pass

    class _ConnectionError(_RequestException):
        pass

    _exc = types.ModuleType("requests.exceptions")
    _exc.RequestException = _RequestException
    _exc.HTTPError = _HTTPError
    _exc.Timeout = _Timeout
    _exc.ConnectionError = _ConnectionError
    _req.exceptions = _exc

    def _down(*a, **k):
        raise _ConnectionError("requests не установлен (песочница без сети)")

    _req.post = _down
    _req.get = _down
    sys.modules["requests"] = _req
    sys.modules["requests.exceptions"] = _exc

PASS, FAIL, SKIP = [], [], []


def ok(name):
    PASS.append(name)
    print(f"  [PASS] {name}")


def fail(name, why):
    FAIL.append((name, why))
    print(f"  [FAIL] {name}: {why}")


def skip(name, why):
    SKIP.append((name, why))
    print(f"  [SKIP] {name}: {why}")


def has_module(name):
    if name in sys.modules and getattr(sys.modules[name], "__spec__", None) is None:
        return False  # наша заглушка песочницы, не настоящий пакет
    try:
        return importlib.util.find_spec(name) is not None
    except ValueError:
        return False


print("== 1. Структура файлов ==")
for p in [
    "main.py", "run_bot.py", "config.py", "core/personality.py", "overlay_server.py",
    "panel.py", "assets/panel.html",    "screen_capture.py", "rvc_convert.py", "rvc_daemon.py", "logger.py",
    "run.bat", "start.bat", "requirements.txt", ".env.example", ".gitignore",
    "README.md", "LICENSE",
    "docs/screenshots/overlay_speaking.png", "docs/screenshots/overlay_idle.png",
    "core/brain.py", "core/emotions.py", "core/memory.py", "core/llm.py",
    "core/ollama.py", "core/gigachat.py", "core/prompts.py", "core/session.py", "Modelfile",
    "prompts/scene.txt", "prompts/phrase.txt", "prompts/chat.txt",
    "prompts/fallbacks_vision.txt", "prompts/fallbacks_chat.txt",
    "twitch/chat.py", "voice/tts.py", "voice/audiofx.py",
    "assets/overlay.html", "assets/fonts/JetBrainsMono-Regular.ttf",
    "assets/certs/russian_trusted_ca.pem",
    "temp/.gitkeep", "auth_twitch.py",
]:
    if os.path.exists(os.path.join(ROOT, p)):
        ok(f"file:{p}")
    else:
        fail(f"file:{p}", "отсутствует")

print("== 2. requirements ==")
req_path = os.path.join(ROOT, "requirements.txt")
with open(req_path, encoding="utf-8") as f:
    req = f.read().lower()
for dep in ["imageio-ffmpeg", "python-dotenv", "requests", "pillow",
            "pywin32", "edge-tts", "twitchio"]:
    if dep in req:
        ok(f"req:{dep}")
    else:
        fail(f"req:{dep}", "нет в requirements.txt")

print("== 3. config/logger (чистая логика) ==")
try:
    from config import Config
    assert isinstance(Config.COMMENT_INTERVAL, int)
    assert Config.LLM_BASE_URL.startswith("http") and Config.LLM_MODEL
    assert (Config.RVC_DEVICE or "cpu").strip().lower() in ("cpu", "cuda", "cuda:0"), Config.RVC_DEVICE
    assert Config.RVC_F0METHOD == "rmvpe" and Config.RVC_INDEX_RATE == 0
    assert Config.RVC_PROTECT == 0.33 and Config.RVC_RESAMPLE_SR == 24000
    assert Config.RVC_RMS_MIX_RATE == 0.33
    assert Config.TTS_RATE == "-20%", Config.TTS_RATE
    assert Config.TTS_PAUSE == 0.0, Config.TTS_PAUSE
    assert isinstance(Config.OLLAMA_AUTOSTART, bool), Config.OLLAMA_AUTOSTART
    os.makedirs(Config.TEMP_DIR, exist_ok=True)
    ok("config: импорт + TEMP_DIR создаётся")
    ok("config: RVC-режим и параметры цепочки")
    ok("config: темп edge-tts -20% (TTS_RATE)")
    ok("config: пауза между предложениями отключена (TTS_PAUSE=0)")
except Exception as e:
    fail("config", str(e))

try:
    # Песочница обязана не пачкать продовый bot.log (раньше сюда писался
    # "check: logger ok", и строки check перемешивались с сессиями бота):
    # проверяем наличие файлового хендлера, но ничего не эмитим.
    import logging.handlers
    from logger import logger  # noqa: F401 — сам импорт уже проверка
    assert any(isinstance(h, logging.handlers.RotatingFileHandler)
               for h in logging.getLogger().handlers), "нет хендлера bot.log"
    ok("logger: файловый хендлер на месте (песочница в bot.log не пишет)")
    # Обещание выше надо держать: Twitch-фейки и TTS-тесты иначе сыплют
    # строки в продовый bot.log. Дальше по песочнице логи не нужны.
    logging.disable(logging.CRITICAL)
except Exception as e:
    fail("logger", str(e))

print("== 3b. core.llm: сбой LLM не молчит + выбор провайдера ==")
try:
    import core.llm as L
    import core.ollama as OL

    assert issubclass(L.LLMUnavailable, L.LLMError)
    assert issubclass(L.LLMTimeout, L.LLMError)
    assert issubclass(L.LLMHTTPError, L.LLMError)
    ok("llm: LLMError — общий предок (сервер/таймаут/HTTP)")

    assert callable(L.health) and callable(L.ensure_server)
    ok("llm: health/ensure_server есть (сторож сервера)")

    assert Config.LLM_PROVIDER in ("ollama", "gigachat"), Config.LLM_PROVIDER
    ok(f"llm: провайдер понятен ({Config.LLM_PROVIDER})")

    # Транспорт Ollama проверяем напрямую: под gigachat фасад ушёл бы в сеть.
    import requests as _rq
    _orig_post = _rq.post

    def _boom(*a, **k):
        raise _rq.exceptions.ConnectionError("нет сервера")

    _rq.post = _boom
    try:
        OL.chat([{"role": "user", "content": "x"}], "m", 5, 0.5, timeout=1)
        fail("ollama: закрытый сервер", "chat вернул без ошибки")
    except OL.LLMUnavailable:
        ok("ollama: закрытый сервер -> LLMUnavailable (а не молчаливый None)")
    finally:
        _rq.post = _orig_post

    from core import gigachat as GC

    _saved = Config.LLM_PROVIDER
    try:
        Config.LLM_PROVIDER = "ollama"
        assert L._backend() is OL
        Config.LLM_PROVIDER = "gigachat"
        assert L._backend() is GC
    finally:
        Config.LLM_PROVIDER = _saved
    ok("llm: фасад выбирает бэкенд по LLM_PROVIDER")

    label = Config.llm_label()
    assert label.startswith(("ollama ", "gigachat ")), label
    ok(f"llm: подпись модели для логов ({label})")
except Exception as e:
    fail("llm", f"{type(e).__name__}: {e}")

print("== 3c. GigaChat: 429 -> пауза, учёт токенов ==")
try:
    import requests as _rq

    from core import gigachat as G
    from core.llm import LLMQuotaExceeded

    _saved_quota = G._quota_blocked_until
    G._quota_blocked_until = 0.0
    try:
        class _Resp:
            status_code = 429

        class _HTTP429(_rq.exceptions.HTTPError):
            def __init__(self):
                super().__init__("429")
                self.response = _Resp()

        err = G._map_error(_HTTP429())
        assert isinstance(err, LLMQuotaExceeded), type(err)
        assert G.quota_blocked() > 0
        assert G.health() is False
        try:
            G.chat([{"role": "user", "content": "x"}], "m", 5, 0.5)
            fail("gigachat: 429", "chat не бросил исключение")
        except LLMQuotaExceeded:
            ok("gigachat: 429 -> пауза, health=False, в сеть не ходим")

        G._usage_day = ""
        G._usage_total = 0
        G._log_usage(False, "GigaChat-2", {"total_tokens": 100})
        G._log_usage(True, "GigaChat-2-Pro", {"total_tokens": 50})
        assert G._usage_total == 150, G._usage_total
        ok("gigachat: расход токенов суммируется за день")
    finally:
        G._quota_blocked_until = _saved_quota
        G._usage_day = ""
        G._usage_total = 0
except Exception as e:
    fail("gigachat_quota", f"{type(e).__name__}: {e}")

print("== 4. personality + core.emotions (без сети) ==")
try:
    import core.personality as P
    from core.emotions import EMOTION_OUT, parse_emotion

    t, emo = parse_emotion("[angry] Ты опять мимо")
    assert t and emo == "angry", (t, emo)
    ok("emotions: parse_emotion en")

    t2, emo2 = parse_emotion("[злой] Ты опять мимо")
    assert emo2 == "angry", (t2, emo2)
    ok("emotions: parse_emotion ru->en нормализация")

    t3, emo3 = parse_emotion("[насмешливый] Ну и дела")
    assert emo3 == "mocking", (t3, emo3)
    ok("emotions: ru->en насмешка")

    t4, _ = parse_emotion("(вздыхает) Ты опять мимо")
    assert not t4.startswith("("), t4
    ok("emotions: ремарки (…) вырезаны")

    t5, _ = parse_emotion("x" * 500)
    assert len(t5) <= 220, len(t5)
    ok("emotions: обрезка до 220")

    t6, emo6 = parse_emotion("[sarcastic]Без пробела")
    assert emo6 == "sarcastic" and t6 == "Без пробела", (t6, emo6)
    ok("emotions: тег без разделителя")

    t7, emo7 = parse_emotion("[чужое] текст")
    assert emo7 == "neutral" and not t7.startswith("["), (t7, emo7)
    ok("emotions: неизвестный тег не протекает в текст")

    t8, _ = parse_emotion("«Твоя меткость — подарок врагу.»")
    assert t8 == "Твоя меткость — подарок врагу.", t8
    ok("emotions: снятие обрамляющих кавычек")

    t9, emo9 = parse_emotion("[sarcastic] счёт [2:1] в твою пользу")
    assert emo9 == "sarcastic" and "[2:1]" in t9, (t9, emo9)
    ok("emotions: скобки в тексте целы, режется только эмоция-тег")

    t10, emo10 = parse_emotion("гнев: ты опять мимо")
    assert emo10 == "neutral" and t10 == "гнев: ты опять мимо", (t10, emo10)
    ok("emotions: тег без скобок — обычная фраза")

    t11, emo11 = parse_emotion("neutral Ты опять мимо")
    assert emo11 == "neutral" and t11 == "Ты опять мимо", (t11, emo11)
    t12, emo12 = parse_emotion("SARCASTIC: Ты опять мимо")
    assert emo12 == "sarcastic" and t12 == "Ты опять мимо", (t12, emo12)
    t13, emo13 = parse_emotion("Спокойно, раннер")
    assert "Спокойно" in t13 and emo13 == "neutral", (t13, emo13)
    ok("emotions: голый английский тег снимается, русское слово — нет")

    seen = set()
    for _ in range(25):
        text, emotion = P.generate_fallback()
        assert text, "пустой фолбек"
        assert emotion in EMOTION_OUT, f"эмоция {emotion!r} сломает overlay badge"
        seen.add(text)
    assert len(seen) > 3, "фолбеки не варьируются"
    ok(f"personality: generate_fallback x25, уникальных {len(seen)}, эмоции только en")
    _clean = P._sanitize_scene("Рюкзак 28 слотов, сумма $20k, скидка 50%.")
    assert "28" not in _clean and "$" not in _clean and "%" not in _clean, _clean
    assert "несколько" in _clean and "указана цена" in _clean and "указана доля" in _clean, _clean
    assert P._sanitize_scene("здание компании ACME") == "здание компании CyberAcme"
    assert P._sanitize_scene("CyberAcme и Acme") == "CyberAcme и CyberAcme"
    assert P._sanitize_scene("трубы Cyberacme") == "трубы CyberAcme"
    _slop = P._sanitize_scene("терминал UECS RZ-RD-BLUEPRINTS-MODELS-SYSTEMS-KEYPAD-TESTING")
    assert "BLUEPRINTS" not in _slop and "стилизованная надпись" in _slop, _slop
    assert P._sanitize_scene("KKV-XD12B") == "KKV-XD несколько B"
    _word_price = P._sanitize_scene("Костюм стоимостью около семнадцати тысяч единиц валюты")
    assert "семнадцати" not in _word_price and "указана цена" in _word_price, _word_price
    assert "два врага" in P._sanitize_scene("два врага и один выход"), "числовые слова вне цен не тронуты"
    _lvl = P._sanitize_scene("Указан уровень улучшения – двадцать седьмой.")
    assert "двадцать" not in _lvl and "несколько" in _lvl, _lvl
    assert P._unbalanced_quotes('Уранус", ночь') and not P._unbalanced_quotes('"жив" или "мёртв"')
    ok("personality: числа, цены словами, HUD-слоп, Acme чистятся, непарные кавычки ловятся")
except Exception as e:
    fail("personality", f"{type(e).__name__}: {e}")

print("== 4b. personality: фильтры фраз (чистая логика) ==")
try:
    import core.personality as P2

    assert P2._strip_detail_line("KAD: ГЕЙМПЛЕЙ — бежит\nРаннер идёт в болото") == "Раннер идёт в болото"
    assert P2._strip_detail_line("KAD: одно") == "KAD: одно"
    ok("filters: служебная строка сцены срезается, чистая фраза цела")

    s = P2._strip_leading_screen_text('"Бийша ботов убициа" — раннеры идут в болото')
    assert s == "Раннеры идут в болото", s
    q = P2._strip_leading_screen_text('"[mocking] Ты опять мимо"')
    assert q == "[mocking] Ты опять мимо", q
    ok("filters: обрывок надписи срезан, кавычки формата раскрыты")

    assert P2._decrutch("жалкая попытка провалилась") == "Попытка провалилась"
    assert P2._decrutch("Приветствую, смертный.") == "Приветствую, обречённый."
    d2 = P2._decrutch("твои потуги жалки")
    assert "жалк" not in d2.lower() and not P2._CRUTCH_RE.search(d2), d2
    ok("filters: костыль-прилагательное срезано, сказуемое заменено без остатка")

    t = "Опять эти стереотипы?"
    assert P2._OPEN_RE.search(t)
    trimmed = P2._capitalize_first(P2._OPEN_DROP_RE.sub("", t).strip())
    assert trimmed == "Эти стереотипы?", trimmed
    assert P2._capitalize_first("[mocking] опять ты") == "[mocking] Опять ты"
    assert P2._capitalize_first("neutral опять ты") == "neutral Опять ты"
    ok("filters: запрещённый зачин срезается, заглавная возвращается (тег цел)")

    assert P2._NUMBER_RE.search("здоровье сто процентов")
    assert not P2._NUMBER_RE.search("остался 1 магазин")
    assert P2._FAIL_RE.search("мой милый друг")
    assert P2._FAIL_RE.search("что за представление")
    assert not P2._FAIL_RE.search("представление о долге")
    assert P2._FAKE_MEMORY_RE.search("Заводская стена хранит ваши тайны")
    assert P2._FAKE_MEMORY_RE.search("Метрополитен помнит предшественников")
    assert not P2._FAKE_MEMORY_RE.search("Раннер стоит возле стены завода")
    assert P2._PARTICIPLE_OPEN_RE.search("Стоящий перед выбором — хуже мёртвого тела.")
    assert not P2._PARTICIPLE_OPEN_RE.search("Раннер стоит возле двери.")
    ok("filters: цифры HUD, чужие интонации и память стен ловятся, одиночные цифры целы")

    assert P2._is_russian("Дробовик Reload+ — твой выбор.")
    assert not P2._is_russian("Chatting in your microcosmos while I watch you die?")
    ok("filters: английская фраза распознаётся, латинские имена не мешают")

    marker = "аудит зетта квикс маркер болото"
    P2._remember(marker)
    assert P2._dedup(marker) is False
    assert P2._dedup("неон квиксильва зонтик параллакс") is True
    P2._remember("Заводская стена хранит ваши тайны дольше, чем заслуживаете.")
    assert P2._dedup("Стена хранит тайны долго, ночь — бесконечно.") is False
    P2._remember("Спиной к опасности — элегантный подход. Город далеко, враг ближе.")
    assert P2._dedup("Спиной к опасности — мудрое решение для тех, кому нечего защищать.") is False
    P2._remember("[mocking] тестовая пометка")
    assert "[" not in P2._recent_texts(1)[0]
    ok("filters: дедуп ловит повтор и общий образ, remember хранит без тега")
except Exception as e:
    fail("filters", f"{type(e).__name__}: {e}")

print("== 4c. prompts: тексты и банки заготовок ==")
try:
    from core.prompts import (
        _CHAT_FALLBACKS,
        _CHAT_SYSTEM,
        _PHRASE_SYSTEM,
        _QUICK_FALLBACKS,
        _SCENE_SYSTEM,
    )

    for name, text in (("scene", _SCENE_SYSTEM), ("phrase", _PHRASE_SYSTEM),
                       ("chat", _CHAT_SYSTEM)):
        assert len(text) > 200, f"{name}: промпт подозрительно короткий"
    ok("prompts: три системных промпта на месте")

    assert "ТИП: описание" in _SCENE_SYSTEM
    assert "Ответ из одного слова" in _SCENE_SYSTEM
    assert "Twitch Studio" in _SCENE_SYSTEM and "VS Code" in _SCENE_SYSTEM and "Steam" in _SCENE_SYSTEM
    ok("prompts: сцена требует описание, а не одно слово-тип; не-игровые окна перечислены")
    assert "не угадывай" in _SCENE_SYSTEM and "имя игрока" in _SCENE_SYSTEM
    ok("prompts: сцена не угадывает названия и не путает ник с экипировкой")
    assert "Рассуждение без конкретной детали" in _PHRASE_SYSTEM
    assert "Не добавляй капитана" in _PHRASE_SYSTEM
    ok("prompts: фраза требует деталь и не выдумывает сюжет")
    assert "Лут — это добыча" in _PHRASE_SYSTEM
    assert "Другие теги" in _PHRASE_SYSTEM
    assert "угроза чаще calm или mocking" in _PHRASE_SYSTEM
    assert "без повода" in _CHAT_SYSTEM
    ok("prompts: лут не путается с луком, лишние теги и злая угроза закрыты")
    assert "Escape will make me God" in _PHRASE_SYSTEM
    assert "вынеси по нему приговор" in _PHRASE_SYSTEM
    assert "наёмник корпораций" in _PHRASE_SYSTEM
    assert "Arachne" in _SCENE_SYSTEM and "NuCaloric" in _SCENE_SYSTEM
    ok("prompts: лор 2026 и оценка действий раннера на месте")
    assert "К раннеру обращайся «вы»" in _PHRASE_SYSTEM
    assert "Прошлые реплики в запросе даны только чтобы не повторяться" in _PHRASE_SYSTEM
    ok("prompts: фраза на «вы» и не тащит детали прошлого кадра")
    assert "2–3 короткими предложениями" in _PHRASE_SYSTEM
    assert "философский вывод" in _PHRASE_SYSTEM
    ok("prompts: 2–3 суждения с паузами под живую подачу")
    assert "МАНЕРА ОРИГИНАЛА" in _PHRASE_SYSTEM
    assert "бегун" in _PHRASE_SYSTEM and "Прошу прощения, напомните" in _PHRASE_SYSTEM
    assert "Вы человек, да?" in _PHRASE_SYSTEM
    assert "Говори зрителю «вы»" in _CHAT_SYSTEM
    ok("prompts: манера русского дубля (бегун, вежливость, вопрос, угроза)")
    assert "Капс, слипшиеся слова" in _SCENE_SYSTEM
    assert "Никогда не цитируй надписи интерфейса" in _PHRASE_SYSTEM
    assert "Не выдумывай метаморфозы" in _PHRASE_SYSTEM
    assert "Не переименовывай объекты" in _PHRASE_SYSTEM
    assert "Не придумывай объектам профессии" in _PHRASE_SYSTEM
    assert "Не переделывай странные названия" in _PHRASE_SYSTEM
    assert "Не приписывай зданиям, станциям" in _PHRASE_SYSTEM
    assert "без канцелярита и причастных оборотов" in _PHRASE_SYSTEM
    assert "псевдофилософии" in _PHRASE_SYSTEM
    assert "не переноси из них детали" in _PHRASE_SYSTEM
    assert "Не расшифровывай и не обыгрывай аббревиатуры" in _PHRASE_SYSTEM
    assert "аббревиатуры и латинские имена" in _SCENE_SYSTEM
    assert "Acme — это CyberAcme" in _PHRASE_SYSTEM
    assert "NuCaloric, Traxus, Sekiguchi" in _PHRASE_SYSTEM
    assert "Корпорацию Acme пиши полностью — CyberAcme" in _SCENE_SYSTEM
    assert "не транслитерируй" in _SCENE_SYSTEM
    assert "Последнее предложение — не ярлык" in _PHRASE_SYSTEM
    assert "Не ставь sarcastic больше чем в половине" in _PHRASE_SYSTEM
    ok("prompts: защита от HUD-мусора, метаморфоз, переименований, Acme и финальный тезис")
    assert "Смертным" not in _PHRASE_SYSTEM, "пример нарушает собственный запрет"
    assert "идиот" in _PHRASE_SYSTEM and "идиот" in _CHAT_SYSTEM
    assert "статуя" in _PHRASE_SYSTEM
    ok("prompts: пример не спорит с запретами, грубость и «статуя» закрыты")
    assert "не «восемь тысяч»" in _PHRASE_SYSTEM
    assert "указана цена" in _SCENE_SYSTEM
    ok("prompts: цены не называются словами — нет ложных отбраковок")
    assert "emotion" in _PHRASE_SYSTEM and "emotion" in _CHAT_SYSTEM
    ok("prompts: формат ответа задан в сцене и обеих ролях")

    assert len(_QUICK_FALLBACKS) >= 30, len(_QUICK_FALLBACKS)
    assert len(_CHAT_FALLBACKS) >= 5, len(_CHAT_FALLBACKS)
    assert not set(_QUICK_FALLBACKS) & set(_CHAT_FALLBACKS)
    _fb = " " + " ".join(_QUICK_FALLBACKS).lower() + " "
    _cb = " " + " ".join(_CHAT_FALLBACKS).lower() + " "
    for _bad in (" ты ", " твой", " твоя", " твое", " твои", " тебя", " тебе", " тобой"):
        assert _bad not in _fb, _bad
        assert _bad not in _cb, _bad
    ok(f"prompts: заготовки раздельные ({len(_QUICK_FALLBACKS)} кадр / "
       f"{len(_CHAT_FALLBACKS)} чат) и на «вы»")

    import core.prompts as _Pmod

    _orig_load = _Pmod._load_prompt
    _scene_before = _Pmod._SCENE_SYSTEM

    def _bad_load(name):
        if name == "phrase.txt":
            raise RuntimeError("boom")
        return "NEW"

    _Pmod._load_prompt = _bad_load
    try:
        try:
            _Pmod.reload()
            fail("prompts: атомарный reload", "reload не упал на битом файле")
        except RuntimeError:
            pass
        assert _Pmod._SCENE_SYSTEM == _scene_before
        ok("prompts: reload не применяет половину файлов при ошибке")
    finally:
        _Pmod._load_prompt = _orig_load
except Exception as e:
    fail("prompts", f"{type(e).__name__}: {e}")

print("== 4d. сцена: короткий ответ переспрашивается один раз ==")
try:
    import core.llm as _llm
    import core.personality as _P

    _orig_chat = _llm.chat
    _calls = []

    def _scripted(responses):
        def _fake(*a, **k):
            _calls.append(1)
            return responses[min(len(_calls) - 1, len(responses) - 1)]
        return _fake

    try:
        _llm.chat = _scripted([
            "Меню",
            "МЕНЮ: открыт список оболочек, в центре манекен, внизу кнопка.",
        ])
        _calls.clear()
        _d = _P._describe_scene("x")
        assert len(_calls) == 2, _calls
        assert _d and len(_d.split()) >= 4, _d
        ok("сцена: одно слово -> переспрос -> описание")

        _llm.chat = _scripted(["СМЕРТЬ", "СМЕРТЬ"])
        _calls.clear()
        _d = _P._describe_scene("x")
        assert len(_calls) == 2, _calls
        assert _d == "СМЕРТЬ", _d
        ok("сцена: дважды коротко -> берём как есть, без зацикливания")

        _llm.chat = _scripted([
            "МЕНЮ: открыт экран арсенала, слева список, в центре манекен.",
        ])
        _calls.clear()
        _P._describe_scene("x")
        assert len(_calls) == 1, _calls
        ok("сцена: нормальное описание -> без лишнего запроса")

        _llm.chat = _scripted([
            '[sarcastic] "ОК"? ОК"? Значит ли это, что ваша жизнь требует подтверждения?',
        ])
        _res = _P._phrase_from_scene("ГЕЙМПЛЕЙ: дверь с надписью ОК")
        assert _res and "ОК" not in str(_res) and "подтверждения" in str(_res), _res
        ok("фраза: два обрывка надписи подряд срезаются, непарная кавычка не остаётся")
    finally:
        _llm.chat = _orig_chat
except Exception as e:
    fail("scene_retry", f"{type(e).__name__}: {e}")

print("== 4e. session: счётчики и факты для промпта ==")
try:
    from core.session import SessionMemory, scene_type

    assert scene_type("МЕНЮ: список") == "menu"
    assert scene_type("MENЮ: список") == "menu"
    assert scene_type("ГАЙМПЛЕЙ: бежит") == "gameplay"
    assert scene_type("СМЕРТЬ") == "death"
    assert scene_type("ЗАГРУЗКА: полоса") == "loading"
    assert scene_type("непонятно") == ""
    ok("session: метки меню/геймплей/смерть/загрузка, включая латиницу")

    m = SessionMemory()
    m.observe("ГЕЙМПЛЕЙ: бежит")
    m.observe("СМЕРТЬ: погиб")
    m.observe("СМЕРТЬ: погиб")
    assert m.deaths == 1, m.deaths
    m.observe("ГЕЙМПЛЕЙ: снова")
    m.observe("МЕНЮ: панель")
    m.observe("МЕНЮ: панель")
    assert m.menus == 1, m.menus
    m.observe("МЕНЮ: эвакуация ждёт")
    assert m.evacuations == 1, m.evacuations
    line = m.prompt_line()
    assert "смертей — 1" in line and "эвакуац" in line, line
    ok("session: смерть не двоится, меню не двоится, факты в строке")
except Exception as e:
    fail("session", f"{type(e).__name__}: {e}")

print("== 5. core.memory / brain parsing ==")
try:
    from core.memory import DialogueMemory
    m = DialogueMemory(maxlen=5)
    for i in range(7):
        m.add_user(f"msg {i}")
    assert len(m.get_context(20)) == 5
    assert len(m.get_context(2)) == 2
    ok("memory: deque maxlen + окно")
except Exception as e:
    fail("memory", str(e))

try:
    from core.brain import Brain  # noqa: F401 — сам импорт уже проверка
    ok("brain: импорт модуля (без сети)")
except Exception as e:
    if "No module" in str(e):
        skip("brain", str(e))
    else:
        fail("brain", f"{type(e).__name__}: {e}")

print("== 5b. brain: чат тоже чистит слова-костыли ==")
try:
    import asyncio as _asyncio

    import core.llm as _llm
    from core.brain import Brain as _Brain
    from core.prompts import _CHAT_FALLBACKS as _CF
    from core.prompts import _CHAT_SYSTEM as _CS

    _orig_chat = _llm.chat
    _llm.chat = lambda *a, **k: "[mocking] Твоя игра — жалкое подобие тактики."
    try:
        _chat_text, _chat_emo = _asyncio.run(_Brain().generate(_CS, "Zed: тест"))
    finally:
        _llm.chat = _orig_chat
    assert "жалк" not in _chat_text.lower(), _chat_text
    assert _chat_emo == "mocking", _chat_emo
    ok("brain: костыль вычищается и в чате, эмоция сохраняется")

    _llm.chat = lambda *a, **k: "[sarcastic] Chatting while I watch you die?"
    try:
        _en_text, _ = _asyncio.run(_Brain().generate(_CS, "Zed: тест"))
    finally:
        _llm.chat = _orig_chat
    assert _en_text in _CF, _en_text
    ok("brain: английский ответ -> русская заготовка")
except Exception as e:
    fail("brain_filters", f"{type(e).__name__}: {e}")

print("== 5c. run_bot: бэкофф и защита от крэш-лупа ==")
try:
    from run_bot import after_exit

    assert after_exit(5, 0) == (1, 5.0)
    assert after_exit(5, 1) == (2, 15.0)
    assert after_exit(5, 2) == (3, 30.0)
    assert after_exit(5, 3) == (4, 60.0)
    assert after_exit(5, 4)[1] is None
    assert after_exit(120, 3) == (0, 5.0)
    ok("run_bot: короткие падения -> бэкофф, длинная сессия -> сброс, 5 подряд -> стоп")
except Exception as e:
    fail("run_bot", f"{type(e).__name__}: {e}")

print("== 6. overlay HTTP (локально, эфемерный порт) ==")
try:
    import overlay_server as O

    # Свой state-файл: тест не должен зависеть от того, что бот оставил в temp
    # (и не должен портить его).
    _state = os.path.join(ROOT, "temp", "_check_state.json")
    _saved_state = O._STATE_PATH
    O._STATE_PATH = _state
    with open(_state, "w", encoding="utf-8") as f:
        json.dump({"text": "проверка", "emotion": "calm", "speaking": False,
                   "energy": 0.0, "chat": True, "timestamp": 0},
                  f, ensure_ascii=False)
    srv = HTTPServer(("127.0.0.1", 0), O._Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/state", timeout=5) as r:
            data = json.loads(r.read().decode())
            assert "text" in data and "emotion" in data
            for k in ("speaking", "energy", "timestamp", "chat"):
                assert k in data, f"в /state нет {k}"
            assert isinstance(data["chat"], bool), data["chat"]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/overlay", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert "DURANDAL" in html and "emotion-badge" in html
            for marker in ("TRANSMITTING // VOICE", 'class="cursor"',
                           'id="status"', 'id="eq"', "LISTENING // SIGNAL",
                           "chatEnabled", "SIGNAL LOST"):
                assert marker in html, f"нет {marker}"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/font", timeout=5) as r:
            assert "font" in r.headers.get("Content-Type", ""), r.headers.get("Content-Type")
            assert len(r.read()) > 1000, "шрифт подозрительно мал"

        def _post(path, payload):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode())

        while not O.command_queue.empty():
            O.command_queue.get_nowait()
        assert _post("/say", {"text": "тестовая фраза"}).get("queued")
        assert O.command_queue.qsize() == 1
        O.command_queue.get_nowait()
        assert _post("/prompts/reload", {}).get("reloaded")
        ok("overlay: /say + /prompts/reload (команды панели)")
    finally:
        srv.shutdown()
        O._STATE_PATH = _saved_state
        try:
            os.remove(_state)
        except OSError:
            pass
    ok(f"overlay: /state + /overlay + /font отвечают (порт {port})")
    ok("overlay: терминал (печать/статус/эквалайзер) на месте")
except Exception as e:
    fail("overlay", f"{type(e).__name__}: {e}")

print("== 6a. panel: API статуса, промптов, лога и HTML ==")
try:
    import panel as P

    srv_p = HTTPServer(("127.0.0.1", 0), P._Handler)
    port_p = srv_p.server_address[1]
    threading.Thread(target=srv_p.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port_p}/api/status", timeout=5) as r:
            d = json.loads(r.read().decode())
            assert "online" in d and "state" in d
            assert "managed" in d and "pid" in d
            assert P._pid_alive(os.getpid()) is True
            assert P._pid_alive(0) is False
        with urllib.request.urlopen(f"http://127.0.0.1:{port_p}/api/prompts", timeout=5) as r:
            d = json.loads(r.read().decode())
            assert "scene.txt" in d["files"], d["files"].keys()
            assert "emotion" in d["files"]["phrase.txt"]
            assert d["files"]["scene.txt"].strip()
        with urllib.request.urlopen(f"http://127.0.0.1:{port_p}/api/log?lines=5", timeout=5) as r:
            assert isinstance(json.loads(r.read().decode()).get("text"), str)
        with urllib.request.urlopen(f"http://127.0.0.1:{port_p}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert "DURANDAL // CONTROL" in html and "promptText" in html
            for marker in ("startBtn", "stopBtn", "restartBtn", "botAction"):
                assert marker in html, f"нет {marker}"
    finally:
        srv_p.shutdown()
    ok(f"panel: статус, промпты, лог, HTML (порт {port_p})")
except Exception as e:
    fail("panel", f"{type(e).__name__}: {e}")

print("== 6b. main._rms_envelope (из AST, без импорта main) ==")
try:
    import array as _array
    import ast as _ast
    import math as _math
    import struct as _struct
    import wave as _wave
    _src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    _fn = next(n for n in _ast.parse(_src).body
               if isinstance(n, _ast.FunctionDef) and n.name == "_rms_envelope")
    _ns = {"array": _array, "math": _math, "wave": _wave}
    exec(compile(_ast.Module(body=[_fn], type_ignores=[]), "main.py", "exec"), _ns)
    _rms = _ns["_rms_envelope"]
    _wav = os.path.join(ROOT, "temp", "_check_rms.wav")
    with _wave.open(_wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(_struct.pack("<16000h", *([0] * 4000 + [10000] * 4000
                                                + [0] * 4000 + [3000] * 4000)))
    try:
        _env = _rms(_wav)
        assert _env and all(0.0 <= v <= 1.0 for v in _env), _env
        assert max(_env) == 1.0 and min(_env) < 0.6, _env
        ok(f"rms_envelope: пик 1.0, тишина ниже (кадров {len(_env)})")
    finally:
        os.remove(_wav)
    # Стерео: сигнал только в правом канале. Старый срез [::2] брал левый
    # (тишину) и возвращал [] — эквалайзер молчал.
    with _wave.open(_wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(_struct.pack("<hh", 0, 8000) * 8000)
    try:
        _env = _rms(_wav)
        assert _env and max(_env) == 1.0, _env
        ok("rms_envelope: стерео — каналы смешиваются, правый не теряется")
    finally:
        os.remove(_wav)
    with _wave.open(_wav, "wb") as w:  # 8 бит не поддерживаем
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(bytes(8000))
    try:
        assert _rms(_wav) == []
        ok("rms_envelope: 8-битный wav -> []")
    finally:
        os.remove(_wav)
    assert _rms(os.path.join(ROOT, "temp", "нет_такого.wav")) == []
    ok("rms_envelope: битый путь -> []")
except Exception as e:
    fail("rms_envelope", f"{type(e).__name__}: {e}")

print("== 6b. Кэш TTS: ключ различает голос и устройство ==")
try:
    from voice.tts import _cache_path, _cache_tag, _parse_voices

    assert _cache_tag("привет", "ru-RU-DmitryNeural") != _cache_tag(
        "привет", "en-US-AndrewMultilingualNeural"
    )
    ok("cache_tag: смена голоса -> другой ключ (старое произношение не доигрывается)")

    assert _cache_tag("a", "v") == _cache_tag("a", "v")
    ok("cache_tag: детерминирован")
    import inspect
    from voice import tts as _tts
    from voice.tts import _rate_param, _split_sentences
    assert _rate_param("0%") == "+0%" and _rate_param("-25%") == "-25%"
    assert _rate_param("+10%") == "+10%"
    assert _split_sentences("A. B? C!") == ["A.", "B?", "C!"]
    assert _split_sentences("Одна фраза") == ["Одна фраза"]
    assert _split_sentences("Это т.е. пример. Дальше — текст.") == [
        "Это т.е. пример.", "Дальше — текст."
    ]
    assert "Config.TTS_RATE" in inspect.getsource(_tts._edge_save)
    assert "Config.TTS_RATE" in inspect.getsource(_tts._cache_tag)
    assert "loudnorm" in inspect.getsource(_tts._apply_fx)
    ok("tts: темп из Config.TTS_RATE, паузы по предложениям, loudnorm")

    assert [v for v, _ in _parse_voices("one,two,three")] == ["one", "two", "three"]
    assert _parse_voices("ru-RU-SvetlanaNeural:-11") == [("ru-RU-SvetlanaNeural", -11)]
    ok("parse_voices: порядок сохраняется, сдвиг RVC читается")

    _prev = Config.RVC_DEVICE
    try:
        Config.RVC_DEVICE = "cpu"
        _cpu = _cache_path("t", 1)
        Config.RVC_DEVICE = "cuda:0"
        _cuda = _cache_path("t", 1)
    finally:
        Config.RVC_DEVICE = _prev
    assert _cpu != _cuda
    ok("cache_path: устройство RVC -> разный файл")
except Exception as e:
    fail("cache_tag", f"{type(e).__name__}: {e}")

print("== 6b2. TTS: цепочка голосов не оставляет эфир без звука ==")
try:
    import asyncio as _asyncio
    import hashlib as _hashlib
    import wave as _wv
    from pathlib import Path as _Path

    import voice.tts as _tts

    def _write_quiet(path):
        with _wv.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x00" * 2400)

    _cache = _Path(ROOT) / "temp" / "_check_tts_cache"
    _quiet = _Path(ROOT) / "temp" / "_check_tts.wav"
    _write_quiet(str(_quiet))
    _saved = (_tts._VOICES, _tts._CACHE_DIR, _tts._edge_save, _tts._post_process)
    _saved_blocks = dict(_tts._voice_blocked_until)
    _text_ok = "проверка цепочки голосов"
    _text_dead = "проверка полной тишины"
    _text_skip = "фраза после отказа голоса"
    _created = [
        _Path(ROOT) / "temp" / f"tts_{_hashlib.md5(t.encode()).hexdigest()[:8]}.wav"
        for t in (_text_ok, _text_dead, _text_skip)
    ]
    try:
        _tts._VOICES = [("voice-a", 1), ("voice-b", 1)]
        _tts._CACHE_DIR = _cache
        _tts._voice_blocked_until.clear()
        calls = []

        async def _fake_edge(text, path, voice="x"):
            calls.append(voice)
            if voice == "voice-a":
                raise RuntimeError("NoAudioReceived")
            _write_quiet(path)

        _tts._edge_save = _fake_edge
        _tts._post_process = lambda raw, f0: (str(_quiet), True)

        out = _asyncio.run(_tts.text_to_speech(_text_ok))
        assert out and os.path.exists(out), "нет файла на выходе"
        assert calls == ["voice-a", "voice-a", "voice-b"], calls
        ok("tts: голос A молчит -> 2 попытки -> голос B, звук есть")

        calls.clear()
        out2 = _asyncio.run(_tts.text_to_speech(_text_ok))
        assert out2 and not calls, f"кэш не сработал, вызовы: {calls}"
        ok("tts: повтор фразы -> кэш, без edge-tts")
        _created.append(_Path(out2))

        calls.clear()
        out3 = _asyncio.run(_tts.text_to_speech(_text_skip))
        assert calls == ["voice-b"], f"мёртвый голос не на паузе: {calls}"
        ok("tts: мёртвый голос на паузе, следующая фраза без таймаутов")
        _created.append(_Path(out3))

        _tts._VOICES = [("voice-a", 1)]
        calls.clear()

        async def _always_fail(text, path, voice="x"):
            calls.append(voice)
            raise RuntimeError("NoAudioReceived")

        _tts._edge_save = _always_fail
        try:
            _asyncio.run(_tts.text_to_speech(_text_dead))
            fail("tts: все голоса молчат", "исключение не брошено (тишина)")
        except RuntimeError:
            ok("tts: все голоса молчат -> RuntimeError, а не молчаливый выход")
        assert calls == ["voice-a", "voice-a"], calls
    finally:
        (_tts._VOICES, _tts._CACHE_DIR,
         _tts._edge_save, _tts._post_process) = _saved
        _tts._voice_blocked_until.clear()
        _tts._voice_blocked_until.update(_saved_blocks)
        for p in _created + [_quiet]:
            try:
                os.remove(p)
            except OSError:
                pass
        if _cache.exists():
            for f in _cache.iterdir():
                try:
                    f.unlink()
                except OSError:
                    pass
            try:
                _cache.rmdir()
            except OSError:
                pass
except Exception as e:
    fail("tts_chain", f"{type(e).__name__}: {e}")

print("== 6b3. TTS: после отказа RVC — пауза, а не таймаут на каждой фразе ==")
try:
    import wave as _wv2

    import rvc_convert as _rvc
    import voice.tts as _tts2

    _wav = os.path.join(ROOT, "temp", "_check_rvc.wav")
    with _wv2.open(_wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 2400)

    _saved = (Config.USE_RVC, _tts2._rvc_blocked_until,
              _tts2._to_24k, _tts2._apply_fx, _rvc.rvc_convert)
    _calls = []

    def _boom(*a, **k):
        _calls.append(1)
        raise RuntimeError("RVC daemon не отвечает")

    try:
        Config.USE_RVC = True
        _tts2._rvc_blocked_until = 0.0
        _tts2._to_24k = lambda p: p
        _tts2._apply_fx = lambda p: p
        _rvc.rvc_convert = _boom

        out1, conv1 = _tts2._post_process(_wav, 1)
        out2, conv2 = _tts2._post_process(_wav, 1)
        assert out1 and out2, (out1, out2)
        assert conv1 is False and conv2 is False, (conv1, conv2)
        assert len(_calls) == 1, f"демон дёрнули {len(_calls)} раз(а) вместо 1"
        ok("tts: отказ RVC -> пауза, следующая фраза не ждёт таймаут")
    finally:
        (Config.USE_RVC, _tts2._rvc_blocked_until,
         _tts2._to_24k, _tts2._apply_fx, _rvc.rvc_convert) = _saved
        try:
            os.remove(_wav)
        except OSError:
            pass
except Exception as e:
    fail("rvc_cooldown", f"{type(e).__name__}: {e}")

print("== 6b4. prepare_voice: находит вступление перед речью ==")
try:
    import math as _math2
    import struct as _struct2
    import wave as _wave2

    from tools.prepare_voice import speech_onset

    _wav2 = os.path.join(ROOT, "temp", "_check_onset.wav")
    _rate = 16000

    def _tone(seconds):
        n = int(_rate * seconds)
        return _struct2.pack(
            f"<{n}h", *[int(8000 * _math2.sin(2 * _math2.pi * 300 * i / _rate)) for i in range(n)]
        )

    with _wave2.open(_wav2, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_rate)
        # 0.5с «оповещение», 0.6с пауза, 1.0с «речь»
        w.writeframes(_tone(0.5) + b"\x00\x00" * int(_rate * 0.6) + _tone(1.0))
    try:
        _onset, _total = speech_onset(_wav2)
        assert _onset is not None and 1.0 <= _onset <= 1.3, _onset
        ok(f"prepare_voice: вступление найдено ({_onset:.2f}с)")
    finally:
        os.remove(_wav2)
except Exception as e:
    fail("prepare_voice", f"{type(e).__name__}: {e}")

print("== 6b5. TTS: основной голос проверяется на старте ==")
try:
    import asyncio as _aio3

    import voice.tts as _t3

    _saved3 = (_t3._VOICES, dict(_t3._voice_blocked_until), _t3._edge_save)
    _t3._VOICES = [("voice-a", 1), ("voice-b", 1)]
    _t3._voice_blocked_until.clear()

    async def _probe_fail(text, path, voice="x"):
        raise RuntimeError("dead")

    async def _probe_ok(text, path, voice="x"):
        with open(path, "wb") as f:
            f.write(b"x")

    try:
        _t3._edge_save = _probe_fail
        _aio3.run(_t3.probe_primary_voice())
        assert "voice-a" in _t3._voice_blocked_until
        _t3._voice_blocked_until.clear()
        _t3._edge_save = _probe_ok
        _aio3.run(_t3.probe_primary_voice())
        assert "voice-a" not in _t3._voice_blocked_until
        assert not os.path.exists(str(_t3._SELF_DIR / "temp" / "_voice_probe.mp3"))
        ok("tts: мёртвый основной голос блокируется на старте, живой — нет")
    finally:
        _t3._VOICES, _t3._edge_save = _saved3[0], _saved3[2]
        _t3._voice_blocked_until.clear()
        _t3._voice_blocked_until.update(_saved3[1])
except Exception as e:
    fail("voice_probe", f"{type(e).__name__}: {e}")

print("== 6c. screen_capture: заголовок окна (комментируем только игру) ==")
try:
    import screen_capture as _sc_title

    assert _sc_title.title_matches("Marathon", "Marathon")
    assert _sc_title.title_matches("Marathon Beta", "marathon"), "регистр"
    assert not _sc_title.title_matches("Discord", "Marathon"), "чужое окно"
    assert _sc_title.title_matches("", "Marathon"), "нет заголовка — не блокируем"
    assert _sc_title.title_matches("Discord", ""), "пустой фильтр — любой экран"
    ok("foreground: игра на переднем плане vs чужое окно")
except Exception as e:
    fail("foreground", f"{type(e).__name__}: {e}")

print("== 6d. screen_capture: детектор смены кадра (dhash) ==")
try:
    if not has_module("PIL"):
        skip("dhash", "PIL не установлен в этом интерпретаторе")
    else:
        from PIL import Image as _PILImage, ImageDraw as _IDraw
        import screen_capture as _sc

        _a = os.path.join(ROOT, "temp", "_dhash_a.png")
        _b = os.path.join(ROOT, "temp", "_dhash_b.png")
        _sc._last_hash = None
        try:
            _img_a = _PILImage.new("RGB", (64, 64), "white")
            _d = _IDraw.Draw(_img_a)
            for _y in range(8):
                for _x in range(8):
                    if (_x + _y) % 2 == 0:
                        _d.rectangle([_x * 8, _y * 8, _x * 8 + 7, _y * 8 + 7], fill="black")
            _img_a.save(_a)
            _PILImage.new("RGB", (64, 64), "white").save(_b)

            assert _sc._dhash(_PILImage.open(_a)) != _sc._dhash(_PILImage.open(_b)), \
                "шахматка и белый лист дали один хэш"
            ok("dhash: разные кадры -> разный хэш")

            assert _sc.is_unchanged(_a) is False, "первый кадр не может быть 'тот же'"
            assert _sc.is_unchanged(_a) is True, "повтор того же кадра -> True"
            assert _sc.is_unchanged(_b) is False, "другой кадр -> False"
            ok("dhash: первый False, повтор True, другой False")
        finally:
            _sc._last_hash = None
            for _p in (_a, _b):
                try:
                    os.remove(_p)
                except OSError:
                    pass
except Exception as e:
    fail("dhash", f"{type(e).__name__}: {e}")

print("== 7. Опциональные зависимости (SKIP = нет в этом python) ==")
for mod, label in [
    ("requests", "LLM cloud"),
    ("PIL", "скриншоты"),
    ("edge_tts", "TTS"),
    ("twitchio", "Twitch чат"),
    ("imageio_ffmpeg", "ffmpeg"),
]:
    if has_module(mod):
        ok(f"dep:{label} ({mod}) установлен")
    else:
        skip(f"dep:{label} ({mod})", "не установлен в этом интерпретаторе")

print("== 8. Twitch v3 (фейковые события, без сети) ==")
try:
    import asyncio
    import types as _t
    from config import Config as _Cfg
    from twitch.chat import DurandalBot, _clean_token

    from auth_twitch import AUTH_URL
    for scope in ("user:read:chat", "user:bot", "channel:bot"):
        assert scope in AUTH_URL, f"OAuth просит не все скопы: нет {scope}"
    ok("twitch: AUTH_URL просит user:read:chat+user:bot+channel:bot")

    assert _clean_token("oauth:abc123") == "abc123"
    assert _clean_token("  xyz  ") == "xyz"
    ok("twitch: _clean_token срезает oauth:")

    _saved = (_Cfg.TWITCH_BOT_ID, _Cfg.TWITCH_CHANNEL_ID,
              _Cfg.TWITCH_CLIENT_ID, _Cfg.TWITCH_CLIENT_SECRET)
    _Cfg.TWITCH_BOT_ID, _Cfg.TWITCH_CHANNEL_ID = "111", "222"
    _Cfg.TWITCH_CLIENT_ID, _Cfg.TWITCH_CLIENT_SECRET = "cid", "csecret"
    try:
        calls = []

        async def _cb(user, text):
            calls.append((user, text))

        bot = DurandalBot(_cb)
        assert bot.bot_id == "111"
        ok("twitch: AutoBot конструируется без сети")

        def _msg(uid, name, text, shared=False):
            return _t.SimpleNamespace(
                chatter=_t.SimpleNamespace(id=uid, name=name, display_name=name),
                text=text,
                source_broadcaster=_t.SimpleNamespace() if shared else None,
            )

        async def _run_cases():
            await bot.event_message(_msg("999", "Zed", "привет, Дюрандаль"))
            await bot.event_message(_msg("999", "Zed", "второе подряд"))  # кулдаун
            await bot.event_message(_msg("111", "Bot", "я сам"))  # своё
            await bot.event_message(_msg("999", "Zed", "!хи"))  # команда
            await bot.event_message(_msg("999", "Zed", "   "))  # пустое
            await bot.event_message(_msg("999", "Zed", "из shared", shared=True))
            # Колбэк теперь в фоновой задаче — ждём осушения очереди.
            for _ in range(500):
                if calls and bot._pending == 0:
                    break
                await asyncio.sleep(0.01)
            assert bot._pending == 0, "очередь не осушилась"

        asyncio.run(_run_cases())
        assert calls == [("Zed", "привет, Дюрандаль")], calls
        ok("twitch: колбэк 1 раз (кулдаун/своё/!/пустое/shared отсеяны)")

        _Cfg.TWITCH_BOT_ID = ""
        try:
            DurandalBot(_cb)
            fail("twitch: нет проверки ID", "сконструировался без ID")
        except RuntimeError:
            ok("twitch: без BOT_ID/CHANNEL_ID — понятный RuntimeError")
    finally:
        (_Cfg.TWITCH_BOT_ID, _Cfg.TWITCH_CHANNEL_ID,
         _Cfg.TWITCH_CLIENT_ID, _Cfg.TWITCH_CLIENT_SECRET) = _saved
except ImportError as e:
    skip("twitch v3", f"twitchio нет в этом интерпретаторе: {e}")
except Exception as e:
    fail("twitch v3", f"{type(e).__name__}: {e}")

print("== 9. Окружение / песочница ==")
venv_py = os.path.join(ROOT, "venv", "Scripts", "python.exe")
if os.path.exists(venv_py):
    import subprocess
    r = subprocess.run([venv_py, "--version"], capture_output=True, text=True)
    if r.returncode == 0:
        ok(f"venv: работает ({(r.stdout or r.stderr).strip()})")
    else:
        fail("venv", f"интерпретатор бит: {(r.stderr or '')[:120]} — пересоздай: python -m venv --clear venv")
else:
    skip("venv", "нет venv/Scripts/python.exe")

rvc_py = os.path.join(ROOT, "rvc_env", "Scripts", "python.exe")
if os.path.exists(rvc_py):
    r = subprocess.run(
        [rvc_py, "-c", "import torch, fairseq; "
         "print(torch.__version__, 'cuda=' + str(torch.cuda.is_available()))"],
        capture_output=True, text=True, timeout=120,
    )
    if r.returncode == 0:
        from config import Config as _RCfg
        out = (r.stdout or "").strip()
        if (_RCfg.RVC_DEVICE or "cpu").strip().lower() != "cpu" and "cuda=True" not in out:
            fail("rvc_env", f"RVC_DEVICE={_RCfg.RVC_DEVICE} требует CUDA, а torch её не видит ({out})")
        else:
            ok(f"rvc_env: torch+fairseq ({out})")
    else:
        fail("rvc_env", f"сломан: {(r.stderr or '')[-200:]}")
else:
    skip("rvc_env", "нет — при USE_RVC=true будет чистый edge-tts / ошибка RVC")

w_dir = os.path.join(ROOT, "models", "rvc_webui", "assets", "weights")
if os.path.isdir(w_dir) and any(f.endswith(".pth") for f in os.listdir(w_dir)):
    ok(f"rvc weights: {[f for f in os.listdir(w_dir) if f.endswith('.pth') or f.endswith('.index')]}")
else:
    fail("rvc weights", "модель не найдена")

if os.path.exists(os.path.join(ROOT, ".env")):
    skip(".env", "существует (секреты не проверяю, см. отчёт)")
else:
    skip(".env", "нет — песочница без секретов, скопируй из .env.example")

print()
print(f"ИТОГ: PASS={len(PASS)} FAIL={len(FAIL)} SKIP={len(SKIP)}")
if FAIL:
    print("Неисправности:")
    for n, w in FAIL:
        print(f"  - {n}: {w}")
    sys.exit(1)
print("OK: базовая песочница зелёная.")
