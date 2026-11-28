from __future__ import annotations

import math
from pathlib import Path

from .data import (checked_box, file_sha, load_manifest, manifest_hash, read_json,
                   read_jsonl, validate_predictions, write_json, write_jsonl)


def from_normalized(box, image):
    keys = ("left", "top", "width", "height")
    values = [box[k] for k in keys]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError("Normalized box values must be finite numbers")
    left, top, width, height = values
    if width <= 0 or height <= 0 or min(left, top) < 0 or left + width > 1 + 1e-9 or top + height > 1 + 1e-9:
        raise ValueError(f"Invalid normalized box: {box}")
    w, h = image["width"], image["height"]
    return checked_box([left*w, top*h, min(1., left+width)*w, min(1., top+height)*h], w, h)


def to_normalized(box, image):
    x1, y1, x2, y2 = checked_box(box, image["width"], image["height"])
    return {"left": x1/image["width"], "top": y1/image["height"],
            "width": (x2-x1)/image["width"], "height": (y2-y1)/image["height"]}


def assignment_rows(path, manifest, *, allow_errors=False):
    by_id = {r["photo_id"]: r for r in manifest["images"]}
    rows = {}
    for source in read_jsonl(path):
        photo_id = source.get("photo_id")
        if isinstance(photo_id, bool) or not isinstance(photo_id, int) or photo_id not in by_id or photo_id in rows:
            raise ValueError(f"Unknown, repeated or noninteger photo_id in {path}: {photo_id!r}")
        image = by_id[photo_id]
        boxes = source.get("boxes")
        if boxes is None and source.get("error") is not None and allow_errors:
            boxes = []
        if not isinstance(boxes, list):
            raise ValueError(f"boxes must be a list for photo_id={photo_id}")
        if source.get("error") is not None and not allow_errors:
            raise ValueError(f"Unresolved processing/annotation error for photo_id={photo_id}: {source['error']}")
        detections, has_scores = [], True
        for box in boxes:
            score = box.get("score", 1.)
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError(f"Invalid detection confidence for photo_id={photo_id}")
            detections.append({"bbox": from_normalized(box, image), "category_id": 1, "score": score})
            has_scores &= "score" in box
        if (source.get("time_sec") is not None and source.get("elapsed_s") is not None
                and source["time_sec"] != source["elapsed_s"]):
            raise ValueError(f"Conflicting time_sec/elapsed_s for photo_id={photo_id}")
        row = {**image, "detections": detections,
               "status": "ok" if source.get("error") is None else "error",
               "score_type": "detector_confidence" if has_scores and detections else "constant_unranked",
               "elapsed_s": source.get("time_sec") if source.get("time_sec") is not None else source.get("elapsed_s"),
               "model_s": source.get("model_s")}
        if source.get("error") is not None:
            row["error"] = str(source["error"])
        for key in ("elapsed_s", "model_s"):
            value = row[key]
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                raise ValueError(f"Invalid {key} for photo_id={photo_id}")
        rows[photo_id] = row
    missing = set(by_id) - rows.keys()
    if missing:
        raise ValueError(f"Missing {len(missing)} photo_ids in {path}: {sorted(missing)[:5]}. Empty images also need rows.")
    return [rows[r["photo_id"]] for r in manifest["images"]]


def public_rows(records):
    """Team interchange format; Qwen scores remain a technical constant."""
    result = []
    for row in records:
        ok = row["status"] == "ok"
        result.append({"photo_id": row["photo_id"],
                       "boxes": [{**to_normalized(d["bbox"], row), "score": d["score"]}
                                 for d in row["detections"]] if ok else None,
                       "error": None if ok else row.get("error", "Unknown processing error"),
                       "time_sec": row.get("elapsed_s")})
    return result


