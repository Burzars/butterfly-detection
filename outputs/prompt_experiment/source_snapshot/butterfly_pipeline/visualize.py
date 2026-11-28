from __future__ import annotations

import html
from pathlib import Path

from PIL import ImageDraw, ImageOps

from .data import load_image, load_manifest, validate_predictions
from .formats import load_truth
from .geometry import match


def visualize(args):
    manifest, root = load_manifest(args.manifest)
    records = validate_predictions(args.predictions, manifest)
    truth = load_truth(args.gold, manifest) if args.gold else None
    images = list(manifest["images"])
    if truth is not None:
        def errors(image):
            result = match(records[image["file_name"]]["detections"], truth[image["file_name"]])
            return result["fp"] + result["fn"]
        images.sort(key=lambda image: (-errors(image), image["photo_id"]))
    if args.limit < 1:
        raise ValueError("--limit must be positive")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8"><title>Проверка рамок</title>',
             '<style>body{font:16px system-ui;background:#f7f7f5;max-width:1100px;margin:auto;padding:24px} '
             'img{max-width:100%;height:auto}figure{margin:24px 0;padding:16px;background:white} '
             'figcaption{padding:8px 0}</style>',
             '<h1>Проверка рамок</h1><p>Зелёный: golden set; пурпурный: модель. '
             'Изображения с наибольшим FP+FN показаны первыми, если передан golden set. '
             'Просмотр не изменяет автоматические предсказания.</p>']
    for image in images[:args.limit]:
        name = image["file_name"]
        canvas = ImageOps.contain(load_image(root / name), (1200, 1000))
        draw = ImageDraw.Draw(canvas)
        sx, sy = canvas.width/image["width"], canvas.height/image["height"]
        def draw_box(box, color, label):
            xy = [box[0]*sx, box[1]*sy, box[2]*sx, box[3]*sy]
            draw.rectangle(xy, outline=color, width=3)
            draw.text((xy[0]+3, max(0, xy[1]-13)), label, fill=color, stroke_width=1, stroke_fill="black")
        if truth is not None:
            for box in truth[name]:
                draw_box(box, "#5cff82", "GT")
        for detection in records[name]["detections"]:
            draw_box(detection["bbox"], "#ff55df", "PRED")
        filename = f"{image['image_id']:06d}.jpg"
        canvas.save(out / filename, quality=92)
        description = f"photo_id={image['photo_id']} · {name} · pred_boxes={len(records[name]['detections'])}"
        if truth is not None:
            matched = match(records[name]["detections"], truth[name])
            description += f" · TP={matched['tp']} FP={matched['fp']} FN={matched['fn']}"
        parts.append(f'<figure><figcaption>{html.escape(description)}</figcaption><img src="{filename}" alt="{html.escape(name, quote=True)}"></figure>')
    parts.append("</html>")
    (out / "index.html").write_text("\n".join(parts), encoding="utf-8")
    return {"gallery": str(out / "index.html"), "images": min(args.limit, len(images))}
