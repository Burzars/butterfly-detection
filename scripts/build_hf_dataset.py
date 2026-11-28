"""Собирает папку датасета для Hugging Face: 400 фото + metadata.jsonl (golden-рамки) + README.md.

Опубликовано: https://huggingface.co/datasets/BurzArs/butterfly-detection

    python scripts/download_images.py                       # 400 фото → data/images/
    python scripts/build_hf_dataset.py --images data/images --out hf_dataset
    hf upload BurzArs/butterfly-detection hf_dataset . --repo-type dataset

Фото не перекодируются: файлы копируются (жёсткой ссылкой, если можно) и сверяются по SHA-256
с data/sources_and_labels.jsonl. Описание датасета — data/hf_dataset_card.md. Рамки — из golden/golden.jsonl без изменений (поле boxes)
и в пикселях COCO [x, y, w, h] (поле objects — по нему просмотрщик Hugging Face рисует рамки).
"""
import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def read_jsonl(path):
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--images", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--card", default=str(REPO / "data/hf_dataset_card.md"))
    a = p.parse_args()
    images, out = Path(a.images), Path(a.out)
    sources = read_jsonl(REPO / "data/sources_and_labels.jsonl")
    golden = {r["photo_id"]: r for r in read_jsonl(REPO / "golden/golden.jsonl")}
    assert len(sources) == len(golden) == 400 and {r["photo_id"] for r in sources} == set(golden)

    split = out / "test"
    if out.exists():
        shutil.rmtree(out)
    split.mkdir(parents=True)
    rows = []
    for s in sources:
        pid = s["photo_id"]
        name = f"{pid}.jpg"
        src, dst = images / name, split / name
        if hashlib.sha256(src.read_bytes()).hexdigest() != s["sha256"]:
            raise ValueError(f"SHA-256 не совпадает: {name}")
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)
        w, h = s["original_dimensions"]["width"], s["original_dimensions"]["height"]
        boxes = golden[pid]["boxes"]
        rows.append({
            "file_name": name,
            "photo_id": pid,
            "width": w,
            "height": h,
            "source_group": s["source_group"],
            "tags": s["tags"],
            "boxes": boxes,
            "objects": {
                "bbox": [[round(b["left"] * w, 2), round(b["top"] * h, 2),
                          round(b["width"] * w, 2), round(b["height"] * h, 2)] for b in boxes],
                "category": [0] * len(boxes),
            },
            "taxon_id": s["taxon_id"],
            "taxon_name": s["taxon_name"],
            "license": "CC0 1.0",
            "observer_login": s["observer_login"],
            "observation_url": s["observation_url"],
            "photo_url": s["photo_url"],
            "sha256": s["sha256"],
        })
    with (split / "metadata.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    shutil.copy2(a.card, out / "README.md")
    n_boxes = sum(len(r["boxes"]) for r in rows)
    n_empty = sum(not r["boxes"] for r in rows)
    print(f"Готово: {out} — фото {len(rows)}, рамок {n_boxes}, без бабочек {n_empty}")


if __name__ == "__main__":
    main()
