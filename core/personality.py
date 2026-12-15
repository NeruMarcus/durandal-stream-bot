"""Пост-обработка реплик: дедуп, отсечение мусорных надписей, цифр HUD,
запрещённых зачинов и слов-костылей, выбор заготовок.

Промпты и банки фраз — в core/prompts.py. Здесь только логика: её гоняет
check.py, поэтому тексты и регулярки держим раздельно.
"""

import io
import os
import re
import base64
import random
import threading
import time

from config import Config
from core import prompts
from core.emotions import EMOTION_OUT, TAG_PREFIX_RE, parse_emotion
from core.session import SESSION
from logger import logger

_last_texts_lock = threading.Lock()

# ── Track used phrases to prevent repetition ──────────────────────────────

_last_texts: list[str] = []


_WORD_STRIP = ".,!?;:…—–-\"'«»„“”()[]"
_BIGRAM_STOP = frozenset({
    "этот", "эта", "это", "эти", "ваш", "ваша", "ваше", "ваши", "вашего",
    "вашей", "ваших", "вашу", "вашим", "вы", "они", "оно", "она", "его",
    "её", "их", "для", "без", "при", "про", "над", "под", "через", "после",
    "перед", "между", "если", "когда", "чтобы", "только", "даже", "ещё",
    "еще", "уже", "будет", "будут", "быть", "был", "была", "было", "были",
    "очень", "слишком", "какой", "какая", "какое", "какие", "который",
    "которая", "которое", "которые", "меня", "тебя", "нас", "вас", "вами",
    "нами", "ими", "ему", "ей", "им", "них", "нем", "ней", "тут", "там",
    "тогда", "потом", "сейчас", "здесь", "куда", "откуда", "зачем",
    "почему", "сколько", "столько", "также", "тоже", "ведь", "вот", "нет",
    "или", "либо", "как", "что", "чем", "тем", "тот", "все", "всё", "вся",
    "весь", "всех", "всем", "сам", "сама", "само", "сами", "пока", "снова",
})


def _bigrams(text: str) -> set[str]:
    """Пары значимых слов: ловят повтор образа («стена хранит», «спиной
    опасности»), когда первые 10 слов и набор слов уже расходятся."""
    raw = [w.strip(_WORD_STRIP).lower() for w in text.split()]
    words = [w for w in raw if len(w) >= 4 and w not in _BIGRAM_STOP]
    return {f"{a} {b}" for a, b in zip(words, words[1:])}


def _dedup(text: str) -> bool:
    with _last_texts_lock:
        if not _last_texts:
            return True
        for prev in _last_texts:
            if _overlap(text, prev) > 0.6:
                return False
        grams = _bigrams(text)
        for prev in _last_texts[-3:]:
            if grams & _bigrams(prev):
                return False
    return True


def _overlap(a: str, b: str) -> float:
    a_words = set(a.lower().split()[:10])
    b_words = set(b.lower().split()[:10])
    if not a_words or not b_words:
        return 0
    return len(a_words & b_words) / max(len(a_words), len(b_words))


def _remember(text: str):
    text = parse_emotion(text)[0]
    with _last_texts_lock:
        _last_texts.append(text)
        if len(_last_texts) > 10:
            _last_texts.pop(0)


def _recent_texts(n: int) -> list[str]:
    with _last_texts_lock:
        return list(_last_texts[-n:])


# Служебная строка сцены legacy-формата (KAD:) на случай, если модель выдаст
# её по старой привычке, — срезаем перед дедупом и озвучкой.
_DETAIL_RE = re.compile(
    r"^\s*(?:kad|деталь|сцена|факт|наблюдение|frame)\s*:.*$",
    re.IGNORECASE | re.MULTILINE,
)

# Фразы «про цифры» отбраковываем и просим модель заново: пользователю нужен
# комментарий геймплея, а не пересказ HUD. Ловим %, многозначные числа,
# единицы измерения и крупные числительные; одиночные цифры (остался 1 магазин,
# 2 врага) — живая речь, не показания приборов.
_NUMBER_RE = re.compile(
    r"(?:%|\b\d{2,}\b|\bпроцент\w*|\bединиц\w*|\bочк\w*|\bдесятич\w*|"
    r"\b(?:десять|одиннадцать|двенадцать|тринадцать|четырнадцать|пятнадцать|"
    r"шестнадцать|семнадцать|восемнадцать|девятнадцать|двадцать|тридцать|сорок|"
    r"пятьдесят|шестьдесят|семьдесят|восемьдесят|девяносто|сто|тысяч\w*)\b)",
    re.IGNORECASE,
)