def coco_truth(path, manifest):
    source = read_json(path)
    by_name = {r["file_name"]: r for r in manifest["images"]}
    ids, truth = {}, {r["file_name"]: [] for r in manifest["images"]}
    for image in source["images"]:
        name = image["file_name"]
        if name not in by_name or name in ids.values() or image["id"] in ids:
            raise ValueError(f"Unknown/repeated COCO image: {name}")
        if any(image[k] != by_name[name][k] for k in ("width", "height")):
            raise ValueError(f"COCO dimensions differ for {name}; check EXIF orientation")
        ids[image["id"]] = name
    if set(ids.values()) != set(by_name):
        raise ValueError("COCO images must cover the complete manifest, including negative photographs")
    categories = source.get("categories", [])
    if len(categories) != 1:
        raise ValueError("COCO golden set must contain exactly one adult butterfly+moth category")
    category_id = categories[0]["id"]
    annotation_ids = set()
    for annotation in source["annotations"]:
        if annotation["id"] in annotation_ids:
            raise ValueError("Repeated COCO annotation id")
        annotation_ids.add(annotation["id"])
        if annotation.get("iscrowd", 0) or annotation.get("ignore", 0):
            raise ValueError("Resolve crowd/ignored annotations into individual reviewed boxes before evaluation")
        if annotation["category_id"] != category_id:
            raise ValueError("Unexpected COCO target category")
        name = ids[annotation["image_id"]]
        image = by_name[name]
        x, y, w, h = annotation["bbox"]
        truth[name].append(checked_box([x, y, x+w, y+h], image["width"], image["height"]))
    return truth


def load_truth(path, manifest):
    if Path(path).suffix.lower() == ".json":
        return coco_truth(path, manifest)
    return {r["file_name"]: [d["bbox"] for d in r["detections"]]
            for r in assignment_rows(path, manifest)}


def import_predictions(args):
    manifest, _ = load_manifest(args.manifest)
    run = Path(args.run)
    if run.exists() and any(run.iterdir()):
        raise ValueError(f"Import directory is not empty: {run}")
    if args.format == "assignment":
        rows = assignment_rows(args.input, manifest, allow_errors=True)
    else:
        validated = validate_predictions(args.input, manifest)
        rows = [validated[r["file_name"]] for r in manifest["images"]]
    run.mkdir(parents=True, exist_ok=True)
    config = {"schema_version": 1, "backend": "external", "model_role": args.role,
              "model": args.model, "manifest_hash": manifest_hash(manifest),
              "source_sha256": file_sha(args.input), "source_format": args.format,
              "metadata": read_json(args.metadata) if args.metadata else {"settings": "NOT PROVIDED"}}
    write_json(run / "config.json", config)
    runtime = config["metadata"].get("runtime", {"device": "unreported", "timing_scope": "unreported"})
    write_json(run / "runtime.json", runtime)
    write_jsonl(run / "predictions.jsonl", rows)
    write_jsonl(run / "predictions_public.jsonl", public_rows(rows))
    write_json(run / "summary.json", {"expected": len(rows), "ok": sum(r["status"] == "ok" for r in rows),
                                     "errors": sum(r["status"] != "ok" for r in rows)})
    return {"imported": len(rows), "run": str(run)}


def export_submission(args):
    manifest, _ = load_manifest(args.manifest)
    if args.expected_count is not None and len(manifest["images"]) != args.expected_count:
        raise ValueError(f"Expected {args.expected_count} images, got {len(manifest['images'])}")
    rows = validate_predictions(args.predictions, manifest)
    result = [{"photo_id": image["photo_id"],
               "boxes": [to_normalized(d["bbox"], image) for d in rows[image["file_name"]]["detections"]],
               "error": None} for image in manifest["images"]]
    # Write to a staging path; invalid/oversized files never replace a valid submission.
    staging = Path(args.out).with_name(Path(args.out).name + ".pending")
    write_jsonl(staging, result)
    if staging.stat().st_size > 5 * 1024 * 1024:
        staging.unlink()
        raise ValueError("Submission exceeds the 5 MiB limit")
    assignment_rows(staging, manifest)
    staging.replace(args.out)
    return {"file": str(args.out), "images": len(result), "bytes": Path(args.out).stat().st_size}
