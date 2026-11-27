from __future__ import annotations

import json
import re

from .data import checked_box


def iou(a, b):
    intersection = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return intersection / union if union else 0.


def nms(detections, threshold=0.95):
    if not 0 < threshold <= 1:
        raise ValueError("NMS IoU must be in (0, 1]")
    kept = []
    for _, detection in sorted(enumerate(detections), key=lambda pair: (-pair[1]["score"], pair[0])):
        if not any(iou(detection["bbox"], old["bbox"]) > threshold for old in kept):
            kept.append(detection)
    return kept


def parse_qwen(text, *, width, height, model_width, model_height, family, nms_iou=1.0):
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE).strip()
    # No eval/regex-based coordinate guessing. Malformed/truncated JSON is a failed image.
    value = json.loads(clean)
    if isinstance(value, dict):
        if "detections" in value:
            value = value["detections"]
        elif "bbox_2d" in value:
            value = [value]
    if not isinstance(value, list):
        raise ValueError("Qwen must return a JSON list of detections")
    if family not in {"qwen2.5", "qwen3"}:
        raise ValueError(f"Unknown coordinate family: {family}")
    source_width, source_height = (1000, 1000) if family == "qwen3" else (model_width, model_height)
    detections, clipped = [], 0
    for item in value:
        if not isinstance(item, dict) or item.get("label", "butterfly").lower() not in {
                "butterfly", "moth", "adult butterfly", "adult moth"}:
            raise ValueError(f"Unexpected target label or item: {item!r}")
        raw = item.get("bbox_2d")
        box = checked_box(raw, source_width, source_height, clip=True)
        clipped += box != list(raw)
        box = [box[0] * width / source_width, box[1] * height / source_height,
               box[2] * width / source_width, box[3] * height / source_height]
        detections.append({"bbox": box, "category_id": 1, "score": 1.0})
    kept = nms(detections, nms_iou)
    return kept, {"clipped_boxes": clipped, "nms_removed": len(detections) - len(kept)}


def match(detections, truth, *, score_threshold=0., iou_threshold=0.5):
    """Maximum-cardinality bipartite matching, exactly as specified in the assignment.

    Augmenting paths can reassign earlier pairs. A greedy IoU/score matcher or
    Hungarian assignment maximizing total IoU does NOT guarantee this metric.
    """
    predictions = [d["bbox"] for d in detections if d["score"] >= score_threshold]
    adjacency = [[j for j, box in enumerate(truth) if iou(pred, box) >= iou_threshold]
                 for pred in predictions]
    owners = {}

    def augment(index, visited):
        for j in adjacency[index]:
            if j in visited:
                continue
            visited.add(j)
            if j not in owners or augment(owners[j], visited):
                owners[j] = index
                return True
        return False

    for index in range(len(predictions)):
        augment(index, set())
    overlaps = [iou(predictions[index], truth[j]) for j, index in owners.items()]
    return {"tp": len(owners), "fp": len(predictions) - len(owners), "fn": len(truth) - len(owners),
            "matched_ious": overlaps}


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.
    r = tp / (tp + fn) if tp + fn else 0.
    return {"precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0.}