# Отличаем «переспросить» (фраза про цифры/повтор) от «звать нечего»
# (таймаут, пустой ответ): повторный запрос с тем же кадром дешёвый — локальная Ollama
# кэширует энкодинг картинки, — а вот ждать второй таймаут бессмысленно.
_REJECT = object()
_NOT_GAME = object()


def _strip_detail_line(text: str) -> str:
    cleaned = _DETAIL_RE.sub("", text).strip()
    return cleaned or text.strip()


# Тег эмоции стоит в самом начале и снимается только в конце — в parse_emotion.
# Все фильтры ниже смотрят на начало фразы, поэтому тег отделяем заранее:
# иначе обрывок надписи за тегом не ловится (реплика в эфире начиналась с
# «Оружие2” - какое поэтичное название…»), и заглавная буква после среза не
# возвращается. Регексп общий с parse_emotion: он понимает и «[sarcastic]»,
# и «neutral» без скобок.


def _capitalize_first(text: str) -> str:
    """Заглавная буква для первого слова, тег эмоции не считаем за начало."""
    m = TAG_PREFIX_RE.match(text)
    head = m.group(0) if m else ""
    body = text[len(head):]
    if body[:1].islower():
        body = body[:1].upper() + body[1:]
    return head + body


# Маленькая модель иногда читает крупную стилизованную надпись по буквам и
# выдаёт бессмыслицу («Бийша ботов убициа»), а стадия 2 ставит этот обрывок в
# начало фразы. Промпт помогает через раз — срезаем цитату из начала, если
# после неё остаётся внятная фраза.
# Отдельный случай: модель оборачивает в кавычки весь свой ответ («[mocking] …»)
# — это формат, а не надпись: кавычки снимаем, фразу оставляем. Раньше такие
# ответы отбрасывались как «фраза из одной надписи» и уходили в заготовку.
_FULLY_QUOTED_RE = re.compile(
    r"^\s*(?:«(?P<a>.*)»|\"(?P<b>.*)\"|“(?P<c>.*)”|„(?P<d>.*)“|'(?P<e>.*)')\s*$",
    re.DOTALL,
)
_LEAD_SCREEN_RE = re.compile(
    r"^\s*(?:[«\"“„']([^»\"“”']{1,70})[»\"“”']?"
    r"|([А-Яа-яЁёA-Za-z][^\"“”»]{0,70})[\"“”»])"
    r"\s*[—–-]*\s*"
)


def _strip_leading_screen_text(text: str) -> str:
    q = _FULLY_QUOTED_RE.match(text)
    if q:
        inner = _strip_detail_line(next(g for g in q.groups() if g).strip())
        return _capitalize_first(inner) if inner else ""

    m = _LEAD_SCREEN_RE.match(text)
    if not m:
        return text
    frag = m.group(0)
    rest = text[m.end():].lstrip(" \t—–-\"'«»“”„.,!?;:")
    if len(rest.split()) >= 3:
        return _capitalize_first(rest)
    # Продолжения нет. Длинная цитата — это полноценная реплика в кавычках,
    # её раскрываем; короткий обрывок — почти наверняка надпись с экрана, и
    # озвучивать её нельзя.
    if len(frag.split()) >= 4:
        inner = text.strip().strip("«»\"“”„'").strip(" \t—–-.,!?;:")
        return _capitalize_first(inner) if inner else ""
    return ""

def _encode_image(path: str) -> str:
    from PIL import Image

    with Image.open(path) as img:
        # 896: родное разрешение vision-энкодера gemma3. Токенов всегда 256
        # (prompt_eval_count = 288) при любом размере — а мелкий текст меню
        # на 640 модель не читает и выдумывает («конвои» вместо «спонсоры»).
        img.thumbnail((896, 896))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


