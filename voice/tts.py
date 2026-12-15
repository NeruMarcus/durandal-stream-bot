import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path

from config import Config
from core.emotions import parse_emotion
from logger import logger

_SELF_DIR = Path(__file__).parent.parent.resolve()
_DEFAULT_TEXT = "Ваше присутствие здесь — оскорбление."
_DEFAULT_VOICE = "ru-RU-DmitryNeural"
_DEFAULT_F0 = 1
_RETRIES_PER_VOICE = 2
_FFMPEG = None

# Кэш готовых фраз: фолбеки и частые реплики повторяются дословно —
# повторный edge-tts (сеть) + RVC заменяем копией файла (~0.2с).
# Ключ: md5(текст|голос) + f0 + флаг RVC + устройство RVC. Голос в ключе
# обязателен: иначе смена TTS_VOICES тихо доигрывала бы старое произношение.
# Устройство тоже: cpu/cuda дают разный тембр из одной фразы.
_CACHE_DIR = _SELF_DIR / "temp" / "cache"
_CACHE_MAX = 50

# После отказа RVC не долбим мёртвый демон каждую фразу: иначе каждая реплика
# ждёт два 40-секундных таймаута и только потом звучит без тембра.
_RVC_RETRY_SEC = 120.0
_rvc_blocked_until = 0.0


def _cache_path(tag: str, f0: int) -> str:
    mode = "r" if Config.USE_RVC else "p"
    device = "cpu" if (Config.RVC_DEVICE or "cpu").strip().lower() == "cpu" else "cuda"
    return str(_CACHE_DIR / f"tts_{tag}_{f0}{mode}{device}.wav")


_RVC_MODEL_TAG = ""


def _model_tag() -> str:
    """Имя активной RVC-модели для ключа кэша: после e100 -> e200 старые
    файлы не должны доигрывать прежний тембр."""
    global _RVC_MODEL_TAG
    if not _RVC_MODEL_TAG:
        try:
            import rvc_convert

            _RVC_MODEL_TAG = rvc_convert._get_model() or "no-model"
        except Exception:
            _RVC_MODEL_TAG = "no-model"
    return _RVC_MODEL_TAG


def _cache_tag(text: str, voice: str) -> str:
    """Ключ кэша: текст + голос + RVC-модель + темп. Иначе смена TTS_VOICES,
    модели или TTS_RATE тихо доигрывала бы старый звук."""
    return hashlib.md5(
        f"{text}|{voice}|{_model_tag()}|{Config.TTS_RATE}|{Config.TTS_PAUSE}".encode()
    ).hexdigest()[:8]


def _cache_hit(tag: str, f0: int) -> str | None:
    try:
        src = _cache_path(tag, f0)
        if os.path.exists(src) and os.path.getsize(src) > 0:
            dst = str(_SELF_DIR / "temp" / f"final_{tag}.wav")
            shutil.copy2(src, dst)
            return dst
    except OSError:
        pass
    return None


