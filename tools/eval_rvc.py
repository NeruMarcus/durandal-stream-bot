"""A/B-оценка RVC-моделей на одинаковых фразах.

Запускает infer_cli.py с параметрами бота (Svetlana -11, rmvpe, 24 кГц,
index_rate 0), считает длительность/уровень/F0/спектр и собирает HTML
с плеерами, чтобы прослушать результат утром.

Запуск:
    rvc_env\\Scripts\\python tools\\eval_rvc.py ^
        --models durandal_v1_40k_e3000_s93000.pth,durandal_v2_40k_e250_s*.pth
"""

import argparse
import glob
import html
import json
import os
import subprocess
import sys

import librosa
import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEBUI = os.path.join(ROOT, "models", "rvc_webui")
WEIGHTS = os.path.join(WEBUI, "assets", "weights")
PY = os.path.join(ROOT, "rvc_env", "Scripts", "python.exe")
OUT = os.path.join(ROOT, "temp", "rvc_eval")
REF_DIR = os.path.join(ROOT, "voice_samples", "selected")
NEW_DIR = os.path.join(ROOT, "temp", "rvc_dataset", "durandal_v2")


def audio_stats(path: str) -> dict:
    y, sr = sf.read(path, dtype="float32", always_2d=True)
    y = y.mean(axis=1)
    dur = len(y) / sr
    rms = float(np.sqrt(np.mean(y.astype(np.float64) ** 2)))
    peak = float(np.max(np.abs(y)))
    clip = float(np.mean(np.abs(y) > 0.999))
    y16 = librosa.resample(y, orig_sr=sr, target_sr=16000)
    # pyin на радиоэффекте почти не даёт voiced-кадров; yin устойчивее,
    # а тишину отсекаем по нижнему порогу RMS.
    frame_rms = librosa.feature.rms(y=y16, frame_length=1024, hop_length=256)[0]
    f0 = librosa.yin(y16, fmin=50, fmax=400, sr=16000, frame_length=1024)
    n = min(len(f0), len(frame_rms))
    mask = frame_rms[:n] > np.percentile(frame_rms[:n], 30)
    vals = f0[:n][mask & np.isfinite(f0[:n])]
    f0_med = float(np.median(vals)) if len(vals) else 0.0
    cent = float(np.mean(librosa.feature.spectral_centroid(y=y, sr=sr)))
    mfcc = np.mean(librosa.feature.mfcc(y=y, sr=sr, n_mfcc=20), axis=1)[1:]
    return {
        "dur": round(dur, 2), "rms": round(rms, 4), "peak": round(peak, 3),
        "clip_pct": round(clip * 100, 3), "f0_med": round(f0_med, 1),
        "centroid": round(cent, 0), "mfcc": mfcc,
    }


def ref_stats(directory: str, limit: int = 20) -> dict:
    rows = []
    for p in sorted(glob.glob(os.path.join(directory, "*.wav")))[:limit]:
        rows.append(audio_stats(p))
    f0 = [r["f0_med"] for r in rows if r["f0_med"]]
    cent = [r["centroid"] for r in rows]
    mfcc = np.mean([r["mfcc"] for r in rows], axis=0)
    return {"f0_med": float(np.median(f0)), "centroid": float(np.mean(cent)),
            "mfcc": mfcc}


def cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