# Слова-костыли модель соблюдает через раз («жалкий», «хаотичное» бывали в
# эфире), поэтому ловим их постом по основам — со склонениями. Срабатывание =
# замена/срез, а переспрос — только если костыль всё равно остался.
_CRUTCH_RE = re.compile(
    r"(\bсмертн\w*|\bжалк\w*|\bпыль\w*|\bбездн\w*|\bхаос\w*|\bхаот\w*|"
    r"\bстратег\w*|\bничтож\w*|\bэхо\w*|\bвсплеск\w*)",
    re.IGNORECASE,
)


# Для прилагательных при существительном работает срез (см. _CRUTCH_ADJ_RE);
# эти основы меняем там, где опоры нет: сказуемое («твои потуги жалки»),
# наречие, или если срез не сработал. Окончание и заглавную букву сохраняем,
# а если костыль всё же остался — вот тогда переспрос.
_CRUTCH_STEM_SWAP = (
    (re.compile(r"\bжалк(\w*)", re.IGNORECASE), "убог"),
    # «смертный» -> «обречённый»: сохраняет презрение и согласуется по роду
    # («смертная плоть» -> «обречённая плоть»), в отличие от «бренный».
    (re.compile(r"\bсмертн(\w*)", re.IGNORECASE), "обречённ"),
    (re.compile(r"\bничтожн(\w*)", re.IGNORECASE), "мелочн"),
    (re.compile(r"\bхаотичн(\w*)", re.IGNORECASE), "беспорядочн"),
)
# Точные словоформы — там, где склейка основы даёт мусор (бездна→*пропаста).
_CRUTCH_WORD_SWAP = {
    "хаос": "беспорядок", "хаоса": "беспорядка", "хаосу": "беспорядку",
    "хаосом": "беспорядком", "хаосе": "беспорядке",
    "бездна": "пропасть", "бездны": "пропасти", "бездне": "пропасти",
    "бездну": "пропасть", "бездной": "пропастью",
    "пыль": "муть", "пыли": "мути", "пылью": "мутью",
    # род сохраняем: «эхо раздалось» → «отражение раздалось», не «отголосок».
    "эхо": "отражение", "эха": "отражения", "эхом": "отражением",
    "всплеск": "всполох", "всплеска": "всполоха", "всплеском": "всполохом",
    "стратегия": "тактика", "стратегии": "тактики", "стратегию": "тактику",
    "стратегией": "тактикой", "стратегий": "тактик",
    "стратег": "тактик", "стратега": "тактика", "стратегом": "тактиком",
}

# Прилагательное-костыль при существительном почти всегда лишнее («жалкая
# попытка», «ничтожный раннер») — убираем слово целиком, а не меняем на
# синоним: одна замена («жалкий» → «убогий») сама становится повтором — за
# 40 минут модель выдала костыль 16 раз, и все сели в одно слово. Если
# опоры-существительного нет (сказуемое «твои потуги жалки»), меняем основу.
_CRUTCH_ADJ_RE = re.compile(
    r"\b(?:жалк|ничтожн)\w*\s+(?=[«\"“”']?[А-Яа-яЁёA-Za-z])",
    re.IGNORECASE,
)


def _match_case(source: str, replacement: str) -> str:
    if source[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def _decrutch(text: str) -> str:
    text = _CRUTCH_ADJ_RE.sub("", text)
    for rx, stem in _CRUTCH_STEM_SWAP:
        text = rx.sub(lambda m: _match_case(m.group(0), stem + m.group(1)), text)
    text = re.sub(
        r"\b\w+\b",
        lambda m: _match_case(m.group(0), _CRUTCH_WORD_SWAP.get(m.group(0).lower(), m.group(0))),
        text,
    )
    # Слово могли срезать в самом начале — вернём заглавную букву.
    return _capitalize_first(text)


# Зачины модель тоже соблюдает через раз — ловим постом по первому слову
# (тег эмоции к этому моменту уже отделён и здесь необязателен).
_OPEN_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)?(опять|похоже|что\s+ж|словно|удивительно)\b",
    re.IGNORECASE,
)
# Зачин не выбрасывает фразу, а срезается — как и слово-костыль: «Опять эти
# стереотипы?» и без «опять» читается, а заготовка вместо реплики по кадру —
# потеря. Переспрос остаётся только на пустом остатке.
_OPEN_DROP_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)?(?:опять|похоже|что\s+ж|словно|удивительно)\b[\s,:;\-—–]*",
    re.IGNORECASE,
)


