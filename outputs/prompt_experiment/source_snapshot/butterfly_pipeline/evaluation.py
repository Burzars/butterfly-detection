from __future__ import annotations

import csv
import time
from pathlib import Path

import numpy as np

from .data import (file_sha, load_manifest, manifest_hash, read_json,
                   validate_predictions, write_json, write_jsonl)
from .formats import load_truth, public_rows
from .geometry import match, nms, prf


def metrics(records, truth, images):
    counts = {"tp": 0, "fp": 0, "fn": 0}
    strict = {"tp": 0, "fp": 0, "fn": 0}
    cases, elapsed, model_times = [], [], []
    negative_images = negative_fp_images = negative_fp_boxes = 0
    for image in images:
        name = image["file_name"]
        row, boxes = records[name], truth[name]
        a = match(row["detections"], boxes, iou_threshold=0.5)
        b = match(row["detections"], boxes, iou_threshold=0.75)
        for key in counts:
            counts[key] += a[key]
            strict[key] += b[key]
        if not boxes:
            negative_images += 1
            negative_fp_images += bool(row["detections"])
            negative_fp_boxes += len(row["detections"])
        if row.get("elapsed_s") is not None:
            elapsed.append(row["elapsed_s"])
        if row.get("model_s") is not None:
            model_times.append(row["model_s"])
        cases.append({"photo_id": image["photo_id"], "file_name": name, "group": image.get("group", "ungrouped"),
                      "gt_boxes": len(boxes), "pred_boxes": len(row["detections"]),
                      **{k: a[k] for k in counts}, "f1_50": prf(a["tp"], a["fp"], a["fn"])["f1"],
                      "fp_75": b["fp"], "fn_75": b["fn"]})
    enough_times = len(elapsed) == len(images)
    result = {"images": len(images), **counts, **prf(**counts),
              "f1_75": prf(**strict)["f1"], "tp_75": strict["tp"], "fp_75": strict["fp"], "fn_75": strict["fn"],
              "box_errors": counts["fp"] + counts["fn"],
              "images_with_errors": sum(bool(c["fp"] or c["fn"]) for c in cases),
              "negative_images": negative_images, "negative_fp_images": negative_fp_images,
              "negative_fp_boxes": negative_fp_boxes,
              "negative_image_fp_rate": negative_fp_images / negative_images if negative_images else None,
              "mean_elapsed_s": float(np.mean(elapsed)) if enough_times else None,
              "total_elapsed_s": float(sum(elapsed)) if enough_times else None,
              "p95_elapsed_s": float(np.percentile(elapsed, 95)) if enough_times else None,
              "mean_model_s": float(np.mean(model_times)) if len(model_times) == len(images) else None,
              "timed_images": len(elapsed)}
    return result, cases


def postprocess(args):
    manifest, _ = load_manifest(args.manifest)
    source = Path(args.source)
    records = validate_predictions(source / "predictions.jsonl", manifest)
    if not 0 <= args.score_threshold <= 1 or not 0 < args.nms_iou <= 1:
        raise ValueError("Invalid score/NMS threshold")
    config = {"schema_version": 1, "backend": "postprocess", "model_role": read_json(source / "config.json")["model_role"],
              "manifest_hash": manifest_hash(manifest), "source_config": read_json(source / "config.json"),
              "source_prediction_sha256": file_sha(source / "predictions.jsonl"),
              "score_threshold": args.score_threshold, "nms_iou": args.nms_iou}
    run = Path(args.run)
    if (run / "config.json").exists():
        if read_json(run / "config.json") == config:
            if (run / "predictions.jsonl").exists():
                existing = validate_predictions(run / "predictions.jsonl", manifest)
                if not (run / "predictions_public.jsonl").exists():
                    write_jsonl(run / "predictions_public.jsonl", public_rows(list(existing.values())))
                if not (run / "summary.json").exists():
                    write_json(run / "summary.json", {"complete": True, "images": len(existing),
                               "timing_note": "Source image latency plus measured extra postprocess; no second model run"})
                return {"reused": str(run)}
        else:
            raise ValueError("Postprocess run exists with different settings; choose another directory")
    elif run.exists() and any(run.iterdir()):
        raise ValueError(f"Nonempty output directory: {run}")
    output = []
    for image in manifest["images"]:
        row = dict(records[image["file_name"]])
        start = time.perf_counter()
        selected = [d for d in row["detections"] if d["score"] >= args.score_threshold]
        row["detections"] = nms(selected, args.nms_iou)
        duration = time.perf_counter() - start
        row["extra_postprocess_s"] = duration
        row["elapsed_s"] = row["elapsed_s"] + duration if row.get("elapsed_s") is not None else None
        output.append(row)
    runtime = read_json(source / "runtime.json") if (source / "runtime.json").exists() else {}
    runtime["reused_inference"] = True
    write_json(run / "config.json", config)
    write_json(run / "runtime.json", runtime)
    write_jsonl(run / "predictions.jsonl", output)
    write_jsonl(run / "predictions_public.jsonl", public_rows(output))
    write_json(run / "summary.json", {"complete": True, "images": len(output),
                                     "timing_note": "Source image latency plus measured extra postprocess; no second model run"})
    return {"images": len(output), "run": str(run)}