def run_model(model: str, inp: str, out: str) -> bool:
    env = os.environ.copy()
    env["weight_root"] = WEIGHTS
    env["index_root"] = WEIGHTS
    env["rmvpe_root"] = os.path.join(WEBUI, "assets", "rmvpe")
    env["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PATH"] = os.path.join(ROOT, "rvc_env", "Scripts") + os.pathsep + env.get("PATH", "")
    cmd = [
        PY, "tools/infer_cli.py",
        "--model_name", model,
        "--input_path", inp,
        "--opt_path", out,
        "--index_rate", "0.0",
        "--f0up_key", "-11",
        "--f0method", "rmvpe",
        "--device", "cuda:0",
        "--is_half", "True",
        "--resample_sr", "24000",
        "--rms_mix_rate", "0.33",
        "--protect", "0.33",
        "--filter_radius", "3",
    ]
    r = subprocess.run(cmd, cwd=WEBUI, env=env, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(out):
        print(f"  ошибка {model} / {os.path.basename(inp)}: {r.stderr.strip()[-300:]}")
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="через запятую; * допустим")
    ap.add_argument("--inputs", default=os.path.join(OUT, "input_*.mp3"))
    args = ap.parse_args()

    models = []
    for item in args.models.split(","):
        item = item.strip()
        if not item:
            continue
        if "*" in item:
            models += [os.path.basename(p) for p in sorted(glob.glob(os.path.join(WEIGHTS, item)))]
        else:
            models.append(os.path.basename(item))
    if not models:
        print("модели не найдены")
        return 1
    inputs = sorted(glob.glob(args.inputs))
    if not inputs:
        print("входные фразы не найдены")
        return 1
    os.makedirs(OUT, exist_ok=True)

    ref = ref_stats(REF_DIR)
    new = ref_stats(NEW_DIR)
    print(f"старый дубль: F0={ref['f0_med']} Гц, centroid={ref['centroid']:.0f} Гц")
    print(f"новый датасет: F0={new['f0_med']} Гц, centroid={new['centroid']:.0f} Гц")

    rows = []
    for model in models:
        stem = model.rsplit(".", 1)[0]
        for inp in inputs:
            out = os.path.join(OUT, f"{stem}__{os.path.splitext(os.path.basename(inp))[0]}.wav")
            print(f"  {model} <- {os.path.basename(inp)}")
            if not run_model(model, inp, out):
                continue
            s = audio_stats(out)
            mfcc = s.pop("mfcc")
            s.update(model=model, input=os.path.basename(inp), file=os.path.basename(out))
            s["mfcc_old"] = round(cos(mfcc, ref["mfcc"]), 4)
            s["mfcc_new"] = round(cos(mfcc, new["mfcc"]), 4)
            rows.append(s)

    # mfcc уже израсходован выше; пересчитывать не нужно.

    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)

    lines = ["модель | фраза | длит. | RMS | пик | клип% | F0 | centroid | MFCC~старый | MFCC~новый"]
    for r in rows:
        lines.append(
            f"{r['model']} | {r['input']} | {r['dur']}с | {r['rms']} | {r['peak']} | "
            f"{r['clip_pct']} | {r['f0_med']} | {r['centroid']:.0f} | {r['mfcc_old']} | {r['mfcc_new']}"
        )
    text = ("\n".join(lines)
            + f"\nстарый дубль: F0={ref['f0_med']} centroid={ref['centroid']:.0f}\n"
            + f"новый датасет: F0={new['f0_med']} centroid={new['centroid']:.0f}\n")
    open(os.path.join(OUT, "report.txt"), "w", encoding="utf-8").write(text)
    print(text)

    by_input = {}
    for r in rows:
        by_input.setdefault(r["input"], []).append(r)
    parts = ["<meta charset='utf-8'><title>Durandal RVC A/B</title>",
             "<style>body{font:14px sans-serif;background:#111;color:#ddd;max-width:900px;margin:20px auto}"
             "table{border-collapse:collapse;width:100%}td,th{border:1px solid #333;padding:4px}"
             "audio{width:320px}</style><h1>Durandal RVC A/B</h1>",
             f"<p>Старый дубль: F0 {ref['f0_med']} Гц, centroid {ref['centroid']:.0f} Гц. "
             f"Новый датасет: F0 {new['f0_med']} Гц, centroid {new['centroid']:.0f} Гц.</p>"]
    for inp, items in by_input.items():
        parts.append(f"<h2>{html.escape(inp)}</h2><table><tr><th>модель</th><th>плеер</th>"
                     "<th>F0</th><th>centroid</th><th>MFCC~старый</th><th>MFCC~новый</th></tr>")
        for r in items:
            parts.append(
                f"<tr><td>{html.escape(r['model'])}</td>"
                f"<td><audio controls src='{html.escape(r['file'])}'></audio></td>"
                f"<td>{r['f0_med']}</td><td>{r['centroid']:.0f}</td>"
                f"<td>{r['mfcc_old']}</td><td>{r['mfcc_new']}</td></tr>"
            )
        parts.append("</table>")
    open(os.path.join(OUT, "index.html"), "w", encoding="utf-8").write("\n".join(parts))
    print(f"HTML: {os.path.join(OUT, 'index.html')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