# Чужие интонации, в которые скатывается маленькая модель вместо голоса
# Дюрандаля («мой милый», «дитя моё», «юный человек», «что за представление»,
# «пытка»): тоже переспрос, а не эфир.
_FAIL_RE = re.compile(
    r"(\bмой милый\b|\bдитя мо[её]\b|\bюный человек\b|\bчто за представление\b|"
    r"\bпытк\w*|\bтрагическ\w*|\bдюрандал\w*)",
    re.IGNORECASE,
)

# Выдуманная память места («стена хранит тайны», «метрополитен помнит»):
# ловится постом, потому что промпт модель соблюдает не всегда.
_FAKE_MEMORY_RE = re.compile(
    r"\b(?:стен\w*|метрополитен\w*|город\w*|завод\w*|станц\w*|здани\w*)\s+"
    r"(?:хран\w+|помн\w+|таит|таят)\b",
    re.IGNORECASE,
)

# Зачин причастием («Стоящий перед выбором…», «Стоящий посредине коридора…»):
# канцелярит, который модель лепит в начало вместо действия.
_PARTICIPLE_OPEN_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)?[А-ЯЁа-яё]+(?:щий|щая|щее|щие)\b"
)

# Модель иногда отвечает по-английски (особенно если на кадре английские
# надписи). Для русского стрима это брак: сравниваем долю кириллицы и латиницы,
# имена и названия оружия латиницей при этом не мешают.
_CYR_RE = re.compile(r"[А-Яа-яЁё]")
_LAT_RE = re.compile(r"[A-Za-z]")


def _is_russian(text: str) -> bool:
    cyr = len(_CYR_RE.findall(text))
    lat = len(_LAT_RE.findall(text))
    return cyr >= lat or cyr >= 8


def _describe_scene(b64: str) -> str | None:
    """Стадия 1: кадр → сухое фактическое описание. Дорогая: энкодер кадра.

    Модель периодически отвечает одним словом-типом («Меню», «СМЕРТЬ») — тогда
    вторая стадия выдумывает фразу без привязки к кадру. Поэтому короткий ответ
    переспрашиваем один раз (текстовый нажим дешевле потерянного кадра).
    """
    from core.llm import LLMError, chat as llm_chat

    messages = [
        {"role": "system", "content": prompts._SCENE_SYSTEM},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Опиши этот кадр."},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        },
    ]
    started = time.time()
    text = ""
    for attempt in (1, 2):
        try:
            text = llm_chat(
                messages,
                Config.LLM_MODEL,
                120,
                0.3,
                timeout=90,
                extra_options={"repeat_penalty": 1.25, "presence_penalty": 0.3},
            )
        except LLMError as e:
            # Отдельно от пустого ответа: «сервер закрыт» и «не успела за 90с»
            # раньше писались одинаковым «пусто» и не диагностировались.
            logger.warning(
                f"Vision сцена: LLM не ответила ({e}) за {time.time() - started:.0f}с, фолбэк"
            )
            return None
        if not text or not text.strip():
            logger.warning("Vision сцена: пусто, дальше")
            return None
        text = text.strip()
        # 4 слова — минимум, чтобы фраза могла зацепиться за деталь.
        if attempt == 1 and len(text.split()) < 4:
            logger.info(f"Vision сцена: слишком коротко ({text[:40]!r}), переспрос")
            messages = messages + [
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        "Слишком коротко. Опиши, что конкретно видно на кадре: "
                        "минимум три детали (надписи, предметы, персонажи, интерфейс)."
                    ),
                },
            ]
            continue
        break
    logger.info(f"Vision сцена: {time.time() - started:.1f}с")
    return text