def parse_runs(values):
    runs = {}
    for value in values:
        if "=" not in value:
            raise ValueError("--run expects NAME=DIRECTORY")
        name, path = value.split("=", 1)
        if not name or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in name) or name in runs:
            raise ValueError(f"Invalid/repeated run name: {name!r}")
        runs[name] = Path(path)
    return runs


def qwen_spec(config):
    if config["backend"] == "qwen":
        return config, []
    if config["backend"] == "postprocess":
        base, steps = qwen_spec(config["source_config"])
        return base, steps + [{"score_threshold": config["score_threshold"], "nms_iou": config["nms_iou"]}]
    return None, []


def compare(args):
    manifest, _ = load_manifest(args.manifest)
    truth = load_truth(args.gold, manifest)
    runs = parse_runs(args.run)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    leaderboard, configs, runtimes, group_rows = [], {}, {}, []
    for name, run in runs.items():
        config = read_json(run / "config.json")
        if config["manifest_hash"] != manifest_hash(manifest):
            raise ValueError(f"Run {name} used a different manifest")
        records = validate_predictions(run / "predictions.jsonl", manifest)
        summary, cases = metrics(records, truth, manifest["images"])
        summary["configuration"] = name
        summary["model_role"] = config["model_role"]
        summary["technical_errors"] = 0
        groups = {}
        for group in sorted({r.get("group", "ungrouped") for r in manifest["images"]}):
            selected = [r for r in manifest["images"] if r.get("group", "ungrouped") == group]
            groups[group] = metrics(records, truth, selected)[0]
            group_rows.append({"configuration": name, "group": group, **groups[group]})
        write_json(out / f"{name}_metrics.json", {"all": summary, "groups": groups})
        write_jsonl(out / f"{name}_per_image.jsonl", cases)
        leaderboard.append(summary)
        configs[name] = config
        runtimes[name] = read_json(run / "runtime.json") if (run / "runtime.json").exists() else {}
    roles = {r["model_role"] for r in leaderboard}
    mandatory = {"qwen", "grounding_dino", "owlv2"}
    complete = mandatory <= roles
    timing_keys = {(r.get("device"), r.get("platform"), r.get("timing_scope")) for r in runtimes.values()}
    timing_comparable = (len(timing_keys) == 1 and all(r.get("device") not in (None, "unreported")
                        and r.get("timing_scope") not in (None, "unreported") for r in runtimes.values())
                        and all(r["mean_elapsed_s"] is not None for r in leaderboard))
    leaderboard.sort(key=lambda row: (-row["f1"], row["mean_elapsed_s"] if timing_comparable else 0., row["configuration"]))
    write_json(out / "leaderboard.json", {"complete_three_models": complete, "timing_comparable": timing_comparable,
                                         "manifest_hash": manifest_hash(manifest), "gold_sha256": file_sha(args.gold),
                                         "rows": leaderboard})
    with (out / "leaderboard.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(leaderboard[0]))
        writer.writeheader()
        writer.writerows(leaderboard)
    with (out / "groups.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(group_rows[0]))
        writer.writeheader()
        writer.writerows(group_rows)
    by_name = {row["configuration"]: row for row in leaderboard}
    experiments = []
    for name, config in configs.items():
        if config["backend"] != "postprocess":
            continue
        parents = [key for key, value in configs.items() if value == config["source_config"]]
        factors = []
        if config["score_threshold"] > 0:
            factors.append("confidence threshold")
        if config["nms_iou"] < 1:
            factors.append("duplicate-box removal")
        for parent in parents:
            before, after = by_name[parent], by_name[name]
            delta = {key: after[key]-before[key] for key in ("f1", "precision", "recall", "f1_75", "fp", "fn", "negative_fp_boxes")}
            direction = "увеличился" if delta["f1"] > 1e-12 else ("снизился" if delta["f1"] < -1e-12 else "не изменился")
            experiments.append({"baseline": parent, "variant": name, "factors": factors,
                                "single_factor": len(factors) == 1, "delta_variant_minus_baseline": delta,
                                "observation": f"F1@0.5 {direction}; разница {delta['f1']:+.4f}. Причины проверьте по per_image и галерее; причинный вывод автоматически не делается."})
    write_json(out / "experiments.json", experiments)
    table = ["# Сравнение конфигураций", "", f"Все {len(manifest['images'])} фотографий. Micro F1, максимальное паросочетание.", "",
             "| Конфигурация | F1@0.5 | P@0.5 | R@0.5 | F1@0.75 | FP | FN | FP на пустых | с/фото |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in leaderboard:
        latency = f"{row['mean_elapsed_s']:.3f}" if row["mean_elapsed_s"] is not None else "—"
        table.append(f"| {row['configuration']} | {row['f1']:.4f} | {row['precision']:.4f} | {row['recall']:.4f} | "
                     f"{row['f1_75']:.4f} | {row['fp']} | {row['fn']} | {row['negative_fp_boxes']} | {latency} |")
    table += ["", "Ошибка рамки = FP или FN; ошибка границы может дать одновременно FP и FN.",
              "Подробные результаты по группам: *_metrics.json. Ошибки по фото: *_per_image.jsonl.",
              "Таблица групп: groups.csv. Изменения в дополнительных экспериментах: experiments.json.",
              "Время: чтение фото + preprocessing + inference + postprocessing; загрузка весов и прогрев отдельно.",
              "Для производных NMS-конфигураций используется время исходного inference плюс измеренное время NMS.",
              "Доверительный интервал не оценивался; подбор конфигурации на полном наборе даёт оптимистичную оценку."]
    if not timing_comparable:
        table += ["", "Время разных моделей пока не подтверждено как сопоставимое по устройству и составу измерения; при равном F1 оно не используется."]
    for experiment in experiments:
        table += ["", f"Эксперимент {experiment['baseline']} → {experiment['variant']}: {experiment['observation']}"]
    external_missing = [name for name, config in configs.items() if config["backend"] == "external"
                        and not all(key in config.get("metadata", {}) for key in ("revision", "prompt", "preprocessing", "postprocessing"))]
    if external_missing:
        table += ["", "Не хватает настроек внешних моделей для воспроизведения: " + ", ".join(external_missing) + ". Запросите metadata у участника №4."]
    if not complete:
        table += ["", "Частичный отчёт: пока отсутствуют результаты одной или нескольких обязательных моделей. Итоговая модель не выбрана."]
        (out / "best_config.json").unlink(missing_ok=True)
    else:
        winner = leaderboard[0]["configuration"]
        base, steps = qwen_spec(configs[winner])
        selection = {"schema_version": 1, "configuration": winner, "model_role": configs[winner]["model_role"],
                     "selection_metric": "micro object F1@IoU0.5, maximum-cardinality matching, FULL team dataset",
                     "f1_50": leaderboard[0]["f1"], "manifest_hash": manifest_hash(manifest),
                     "gold_sha256": file_sha(args.gold), "run_config": configs[winner],
                     "prediction_sha256": file_sha(runs[winner] / "predictions.jsonl"),
                     "runtime": runtimes[winner], "qwen_inference": base, "postprocess_steps": steps,
                     "tie_break": "mean elapsed seconds" if timing_comparable else "configuration name"}
        write_json(out / "best_config.json", selection)
        table += ["", f"Выбрана конфигурация **{winner}** по F1@IoU 0.5. Настройки сохранены в best_config.json."]
    (out / "leaderboard.md").write_text("\n".join(table) + "\n", encoding="utf-8")
    if not complete and not args.partial:
        raise ValueError("Need all three mandatory model roles for final selection. Partial report saved; use --partial while waiting.")
    return {"complete_three_models": complete, "leaderboard": str(out / "leaderboard.md")}
