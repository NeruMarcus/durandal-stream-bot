"""Подготовка датасета для обучения RVC из монологов Дюрандаля.

В выгрузке MIDA у многих файлов одинаковое служебное начало (радиоэффект
2.0-4.0 с), которое повторяется десятки раз. Если оставить его, модель
выучит эффект вместо голоса. Скрипт находит общий префикс по корреляции
волновых окон и срезает его, затем убирает тишину по краям и выравнивает
уровень. Результат - 48 кГц, моно, PCM 16 бит.

Запуск (из корня проекта):
    rvc_env\\Scripts\\python tools\\prepare_rvc_dataset.py ^
        --in "C:\\...\\mrthn-unpack\\resource" --out temp\\rvc_dataset\\durandal_v2
"""

import argparse
import glob
import json
import os
import sys

import numpy as np
import soundfile as sf
from scipy import signal

SR = 48000
# Окна корреляции: 50 мс с шагом 25 мс. Порог 0.5 отделяет "тот же звук"
# от "разные слова"; 0.9 на первом окне отсекает заведомо разные файлы.
WIN = int(0.05 * SR)
STEP = int(0.025 * SR)
PAIR_HEAD = int(0.5 * SR)
MIN_SHARED = 0.8          # меньше 0.8 с - это не служебная вставка
MAX_SHARED = 6.0          # дальше уже содержание, а не префикс
SILENCE_DB = -45.0
KEEP_EDGE = 0.05
MIN_CLIP = 2.0


def load(path: str) -> np.ndarray:
    y, sr = sf.read(path, dtype="float32", always_2d=True)
    y = y.mean(axis=1)
    if sr != SR:
        y = signal.resample_poly(y, SR, sr).astype(np.float32)
    return y


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    if np.std(a) < 1e-7 or np.std(b) < 1e-7:
        return 1.0 if np.std(a) < 1e-7 and np.std(b) < 1e-7 else 0.0
    return float(np.corrcoef(a, b)[0, 1])


def shared_prefix(a: np.ndarray, b: np.ndarray) -> float:
    """Сколько секунд от начала файлы звучат одинаково."""
    if len(a) < PAIR_HEAD or len(b) < PAIR_HEAD:
        return 0.0
    if _corr(a[:PAIR_HEAD], b[:PAIR_HEAD]) < 0.9:
        return 0.0
    limit = int(min(len(a), len(b), MAX_SHARED * SR))
    t = 0
    while t + WIN <= limit:
        if _corr(a[t:t + WIN], b[t:t + WIN]) < 0.5:
            return t / SR
        t += STEP
    return limit / SR


def trim_edges(y: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Срезает тишину в начале и в конце, оставляя KEEP_EDGE."""
    frame = int(0.02 * SR)
    rms = np.sqrt(np.convolve(y.astype(np.float64) ** 2,
                              np.ones(frame) / frame, mode="same") + 1e-12)
    db = 20 * np.log10(rms + 1e-12)
    peak_db = float(np.max(db))
    threshold = max(SILENCE_DB, peak_db - 35.0)
    voiced = np.where(db > threshold)[0]
    if not len(voiced):
        return y, 0.0, 0.0
    start = max(0, int(voiced[0] - KEEP_EDGE * SR))
    end = min(len(y), int(voiced[-1] + KEEP_EDGE * SR))
    return y[start:end], start / SR, (len(y) - end) / SR


def normalize(y: np.ndarray) -> np.ndarray:
    y = y - float(np.mean(y))
    sos = signal.butter(5, 50 / (SR / 2), btype="high", output="sos")
    y = signal.sosfilt(sos, y).astype(np.float32)
    rms = float(np.sqrt(np.mean(y.astype(np.float64) ** 2)) + 1e-12)
    y = y * (10 ** (-20 / 20) / rms)
    peak = float(np.max(np.abs(y)))
    if peak > 0.95:
        y = y * (0.95 / peak)
    return y


def main() -> int:
    ap = argparse.ArgumentParser(description="Датасет RVC из монологов")
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.src, "*.wav")))
    if len(files) < 2:
        print(f"мало файлов в {args.src}")
        return 1
    os.makedirs(args.dst, exist_ok=True)

    data = {os.path.basename(f): load(f) for f in files}
    names = list(data)
    print(f"файлов: {len(names)}, исходно: {sum(len(y) for y in data.values()) / SR / 60:.1f} мин")

    # Общий префикс ищем только у пар, совпавших в первые 0.5 с: иначе
    # 73 файла дают 2600 пар и минуты на пустые сравнения.
    shared = {n: 0.0 for n in names}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            s = shared_prefix(data[a], data[b])
            if s > shared[a]:
                shared[a] = s
            if s > shared[b]:
                shared[b] = s

    manifest, total = {}, 0.0
    for n in names:
        y = data[n]
        orig = len(y) / SR
        cut = shared[n] if shared[n] >= MIN_SHARED else 0.0
        if cut:
            y = y[int(cut * SR):]
        y, lead, tail = trim_edges(y)
        if len(y) / SR < MIN_CLIP:
            print(f"  пропуск {n}: после обрезки {len(y) / SR:.1f} с")
            continue
        # 10 мс фейда: обрезка может попасть на середину волны.
        fade = int(0.01 * SR)
        if len(y) > 2 * fade:
            y[:fade] *= np.linspace(0, 1, fade)
            y[-fade:] *= np.linspace(1, 0, fade)
        y = normalize(y)
        sf.write(os.path.join(args.dst, n), y, SR, subtype="PCM_16")
        final = len(y) / SR
        total += final
        manifest[n] = {
            "orig_sec": round(orig, 2),
            "shared_prefix_sec": round(cut, 2),
            "lead_trim_sec": round(lead, 2),
            "tail_trim_sec": round(tail, 2),
            "final_sec": round(final, 2),
        }
        print(f"  {n}: {orig:.1f} -> {final:.1f} с (префикс {cut:.2f}, тишина {lead:.2f}/{tail:.2f})")

    with open(os.path.join(args.dst, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    print(f"\nитог: {len(manifest)} файлов, {total / 60:.1f} мин -> {args.dst}")
    assert len(manifest) >= 60, "потерялось слишком много файлов"
    assert total >= 7 * 60, "датасета мало для RVC"
    assert all(v["final_sec"] >= MIN_CLIP for v in manifest.values())
    print("проверка: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
