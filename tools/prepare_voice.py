"""Подготовка референсных реплик для клонирования голоса.

MIDA выгружает WAV 48 кГц/стерео, у которого в начале идёт звук оповещения
(1.7с) и пауза — речь начинается на 2.0 или 4.0 секунде. Скрипт сам находит
этот момент, срезает вступление, приводит звук к моно/24 кГц/16 бит, убирает
тишину по краям и выравнивает громкость.

Запуск (из корня проекта):
    venv\\Scripts\\python tools\\prepare_voice.py ^
        --in "C:\\...\\MIDA Unpack\\Sound\\sr_audio_01d7_ru" --out datasets\\refs

Если автоопределение ошиблось, вступление можно срезать принудительно:
    ... --skip 4      (все файлы: срезать ровно 4 секунды)

Исходники не изменяются.
"""

import argparse
import glob
import math
import os
import subprocess
import sys
import wave
from array import array

# Порог тишины относительно пика файла и минимальная длина паузы перед речью.
SILENCE_DB = -35.0
GAP_SEC = 0.25
# Автосрез применяем только если речь начинается в разумных пределах.
MIN_ONSET, MAX_ONSET = 1.5, 6.0
MIN_TAIL = 2.0


def ffmpeg_path() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def speech_onset(path: str) -> tuple[float | None, float]:
    """(момент начала речи, общая длительность). None — речь не найдена."""
    with wave.open(path, "rb") as w:
        channels, width, rate, frames = (
            w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        )
        raw = w.readframes(frames)
    if width != 2 or not raw:
        return None, frames / max(rate, 1)

    samples = array("h")
    samples.frombytes(raw)
    if channels > 1:
        samples = samples[::channels]  # для детекции хватает одного канала

    step = max(1, int(rate * 0.02))  # окно 20 мс
    rms = []
    for i in range(0, len(samples) - step + 1, step):
        chunk = samples[i:i + step]
        rms.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)))
    if not rms:
        return None, len(samples) / rate

    peak = max(rms)
    if peak <= 0:
        return None, len(samples) / rate
    silent = [20 * math.log10(max(v, 1e-9) / peak) < SILENCE_DB for v in rms]

    def runs(flags):
        out, start = [], None
        for i, flag in enumerate(flags):
            if flag and start is None:
                start = i
            elif not flag and start is not None:
                out.append((start, i))
                start = None
        if start is not None:
            out.append((start, len(flags)))
        return out

    sound = runs([not s for s in silent])
    if not sound:
        return None, len(samples) / rate
    intro_end = sound[0][1]
    for a, b in runs(silent):
        if a >= intro_end and (b - a) * 0.02 >= GAP_SEC:
            return b * 0.02, len(samples) / rate
    return None, len(samples) / rate


def convert(src: str, dst: str, cut: float, ff: str) -> bool:
    filters = (
        "highpass=f=60,"
        "silenceremove=start_periods=1:start_duration=0:start_silence=0.1:"
        "start_threshold=-45dB:detection=peak,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0:start_silence=0.1:"
        "start_threshold=-45dB:detection=peak,"
        "areverse,"
        "loudnorm=I=-18:TP=-3:LRA=11"
    )
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-i", src, "-ss", f"{cut:.2f}",
        "-af", filters, "-ac", "1", "-ar", "24000",
        "-c:a", "pcm_s16le", "-map_metadata", "-1", dst,
    ]
    return subprocess.run(cmd, check=False).returncode == 0 and os.path.exists(dst)


def main() -> int:
    ap = argparse.ArgumentParser(description="Подготовка референса голоса")
    ap.add_argument("--in", dest="src", required=True, help="папка с WAV из MIDA")
    ap.add_argument("--out", dest="dst", required=True, help="куда сложить результат")
    ap.add_argument("--skip", type=float, default=None,
                    help="принудительно срезать N секунд у всех файлов")
    args = ap.parse_args()

    if not os.path.isdir(args.src):
        print(f"Нет папки: {args.src}")
        return 1
    os.makedirs(args.dst, exist_ok=True)
    ff = ffmpeg_path()

    ok = no_voice = 0
    for src in sorted(glob.glob(os.path.join(args.src, "*.wav"))):
        name = os.path.basename(src)
        dst = os.path.join(args.dst, name)
        onset, total = speech_onset(src)

        if args.skip is not None:
            cut, why = args.skip, "принудительно"
        elif onset is not None and MIN_ONSET <= onset <= MAX_ONSET and total - onset >= MIN_TAIL:
            cut, why = max(0.0, onset - 0.05), f"речь с {onset:.2f}с"
        else:
            no_voice += 1
            reason = "речь не найдена" if onset is None else f"речь с {onset:.1f}с — подозрительно"
            print(f"  ПРОПУСК {name}: {reason}")
            continue

        if convert(src, dst, cut, ff):
            ok += 1
            print(f"  {name}: срез {cut:.2f}с ({why})")
        else:
            print(f"  ОШИБКА {name}: ffmpeg не смог")

    print(f"\nГотово: {ok} файлов -> {args.dst}")
    if no_voice:
        print(f"Пропущено без голоса: {no_voice} (проверь вручную)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
