from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .data import load_manifest, prepare, read_json
from .evaluation import compare, postprocess
from .formats import export_submission, import_predictions
from .qwen import DEFAULT_MODEL, doctor, run_inference
from .visualize import visualize


def inference_options(parser):
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--revision", default="main", help="HF revision; resolved commit is recorded and frozen for exam")
    parser.add_argument("--family", choices=["auto", "qwen3", "qwen2.5"], default="auto")
    parser.add_argument("--device", choices=["mps", "cpu", "cuda", "auto"], default="mps")
    parser.add_argument("--dtype", choices=["auto", "float16", "float32", "bfloat16"], default="auto")
    parser.add_argument("--attention", choices=["sdpa", "eager"], default="sdpa")
    parser.add_argument("--prompt", choices=["short", "detailed"], default="detailed")
    parser.add_argument("--min-pixels", type=int, default=64*32*32)
    parser.add_argument("--max-pixels", type=int, default=768*32*32)
    parser.add_argument("--max-new-tokens", type=int, default=1024)
    parser.add_argument("--nms-iou", type=float, default=1.0, help="1 disables NMS")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--limit", type=int, help="Pilot only; partial predictions cannot be scored or exported")
    parser.add_argument("--resume", action="store_true")


def prepare_command(args):
    result = prepare(args.images, args.out, metadata=args.metadata, overwrite=args.overwrite)
    return {"images": len(result["images"]), "duplicate_groups": result["duplicate_groups"], "manifest": args.out}


def exam(args):
    manifest, _ = load_manifest(args.manifest, verify=True)
    if len(manifest["images"]) != args.expected_count:
        raise ValueError(f"Expected {args.expected_count} exam images, got {len(manifest['images'])}")
    selection = read_json(args.selection)
    config = selection.get("qwen_inference")
    if config is None:
        raise ValueError("The winner is an external detector. Participant #4 must run that frozen configuration on exam images; import and export its predictions with the same exam manifest.")
    revision = selection["runtime"].get("model_commit")
    if not revision:
        candidate = config["revision"]
        if len(candidate) == 40 and all(c in "0123456789abcdef" for c in candidate.lower()):
            revision = candidate
        else:
            raise ValueError("No exact weight revision was recorded. Freeze a commit SHA before exam inference.")
    parsed = build_parser().parse_args(["infer", "--manifest", str(args.manifest), "--run", str(Path(args.run) / "inference")])
    for key in ("model", "family", "device", "dtype", "attention", "prompt_name", "min_pixels", "max_pixels",
                "max_new_tokens", "nms_iou", "seed", "warmup"):
        setattr(parsed, "prompt" if key == "prompt_name" else key, config[key])
    parsed.revision, parsed.resume = revision, True
    # Device and precision are frozen with the chosen experiment configuration.
    run_inference(parsed)
    source = Path(parsed.run)
    for index, step in enumerate(selection["postprocess_steps"], 1):
        destination = Path(args.run) / f"postprocess_{index}"
        postprocess(argparse.Namespace(manifest=args.manifest, source=str(source), run=str(destination), **step))
        source = destination
    return export_submission(argparse.Namespace(manifest=args.manifest, predictions=str(source / "predictions.jsonl"),
                                                 out=args.out, expected_count=args.expected_count))


def build_parser():
    parser = argparse.ArgumentParser(description="Qwen3-VL-2B: adult butterflies + moths; project-compatible metrics and JSONL")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("doctor", help="Inspect Python, packages and MPS without downloading weights")
    p.set_defaults(handler=lambda _: doctor())
    p = commands.add_parser("prepare", help="Create immutable photograph manifest and photo_id mapping")
    p.add_argument("--images", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--metadata", help="CSV: file_name,photo_id,group (group optional)")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(handler=prepare_command)
    p = commands.add_parser("infer", help="Run Qwen sequentially, journal results, resume failed/unprocessed images")
    inference_options(p)
    p.set_defaults(handler=run_inference)
    p = commands.add_parser("import", help="Import participant #4's outputs, with optional real confidence and timings")
    p.add_argument("--manifest", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--format", choices=["assignment", "internal"], default="assignment")
    p.add_argument("--role", choices=["grounding_dino", "owlv2", "other"], required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--metadata", help="JSON with revision, prompt, preprocessing, postprocessing, runtime")
    p.set_defaults(handler=import_predictions)
    p = commands.add_parser("postprocess", help="Offline single-factor NMS or confidence-threshold experiment")
    p.add_argument("--manifest", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--score-threshold", type=float, default=0.)
    p.add_argument("--nms-iou", type=float, default=1.0)
    p.set_defaults(handler=postprocess)
    p = commands.add_parser("compare", help="Evaluate ALL photos, report groups, select by F1@0.5 when all 3 models are present")
    p.add_argument("--manifest", required=True)
    p.add_argument("--gold", required=True, help="Reviewed assignment JSONL or single-class COCO JSON")
    p.add_argument("--run", action="append", required=True, help="NAME=DIRECTORY; repeat for each model/configuration")
    p.add_argument("--out", required=True)
    p.add_argument("--partial", action="store_true", help="Allow a preliminary Qwen-only report, without final selection")
    p.set_defaults(handler=compare)
    p = commands.add_parser("export", help="Validate full coverage and create the exact Contest JSONL format")
    p.add_argument("--manifest", required=True)
    p.add_argument("--predictions", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--expected-count", type=int, default=400)
    p.set_defaults(handler=export_submission)
    p = commands.add_parser("visualize", help="Create an image gallery; optionally show largest model errors first")
    p.add_argument("--manifest", required=True)
    p.add_argument("--predictions", required=True)
    p.add_argument("--gold")
    p.add_argument("--out", required=True)
    p.add_argument("--limit", type=int, default=24)
    p.set_defaults(handler=visualize)
    p = commands.add_parser("exam", help="Run the selected frozen Qwen configuration on the separate exam dataset")
    p.add_argument("--selection", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--expected-count", type=int, default=400)
    p.set_defaults(handler=exam)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = args.handler(args)
    except (ValueError, KeyError, OSError, ImportError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return_code = 2
    except KeyboardInterrupt:
        print("Interrupted. Completed images are journaled; rerun infer with --resume.", file=sys.stderr)
        return_code = 130
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return_code = 0
    if return_code:
        raise SystemExit(return_code)