_SCENE_PRICE_RE = re.compile(
    r"[$€₽]\s*\d[\d\s.,]*[kKmMкК]?"
    r"|\b\d[\d.,]*\s*(?:тыс\.?|руб\.?|кредитов|кредов|долларов|[kKmMкК])\b",
    re.I,
)
_SCENE_PCT_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*%")
_SCENE_NUM_RE = re.compile(r"\d[\d.,]*")
_SCENE_ACME_RE = re.compile(r"(?<!Cyber)\bAcme\b", re.I)
_CYBERACME_RE = re.compile(r"\bCyberacme\b", re.I)
# Длинные слипшиеся служебные строки HUD (UECS RZ-RD-BLUEPRINTS-...):
# модель копирует из них слова, поэтому заменяем на нейтральную пометку.
_SCENE_SLOP_RE = re.compile(
    r"\b[A-Z0-9]+(?:-[A-Z0-9]+){2,}\b|[A-Za-z0-9_]{24,}"
)
_NUMWORD_CORE = (
    r"(?:одн|дв|тр|четыр|пят|шест|сем|восем|девят|десят|"
    r"одиннадцат|двенадцат|тринадцат|четырнадцат|пятнадцат|шестнадцат|"
    r"семнадцат|восемнадцат|девятнадцат|двадцат|тридцат|сорок|пятьдесят|"
    r"шестьдесят|семьдесят|восемьдесят|девяносто|сто|двести|триста|"
    r"четыреста|пятьсот|шестьсот|семьсот|восемьсот|девятьсот)\w*"
)
_SCENE_NUMWORD_PRICE_RE = re.compile(
    rf"\b(?:около\s+|примерно\s+)?{_NUMWORD_CORE}"
    rf"(?:\s+{_NUMWORD_CORE})?(?:\s+{_NUMWORD_CORE})?\s+"
    r"(?:тысяч\w*|единиц\w*|валют\w*|кредит\w*|кред\w*|доллар\w*|рубл\w*|очк\w*)\b",
    re.IGNORECASE,
)
_SCENE_NUMWORD_PCT_RE = re.compile(
    rf"\b{_NUMWORD_CORE}\s*(?:%|процент\w*)",
    re.IGNORECASE,
)
# Уровни/ранги словами («уровень улучшения – двадцать седьмой»): _NUMBER_RE
# потом бракует фразу, поэтому крупные числительные чистим в сцене.
_SCENE_NUMWORD_BIG_RE = re.compile(
    r"\b(?:десят\w*|одиннадцат\w*|двенадцат\w*|тринадцат\w*|четырнадцат\w*|"
    r"пятнадцат\w*|шестнадцат\w*|семнадцат\w*|восемнадцат\w*|девятнадцат\w*|"
    r"двадцат\w*|тридцат\w*|сорок\w*|пятьдесят\w*|шестьдесят\w*|семьдесят\w*|"
    r"восемьдесят\w*|девяносто\w*|сто|двести|триста|четыреста|пятьсот|"
    r"шестьсот|семьсот|восемьсот|девятьсот)\b",
    re.IGNORECASE,
)


def _fix_brand_case(text: str) -> str:
    return _CYBERACME_RE.sub("CyberAcme", text)


