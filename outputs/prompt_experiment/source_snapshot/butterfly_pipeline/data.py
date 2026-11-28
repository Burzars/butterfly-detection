from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import time
from pathlib import Path

from PIL import Image, ImageOps

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_json(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def write_jsonl(path, records):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(path)


def read_jsonl(path, *, journal=False):
    """Only an interrupted final journal line may be recovered, never result files."""
    path = Path(path)
    lines = path.read_bytes().splitlines(keepends=True)
    result = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            result.append(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError):
            if journal and i == len(lines) - 1 and not line.endswith(b"\n"):
                # Keep interrupted bytes as evidence, including partial UTF-8 characters.
                path.with_name(path.name + f".interrupted-tail-{time.time_ns()}").write_bytes(line)
                path.write_bytes(b"".join(lines[:i]))
                break
            raise ValueError(f"Invalid JSONL: {path}, line {i + 1}") from None
        if journal and i == len(lines) - 1 and not line.endswith(b"\n"):
            with path.open('ab') as stream:
                stream.write(b'\n')
    return result


def load_image(path):
    with Image.open(path) as source:
        return ImageOps.exif_transpose(source).convert("RGB")


def prepare(images, out, *, metadata=None, overwrite=False):
    images, out = Path(images).resolve(), Path(out).resolve()
    if out.exists() and not overwrite:
        raise ValueError(f"Manifest exists: {out}. Reuse it, or explicitly use --overwrite.")
    files = sorted(p for p in images.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file())
    if not files:
        raise ValueError(f"No supported photographs in {images}")
    supplied = {}
    if metadata:
        with Path(metadata).open(encoding="utf-8", newline="") as stream:
            for entry in csv.DictReader(stream):
                name = entry["file_name"]
                if name in supplied:
                    raise ValueError(f"Duplicate metadata file_name: {name}")
                supplied[name] = entry
    rows, by_hash, photo_ids = [], {}, set()
    for i, path in enumerate(files, 1):
        image = load_image(path)
        name = path.relative_to(images).as_posix()
        meta = supplied.get(name, {})
        candidate = str(meta.get("photo_id", path.stem))
        if not candidate.isdecimal():
            raise ValueError(f"Cannot infer photo_id for {name}. Use numeric filenames or --metadata CSV (file_name,photo_id,group).")
        photo_id = int(candidate)
        if photo_id in photo_ids:
            raise ValueError(f"Duplicate photo_id: {photo_id}")
        photo_ids.add(photo_id)
        row = {"image_id": i, "photo_id": photo_id, "file_name": name,
               "width": image.width, "height": image.height, "sha256": file_sha(path)}
        if meta.get("group"):
            row["group"] = meta["group"]
        rows.append(row)
        by_hash.setdefault(row["sha256"], []).append(row["file_name"])
    if supplied and set(supplied) != {r["file_name"] for r in rows}:
        raise ValueError("metadata.csv must describe every image exactly once, with no extra filenames")
    value = {"schema_version": 1, "root": os.path.relpath(images, out.parent), "images": rows,
             "coordinate_frame": "exif-transposed original image pixels; xyxy; continuous edges",
             "duplicate_groups": [v for v in by_hash.values() if len(v) > 1]}
    write_json(out, value)
    return value


def load_manifest(path, *, verify=False):
    path = Path(path).resolve()
    value = read_json(path)
    if value.get("schema_version") != 1 or not value.get("images"):
        raise ValueError("Expected a nonempty schema_version=1 manifest")
    root = (path.parent / value["root"]).resolve()
    names, ids, photo_ids = set(), set(), set()
    for row in value["images"]:
        name = row["file_name"]
        if name in names or row["image_id"] in ids or row["photo_id"] in photo_ids:
            raise ValueError("Repeated image name/id in manifest")
        names.add(name)
        ids.add(row["image_id"])
        photo_ids.add(row["photo_id"])
        source = (root / name).resolve()
        if not source.is_relative_to(root):
            raise ValueError(f"Image escapes root: {name}")
        if min(row["width"], row["height"]) <= 0:
            raise ValueError(f"Invalid image dimensions: {name}")
        if verify and file_sha(source) != row["sha256"]:
            raise ValueError(f"Photograph changed since prepare: {name}")
    return value, root


def manifest_hash(manifest):
    # Portable across machines: do not hash an absolute/relative root path.
    return digest(manifest["images"])


def checked_box(box, width, height, *, clip=False):
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError(f"Expected four xyxy coordinates, got {box!r}")
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in box):
        raise ValueError("Coordinates must be finite numbers")
    x1, y1, x2, y2 = map(float, box)
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"Reversed or empty box: {box}")
    if clip:
        # Permit small edge overshoots; reject a probable coordinate-system error.
        if x1 < -0.02 * width or y1 < -0.02 * height or x2 > 1.02 * width or y2 > 1.02 * height:
            raise ValueError(f"Box far outside image: {box}, image={width}x{height}")
        x1, y1, x2, y2 = max(0., x1), max(0., y1), min(float(width), x2), min(float(height), y2)
    elif x1 < 0 or y1 < 0 or x2 > width + 1e-5 or y2 > height + 1e-5:
        raise ValueError(f"Box outside original image: {box}, image={width}x{height}")
    if x2 <= x1 or y2 <= y1:
        raise ValueError("Box becomes empty after clipping")
    return [x1, y1, x2, y2]


def validate_predictions(path, manifest, selected=None):
    expected = {r["file_name"]: r for r in manifest["images"]}
    records = {}
    for row in read_jsonl(path):
        name = row["file_name"]
        if name not in expected or name in records:
            raise ValueError(f"Unknown/repeated prediction image: {name}")
        image = expected[name]
        if any(row.get(k) != image[k] for k in ("image_id", "photo_id", "width", "height")):
            raise ValueError(f"Prediction identity/dimensions differ from manifest: {name}")
        if row.get("status") != "ok":
            raise ValueError(f"Failed prediction for {name}: {row.get('error')}")
        for detection in row["detections"]:
            checked_box(detection["bbox"], image["width"], image["height"])
            score = detection["score"]
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError(f"Invalid detection score: {score}")
            if detection.get("category_id") != 1:
                raise ValueError("The pipeline uses exactly one target class, category_id=1")
        for key in ("elapsed_s", "model_s"):
            value = row.get(key)
            if value is not None and (not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                raise ValueError(f"Invalid {key} for {name}")
        records[name] = row
    missing = {r["file_name"] for r in (selected if selected is not None else manifest["images"])} - records.keys()
    if missing:
        raise ValueError(f"Missing predictions for {len(missing)} images: {sorted(missing)[:5]}")
    return records

