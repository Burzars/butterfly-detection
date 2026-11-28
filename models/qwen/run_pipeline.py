#!/usr/bin/env python3
"""Drop photographs into data/images; run this file from any working directory."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from butterfly_pipeline.cli import main
from butterfly_pipeline.data import file_sha, load_manifest, manifest_hash, read_json, write_json
from butterfly_pipeline.handoff import audit_handoff, write_group_metadata

ROOT = Path(__file__).resolve().parent


def pipeline_paths(images, metadata, gold):
    canonical = ROOT.parent / 'dataset_handoff_400/final_dataset_400'
    team = canonical.is_dir()
    def resolve(value, default):
        # Explicit relative arguments refer to the caller's directory.
        return Path(value).resolve() if value else default.resolve()
    return (resolve(images, canonical if team else ROOT/'data/images'),
            resolve(metadata, ROOT/'data/metadata.csv'),
            resolve(gold, ROOT.parent/'golden.jsonl' if team else ROOT/'data/annotations/golden.jsonl'))


def run(argv):
    print("\n$ butterfly " + " ".join(map(str, argv)), flush=True)
    main(list(map(str, argv)))


def pipeline():
    parser = argparse.ArgumentParser(description="One-command Qwen part; annotation/comparison stages activate when files arrive")
    parser.add_argument("--images")
    parser.add_argument("--metadata")
    parser.add_argument("--gold")
    parser.add_argument("--revision", default="main")
    parser.add_argument("--auto-pilot", action="store_true", help="Validate first 3 images, then continue all photographs")
    parser.add_argument("--device", default="mps", choices=["mps", "cpu", "cuda", "auto"])
    parser.add_argument("--pilot", type=int, help="Process only the first N photos; later rerun without --pilot")
    args = parser.parse_args()
    args.images, args.metadata, args.gold = pipeline_paths(args.images, args.metadata, args.gold)
    os.chdir(ROOT)
    sources = ROOT.parent/'dataset_handoff_400/sources_and_labels.jsonl'
    team = args.images == (sources.parent/'final_dataset_400').resolve()
    gold_sha = file_sha(args.gold) if args.gold.exists() else None
    if team:
        audit_handoff(args.gold, sources, args.images, 'outputs/handoff_audit.json')
        if not args.metadata.exists():
            write_group_metadata(sources, args.metadata)
    manifest = Path("data/manifest.json")
    if not manifest.exists():
        command = ["prepare", "--images", args.images, "--out", manifest]
        if Path(args.metadata).exists():
            command += ["--metadata", args.metadata]
        run(command)
    data, root = load_manifest(manifest, verify=True)
    if root != Path(args.images).resolve():
        raise ValueError("Existing manifest points to another image directory. Use a separate workspace for exam images.")
    # Hypothesis is written BEFORE inference/annotation/evaluation and kept on reruns.
    plan = Path("outputs/experiment_plan.json")
    if not plan.exists():
        write_json(plan, {"factor": "duplicate-box removal only", "baseline": "NMS disabled (IoU=1.0)",
                          "variant": "NMS IoU=0.95; scores, prompt, images, model weights unchanged",
                          "hypothesis": "Near-duplicate boxes may cause FP; NMS may increase precision and F1@0.5, but can remove strongly overlapping real individuals and hurt recall.",
                          "metric": "object micro F1@IoU0.5; also P, R, F1@0.75 and FP on negative images",
                          "manifest_hash": manifest_hash(data)})
    elif read_json(plan)["manifest_hash"] != manifest_hash(data):
        raise ValueError("Experiment plan belongs to another dataset")
    command = ["infer", "--manifest", manifest, "--run", "outputs/qwen_raw", "--device", args.device,
               "--revision", args.revision, "--resume"]
    if args.auto_pilot and not Path('outputs/pilot_validation.json').exists():
        run(command + ['--limit', '3'])
        from butterfly_pipeline.data import read_jsonl, validate_predictions
        rows = read_jsonl('outputs/qwen_raw/predictions.jsonl')
        validate_predictions('outputs/qwen_raw/predictions.jsonl', data, selected=data['images'][:3])
        write_json('outputs/pilot_validation.json', {'photos':len(rows), 'technical_success':True,
                   'coordinate_check':'Qwen3 per-axis /1000; original EXIF-oriented dimensions; tested on rectangular images',
                   'rows':[{'photo_id':r['photo_id'],'raw':r['raw_response'],'elapsed_s':r['elapsed_s'],
                            'width':r['width'],'height':r['height'],'detections':r['detections'],
                            'memory':r.get('mps_memory_after_generation')} for r in rows[:3]]})
    if args.pilot:
        command += ["--limit", args.pilot]
    run(command)
    if args.pilot:
        print("Pilot finished. Inspect outputs/qwen_raw/records.jsonl. Rerun without --pilot for the complete dataset.")
        return
    run(["postprocess", "--manifest", manifest, "--source", "outputs/qwen_raw", "--run", "outputs/qwen_nms095", "--nms-iou", "0.95"])
    gold = Path(args.gold)
    run(["visualize", "--manifest", manifest, "--predictions", "outputs/qwen_nms095/predictions.jsonl",
         "--out", "outputs/gallery", *(["--gold", gold] if gold.exists() else [])])
    if not gold.exists():
        print("Qwen and the NMS experiment are ready. Add the reviewed golden.jsonl and rerun to compute metrics.")
        return
    comparison = ["compare", "--manifest", manifest, "--gold", gold,
                  "--run", "qwen_raw=outputs/qwen_raw", "--run", "qwen_nms095=outputs/qwen_nms095", "--out", "outputs/comparison"]
    qwen_names = ['qwen_raw','qwen_nms095']
    prompt_run = Path('outputs/qwen_explicit_negatives')
    if (prompt_run/'config.json').exists():
        if not (prompt_run/'summary.json').exists() or not read_json(prompt_run/'summary.json').get('complete'):
            raise ValueError('Prompt experiment is incomplete; finish bash run_qwen_prompt_experiment.sh before final comparison')
        comparison += ['--run',f'qwen_explicit_negatives={prompt_run}']
        qwen_names.append('qwen_explicit_negatives')
    available = 0
    for role, model in (("grounding_dino", "IDEA-Research/grounding-dino-tiny"), ("owlv2", "google/owlv2-base-patch16-ensemble")):
        source = Path(f"data/external/{role}.jsonl")
        directory = Path(f"outputs/{role}")
        if source.exists():
            if not (directory / "config.json").exists():
                command = ["import", "--manifest", manifest, "--input", source, "--run", directory, "--role", role, "--model", model]
                metadata = source.with_suffix(".metadata.json")
                if metadata.exists():
                    command += ["--metadata", metadata]
                run(command)
            elif read_json(directory / "config.json")["source_sha256"] != file_sha(source):
                raise ValueError(f"{source} changed. Import it into a NEW run and compare explicitly; existing evidence is preserved.")
            comparison += ["--run", f"{role}={directory}"]
            available += 1
    if available < 2:
        comparison += ["--partial"]
    run(comparison)
    evaluator = next((p for p in (ROOT.parent/'eval/evaluate.py', ROOT/'eval/evaluate.py', sources.parent/'eval/evaluate.py') if p.is_file()), None)
    write_json('outputs/comparison/team_artifacts.json', {
        'main_evaluator':str(evaluator) if evaluator else None,
        'missing_detector_results':[role for role in ('grounding_dino','owlv2') if not Path(f'data/external/{role}.jsonl').exists()],
        'metric_implementation':'butterfly_pipeline.geometry.match: maximum-cardinality augmenting paths',
        'qwen_confidence_sweep':'not meaningful: constant score=1.0',
        'gold_sha256_after':file_sha(gold), 'gold_unchanged':file_sha(gold)==gold_sha})
    if evaluator:
        import subprocess, sys
        for name in qwen_names:
            result = subprocess.run([sys.executable,str(evaluator),str(gold.resolve()),
                                     str(Path(f'outputs/{name}/predictions_public.jsonl').resolve())],
                                    capture_output=True,text=True)
            Path(f'outputs/comparison/{name}_team_evaluator.txt').write_text(result.stdout+result.stderr)
            result.check_returncode()
    if gold_sha and file_sha(gold) != gold_sha:
        raise ValueError('Authoritative golden changed during the run')


if __name__ == "__main__":
    try:
        pipeline()
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}") from None