def _sanitize_scene(desc: str) -> str:
    """Чистит числа/цены/проценты и HUD-мусор до стадии фразы: иначе модель
    повторяет их словами, _NUMBER_RE дважды бракует фразу и уходит заготовка."""
    text = _SCENE_SLOP_RE.sub("стилизованная надпись", desc)
    text = _SCENE_PRICE_RE.sub("указана цена", text)
    text = _SCENE_NUMWORD_PRICE_RE.sub("указана цена", text)
    text = _SCENE_PCT_RE.sub("указана доля", text)
    text = _SCENE_NUMWORD_PCT_RE.sub("указана доля", text)
    text = _SCENE_NUMWORD_BIG_RE.sub("несколько", text)
    text = _SCENE_NUM_RE.sub(" несколько ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    text = _SCENE_ACME_RE.sub("CyberAcme", text)
    return _fix_brand_case(text)


def _unbalanced_quotes(text: str) -> bool:
    """Непарная кавычка — след скопированной надписи HUD («Уранус\", ...»)."""
    return (
        text.count('"') % 2 == 1
        or text.count("«") != text.count("»")
        or text.count("“") != text.count("”")
    )


def _phrase_from_scene(desc: str, temperature: float = 0.65) -> str | None | object:
    """Стадия 2: описание → фраза Дюрандаля. Дешёвая (текст, ~2с).

    None — звать нечего (таймаут/пусто); _REJECT — фразу надо переспросить.
    """
    from core.llm import LLMError, chat as llm_chat

    desc = _sanitize_scene(desc)
    user_text = f"Описание кадра: {desc}\nДай строку [emotion] фраза."
    facts = SESSION.prompt_line()
    if facts:
        user_text += "\n" + facts
    recent = _recent_texts(2)
    if recent:
        user_text += (
            "\nУже сказано (не повторяй и не переноси отсюда детали, объекты и места): "
            + " | ".join(recent)
        )

    messages = [
        {"role": "system", "content": prompts._PHRASE_SYSTEM},
        {"role": "user", "content": user_text},
    ]
    started = time.time()
    try:
        text = llm_chat(
            messages,
            Config.LLM_MODEL,
            100,
            temperature,
            timeout=30,
            extra_options={"repeat_penalty": 1.25, "presence_penalty": 0.3},
        )
    except LLMError as e:
        logger.warning(
            f"Vision фраза: LLM не ответила ({e}) за {time.time() - started:.0f}с, фолбэк"
        )
        return None
    logger.info(f"Vision фраза: {time.time() - started:.1f}с")
    if not text:
        logger.warning("Vision фраза: пусто, дальше")
        return None
    text = _strip_detail_line(text)
    # Тег эмоции отделяем сразу — фильтры смотрят на начало фразы, а сам тег
    # вернём перед parse_emotion, чтобы интонация не потерялась.
    tag = ""
    tag_match = TAG_PREFIX_RE.match(text)
    if tag_match:
        tag = text[: tag_match.end()].strip()
        text = text[tag_match.end():].strip()
    # Модель копирует формат промпта («реплика A | реплика B») — в эфир нужна одна.
    if " | " in text:
        text = text.split(" | ", 1)[0].strip()
    # Редкий сбой: вместо реплики модель переписывает сам промпт.
    if text.lower().startswith("описание кадра"):
        logger.info(f"Vision: модель повторила промпт, переспрос: {text[:160]}")
        return _REJECT
    # Отброшенное логируем текстом: иначе слепые «переспросы» не диагностировать.
    # Модель иногда лепит два обрывка подряд («ОК"? ОК"? …») — срезаем до двух.
    for _ in range(2):
        leading = _strip_leading_screen_text(text)
        if leading == text:
            break
        if not leading:
            logger.info(f"Vision: фраза из одной надписи, переспрос: {text[:160]}")
            return _REJECT
        logger.info(f"Vision: срезал обрывок надписи из начала: {leading[:160]}")
        text = leading
    if _unbalanced_quotes(text):
        logger.info(f"Vision: непарные кавычки, переспрос: {text[:160]}")
        return _REJECT
    if _NUMBER_RE.search(text):
        logger.info(f"Vision: про цифры HUD, переспрос: {text[:160]}")
        return _REJECT
    if _CRUTCH_RE.search(text):
        # Срезаем/меняем слово, а не выбрасываем фразу: она может быть
        # единственной привязкой к сцене, а модель повторяет костыль и в
        # переспросе — тогда на воздух уходит заготовка вместо комментария.
        fixed = _decrutch(text)
        if _CRUTCH_RE.search(fixed):
            logger.info(f"Vision: слово-костыль, переспрос: {text[:160]}")
            return _REJECT
        logger.info(f"Vision: заменил слово-костыль: {fixed[:160]}")
        text = fixed
    if _FAIL_RE.search(text):
        logger.info(f"Vision: чужая интонация, переспрос: {text[:160]}")
        return _REJECT
    if _FAKE_MEMORY_RE.search(text):
        logger.info(f"Vision: выдуманная память места, переспрос: {text[:160]}")
        return _REJECT
    if _PARTICIPLE_OPEN_RE.search(text):
        logger.info(f"Vision: зачин-причастие, переспрос: {text[:160]}")
        return _REJECT
    text = _fix_brand_case(text)
    if _OPEN_RE.search(text):
        trimmed = _OPEN_DROP_RE.sub("", text).strip()
        if not trimmed:
            logger.info(f"Vision: запрещённый зачин (пусто), переспрос: {text[:160]}")
            return _REJECT
        trimmed = _capitalize_first(trimmed)
        logger.info(f"Vision: срезал зачин: {trimmed[:160]}")
        text = trimmed
    if not _is_russian(text):
        logger.info(f"Vision: фраза не по-русски, переспрос: {text[:160]}")
        return _REJECT
    if _dedup(text):
        logger.info(f"LLM vision: {Config.llm_label(vision=True)}")
        return f"{tag} {text}".strip() if tag else text
    logger.warning(f"LLM: повтор, дальше: {text[:160]}")
    return _REJECT


def _cloud_commentary(b64: str, temperature: float = 0.65) -> str | None | object:
    """Две стадии: кадр → сухое описание → фраза Дюрандаля.

    None — звать нечего (таймаут/пусто); _REJECT — фразу надо переспросить.
    Дорогая тут только первая стадия; повторы фразы идут по готовому
    описанию без перекодировки кадра.
    """
    desc = _describe_scene(b64)
    if desc is None:
        return None
    desc = _sanitize_scene(desc)
    if "НЕ ИГРА" in desc[:32].upper():
        logger.info(f"Vision: не игровой кадр, пропуск ({desc[:100]})")
        return _NOT_GAME
    # Пишем целиком: обрезанный лог («панель управления с…») неотличим от
    # оборванной мысли модели и мешает сверять описание с экраном.
    logger.info(f"Vision сцена: {desc}")
    SESSION.observe(desc)
    for i in range(2):
        result = _phrase_from_scene(desc, temperature=temperature + i * 0.15)
        if result is None:
            # Текстовый вызов дешёвый — повторяем и его.
            continue
        if result is _REJECT:
            continue
        return result
    return _REJECT

_fallback_index = 0
_fallback_shuffled: list[str] | None = None
_fallback_lock = threading.Lock()
# Заголовок окна, из-за которого vision уже сказал «пауза» (чтобы не спамить лог).
_fg_skip_title: str | None = None


def generate_fallback() -> tuple[str, str]:
    # Может дёргаться и из vision-потока, и из event-loop при таймауте.
    with _fallback_lock:
        return _pick_fallback()


def _pick_fallback() -> tuple[str, str]:
    global _fallback_index, _fallback_shuffled
    if _fallback_shuffled is None:
        _fallback_shuffled = prompts._QUICK_FALLBACKS.copy()
        random.shuffle(_fallback_shuffled)
    for _ in range(min(5, len(_fallback_shuffled))):
        text = _fallback_shuffled[_fallback_index]
        _fallback_index = (_fallback_index + 1) % len(_fallback_shuffled)
        if _dedup(text):
            _remember(text)
            return text, random.choice(EMOTION_OUT)
    text = _fallback_shuffled[_fallback_index]
    _fallback_index = (_fallback_index + 1) % len(_fallback_shuffled)
    if _fallback_index == 0:
        # Круг прошли — тасуем заново, иначе порядок детерминированно
        # повторяется каждые 25 фраз и слух это ловит.
        random.shuffle(_fallback_shuffled)
    _remember(text)
    return text, random.choice(EMOTION_OUT)


def generate_vision_commentary() -> tuple[str, str] | None:
    """ None — кадр не изменился, LLM вызывать не надо (молчим до следующего цикла). """
    from screen_capture import capture_screen, foreground_title, is_unchanged, title_matches

    title = foreground_title()
    if not title_matches(title, Config.GAME_WINDOW_TITLE):
        # Сменилось окно — сообщаем один раз, а не каждые 45 секунд.
        global _fg_skip_title
        if title != _fg_skip_title:
            logger.info(
                f"Vision: на переднем плане не игра ({title or 'без заголовка'}), пауза"
            )
            _fg_skip_title = title
        return None
    _fg_skip_title = None

    path = capture_screen()
    try:
        # Гонка: окно проверили до захвата, а на экране уже другое окно.
        if not title_matches(foreground_title(), Config.GAME_WINDOW_TITLE):
            logger.info("Vision: окно сменилось во время захвата, пауза")
            return None
        if is_unchanged(path):
            logger.info("Кадр не изменился, пропуск LLM")
            return None
        b64 = _encode_image(path)
    finally:
        try:
            os.remove(path)
        except Exception:
            pass

    try:
        # Повторы фразы _cloud_commentary отрабатывает сам по готовому
        # описанию; снаружи один вызов — переописывать кадр не надо.
        result = _cloud_commentary(b64)
        if result is _NOT_GAME:
            return None
        if result is None or result is _REJECT:
            logger.info("Vision: фолбек")
            return generate_fallback()
        text, emotion = parse_emotion(str(result))
        _remember(text)
        return text, emotion
    except Exception as e:
        logger.error(f"Vision: {e}")
        return generate_fallback()