def _cache_store(tag: str, f0: int, path: str) -> None:
    # Кэш — только ускорение: любая ошибка молча игнорируется.
    try:
        os.makedirs(str(_CACHE_DIR), exist_ok=True)
        shutil.copy2(path, _cache_path(tag, f0))
        files = sorted(
            (p for p in _CACHE_DIR.glob("tts_*.wav") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        for old in files[: max(0, len(files) - _CACHE_MAX)]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _parse_voices(raw: str) -> list[tuple[str, int]]:
    """ "голос[:сдвиг_RVC]" через запятую -> [(голос, f0up_key), ...].

    Сдвиг нужен RVC: женскую базу транспонируем на октаву вниз (напр.
    ru-RU-SvetlanaNeural:-11), иначе Дюрандаль заговорит женским регистром.
    """
    voices: list[tuple[str, int]] = []
    for item in raw.split(","):
        name, _, shift = item.strip().partition(":")
        name = name.strip()
        if not name:
            continue
        try:
            f0 = int(shift)
        except ValueError:
            f0 = _DEFAULT_F0
        voices.append((name, f0))
    return voices or [(_DEFAULT_VOICE, _DEFAULT_F0)]


_VOICES = _parse_voices(Config.TTS_VOICES)

# Голос, который стабильно молчит, не дёргаем на каждой фразе: иначе каждая
# реплика ждёт два таймаута (по ~15с) до фолбэка. Пауза растёт 10→20→40→60 мин.
_VOICE_COOLDOWN_SEC = 600.0
_VOICE_COOLDOWN_MAX_SEC = 3600.0
_voice_blocked_until: dict[str, float] = {}
_voice_fail_count: dict[str, int] = {}


def _voice_ready(voice: str) -> bool:
    return time.monotonic() >= _voice_blocked_until.get(voice, 0.0)


def _block_voice(voice: str) -> None:
    fails = _voice_fail_count.get(voice, 0) + 1
    _voice_fail_count[voice] = fails
    cooldown = min(_VOICE_COOLDOWN_SEC * (2 ** (fails - 1)), _VOICE_COOLDOWN_MAX_SEC)
    _voice_blocked_until[voice] = time.monotonic() + cooldown
    logger.warning(
        f"edge-tts: {voice} стабильно молчит — пауза {cooldown / 60:.0f} мин"
    )


def _get_ffmpeg():
    global _FFMPEG
    if _FFMPEG is None:
        import imageio_ffmpeg
        _FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
    return _FFMPEG


def _rate_param(raw: str) -> str:
    """edge-tts ждёт знак: 0% -> +0%. Иначе ValueError."""
    rate = (raw or "").strip()
    return rate if rate[:1] in ("+", "-") else "+" + rate


async def _edge_save(text: str, path: str, voice: str = _DEFAULT_VOICE):
    import edge_tts
    tts = edge_tts.Communicate(text, voice=voice, rate=_rate_param(Config.TTS_RATE))
    # Сеть до Microsoft иногда молчит: без лимита cycle висел до общего 120с.
    await asyncio.wait_for(tts.save(path), timeout=25)


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+(?=[А-ЯЁA-Z«—–0-9-])")
# Следующее слово со строчной не начинает фразу: «т.е.», «др.» не режем.


def _split_sentences(text: str) -> list[str]:
    """Режем на законченные суждения: пауза между ними звучит театральнее,
    чем один непрерывный поток. Внутри предложения просодию не трогаем."""
    parts = [p.strip() for p in _SENT_SPLIT_RE.split((text or "").strip()) if p.strip()]
    return parts or [(text or "").strip()]


def _concat_tts(segments: list[str], out_path: str, pause: float) -> None:
    """MP3-сегменты -> один 24k WAV с тишиной между предложениями."""
    wavs = []
    run_id = time.time_ns()
    try:
        for i, seg in enumerate(segments):
            wav = str(_SELF_DIR / "temp" / f"tts_seg_{os.getpid()}_{run_id}_{i}.wav")
            r = subprocess.run(
                [_get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
                 "-i", seg, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", wav],
                capture_output=True, check=False, timeout=60,
            )
            if r.returncode != 0 or not os.path.exists(wav):
                raise RuntimeError(f"ffmpeg сегмента {i} не сработал")
            wavs.append(wav)
        params = None
        frames = []
        for w in wavs:
            with wave.open(w, "rb") as src:
                if params is None:
                    params = src.getparams()
                frames.append(src.readframes(src.getnframes()))
        silence = b"\x00\x00" * int(max(0.0, pause) * params.framerate) * params.nchannels
        with wave.open(out_path, "wb") as dst:
            dst.setparams(params)
            for i, frame in enumerate(frames):
                dst.writeframes(frame)
                if i < len(frames) - 1 and pause > 0:
                    dst.writeframes(silence)
    finally:
        for w in wavs:
            try:
                os.remove(w)
            except OSError:
                pass


async def _edge_phrase(text: str, out_path: str, voice: str = _DEFAULT_VOICE) -> None:
    """Синтез с паузами между предложениями. При ошибке любого сегмента
    бросает исключение — внешний цикл переключит голос целиком, без микса."""
    sentences = _split_sentences(text)
    if len(sentences) < 2 or Config.TTS_PAUSE <= 0:
        await _edge_save(text, out_path, voice)
        return
    segs = []
    run_id = time.time_ns()
    try:
        for i, sentence in enumerate(sentences):
            seg = str(_SELF_DIR / "temp" / f"tts_seg_{os.getpid()}_{run_id}_{i}.mp3")
            await _edge_save(sentence, seg, voice)
            segs.append(seg)
        _concat_tts(segs, out_path, Config.TTS_PAUSE)
    finally:
        for seg in segs:
            try:
                os.remove(seg)
            except OSError:
                pass


async def probe_primary_voice() -> None:
    """Проверить основной голос на старте: если молчит — сразу на паузу.

    Иначе первая фраза платит два таймаута до фолбэка, хотя голос мёртв уже
    неделю (Dmitry у Microsoft отваливается целиком, а не per-request).
    """
    voice, _ = _VOICES[0]
    if not _voice_ready(voice):
        return
    path = str(_SELF_DIR / "temp" / "_voice_probe.mp3")
    try:
        await asyncio.wait_for(
            _edge_save("Проверка голоса.", path, voice), timeout=20
        )
    except Exception as e:
        _block_voice(voice)
        logger.warning(
            f"edge-tts: {voice} не ответил на старте ({type(e).__name__})"
        )
    else:
        _voice_fail_count.pop(voice, None)
        logger.info(f"edge-tts: {voice} на старте отвечает")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _to_24k(in_path: str) -> str:
    out = str(_SELF_DIR / "temp" / f"g24_{Path(in_path).stem}.wav")
    try:
        r = subprocess.run(
            [_get_ffmpeg(), "-y", "-i", in_path, "-ar", "24000", out],
            capture_output=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg 24k: timeout, дальше без ресемпла")
        return in_path
    # Битый вход/ffmpeg: дальше по цепочке отдаём исходник, а не
    # несуществующий путь (иначе тихий каскадный фейл до winsound).
    if r.returncode != 0 or not os.path.exists(out):
        return in_path
    return out


def _apply_fx(in_path: str) -> str:
    """Мягкий EQ + loudnorm до -17 LUFS (уровень как у остальных реплик)."""
    out = str(_SELF_DIR / "temp" / f"eq_{Path(in_path).stem}.wav")
    try:
        r = subprocess.run(
            [
                _get_ffmpeg(), "-y", "-i", in_path,
                "-af", "lowshelf=f=150:w=1:g=4,highshelf=f=6000:w=1:g=4,"
                       "loudnorm=I=-17:TP=-1.5:LRA=11",
                out,
            ],
            capture_output=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg EQ: timeout, дальше без эквализации")
        return in_path
    if r.returncode != 0 or not os.path.exists(out):
        return in_path
    return out


def _post_process(raw: str, f0up_key: int = _DEFAULT_F0) -> tuple[str, bool]:
    """ ffmpeg + RVC — всё синхронное, поэтому живёт в отдельном потоке.

    Возвращает (путь, через_RVC): флаг нужен вызывающему, чтобы голос
    без конверсии (отказ демона) не оседал в кэше под RVC-ключом —
    иначе повторы фразы играли бы plain и после оживления демона.
    """
    src24 = _to_24k(raw)
    rvc_out = None
    result = None
    converted = False
    global _rvc_blocked_until
    try:
        if Config.USE_RVC and time.monotonic() < _rvc_blocked_until:
            logger.info("RVC на паузе после сбоя, голос без конверсии")
            result = _apply_fx(src24)
        elif Config.USE_RVC:
            import rvc_convert
            try:
                rvc_out = rvc_convert.rvc_convert(
                    src24, f0up_key=f0up_key, index_rate=Config.RVC_INDEX_RATE,
                    resample_sr=Config.RVC_RESAMPLE_SR,
                    rms_mix_rate=Config.RVC_RMS_MIX_RATE, protect=Config.RVC_PROTECT,
                )
                converted = True
            except Exception as e:
                # Лучше голос без тембра Дюрандаля, чем молчание в эфире.
                _rvc_blocked_until = time.monotonic() + _RVC_RETRY_SEC
                logger.warning(
                    f"RVC недоступен ({e}), голос без конверсии; "
                    f"повтор через {_RVC_RETRY_SEC / 60:.0f} мин"
                )
                result = _apply_fx(src24)
            else:
                result = _apply_fx(rvc_out)
        else:
            result = _apply_fx(src24)
        # _to_24k/_apply_fx при сбое ffmpeg возвращают вход unchanged:
        # такой путь лежит в списке на удаление ниже, и без этой проверки
        # вызывающий получил бы ссылку на уже удалённый файл.
        if not result or not os.path.exists(result):
            logger.error(f"пост-обработка не дала файл ({raw}), отдаю как есть")
            converted = False
            result = src24 if os.path.exists(src24) else raw
        return result, converted
    finally:
        # Промежутки (сырой edge-tts, g24_, rvc_) — сразу в утиль, иначе за
        # долгий стрим копятся сотнями мегабайт до часового _prune_temp.
        # Итоговый eq_ возвращает вызывающий, его чистит main._speak.
        # result из этого списка исключён: при отказе ffmpeg он совпадает
        # с входом, и удаление убило бы отдаваемый файл.
        for p in (raw, src24, rvc_out):
            if p and p != result:
                try:
                    os.remove(p)
                except OSError:
                    pass


async def text_to_speech(text: str) -> str:
    text = parse_emotion(text or "")[0] or _DEFAULT_TEXT

    raw_tag = hashlib.md5(text.encode()).hexdigest()[:8]
    os.makedirs(str(_SELF_DIR / "temp"), exist_ok=True)
    raw = str(_SELF_DIR / "temp" / f"tts_{raw_tag}.wav")

    # Каждый голос пробуем пару раз (транзиентный сбой), затем идём дальше
    # по цепочке: конкретный голос у Microsoft «замолкает» надолго, а соседний
    # при этом жив — это и лечит NoAudioReceived.
    # Сначала кэш по всей цепочке: повторная фраза любым голосом
    # дешевле любого синтеза, даже если первый голос сменился.
    for voice, f0 in _VOICES:
        hit = _cache_hit(_cache_tag(text, voice), f0)
        if hit:
            logger.info(f"edge-tts: кэш {voice}, без сети/RVC")
            return hit

    last_err: Exception | None = None
    try_voices = [v for v in _VOICES if _voice_ready(v[0])]
    if not try_voices:
        # все на паузе — пробуем основной, чтобы не оставить эфир без звука
        try_voices = _VOICES[:1]
    for voice, f0 in try_voices:
        for attempt in range(1, _RETRIES_PER_VOICE + 1):
            try:
                await _edge_phrase(text, raw, voice)
                last_err = None
                break
            except Exception as e:
                last_err = e
                logger.warning(
                    f"edge-tts {voice} {attempt}/{_RETRIES_PER_VOICE}: "
                    f"{type(e).__name__}: {e}"
                )
                if attempt < _RETRIES_PER_VOICE:
                    await asyncio.sleep(2)
        if last_err is None:
            _voice_fail_count.pop(voice, None)
            if _voice_blocked_until.pop(voice, None) is not None:
                logger.info(f"edge-tts: {voice} снова отвечает")
            if voice != _VOICES[0][0]:
                if _voice_ready(_VOICES[0][0]):
                    logger.warning(
                        f"edge-tts: {_VOICES[0][0]} недоступен, "
                        f"переключился на {voice}"
                    )
                else:
                    logger.debug(
                        f"edge-tts: {_VOICES[0][0]} на паузе, говорю {voice}"
                    )
            break
        _block_voice(voice)
    if last_err is not None:
        try:
            os.remove(raw)
        except OSError:
            pass
        raise last_err

    # В отдельном потоке: RVC занимает секунды и не должен вешать цикл событий.
    final, converted = await asyncio.to_thread(_post_process, raw, f0)
    # Кэшируем только честный результат: голос без конверсии (отказ RVC)
    # под RVC-ключом заставил бы повторы играть plain и после починки демона.
    if converted or not Config.USE_RVC:
        # Ключ — по голосу, которым реально синтезировали (после фолбэков).
        _cache_store(_cache_tag(text, voice), f0, final)
    return final
