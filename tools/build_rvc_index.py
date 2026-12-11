"""Построение faiss-индекса для RVC v2 из извлечённых признаков.

Штатный tools/infer/train-index-v2.py содержит жёстко прописанные пути и
не принимает аргументов. Этот скрипт делает то же самое для конкретного
эксперимента и проверяет, что индекс не пустой.

Запуск:
    rvc_env\\Scripts\\python tools\\build_rvc_index.py ^
        --features models\\rvc_webui\\logs\\durandal_v2\\3_feature768 ^
        --out models\\rvc_webui\\assets\\weights\\added_durandal_v2_40k.index
"""

import argparse
import glob
import os
import sys

import faiss
import numpy as np


def main() -> int:
    ap = argparse.ArgumentParser(description="faiss-индекс RVC v2")
    ap.add_argument("--features", required=True, help="каталог с *.npy")
    ap.add_argument("--out", required=True, help="куда писать .index")
    ap.add_argument("--dim", type=int, default=768, help="размерность признаков")
    ap.add_argument("--centers", type=int, default=10000,
                    help="сколько центров оставить (как в RVC WebUI)")
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.features, "*.npy")))
    if not files:
        print(f"нет *.npy в {args.features}")
        return 1
    vectors = np.concatenate([np.load(f) for f in files], axis=0)
    print(f"файлов: {len(files)}, векторов: {vectors.shape[0]}, размерность: {vectors.shape[1]}")
    assert vectors.shape[1] == args.dim, "не совпала размерность признаков"

    rng = np.random.default_rng(1234)
    vectors = vectors[rng.permutation(len(vectors))]
    if len(vectors) > 2e5:
        from sklearn.cluster import MiniBatchKMeans
        vectors = MiniBatchKMeans(
            n_clusters=args.centers, batch_size=256 * os.cpu_count(),
            compute_labels=False, init="random", random_state=1234,
        ).fit(vectors).cluster_centers_
        print(f"kmeans: {vectors.shape[0]} центров")

    n_ivf = min(int(16 * np.sqrt(len(vectors))), max(1, len(vectors) // 39))
    index = faiss.index_factory(args.dim, f"IVF{n_ivf},Flat")
    faiss.extract_index_ivf(index).nprobe = 1
    index.train(vectors)
    for i in range(0, len(vectors), 8192):
        index.add(vectors[i:i + 8192])
    assert index.ntotal == len(vectors), "индекс добавил не все векторы"
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    faiss.write_index(index, args.out)
    print(f"готово: {args.out} ({os.path.getsize(args.out) / 1e6:.1f} МБ, ntotal={index.ntotal})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
