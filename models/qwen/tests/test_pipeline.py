import argparse
import itertools
import json
import random
from pathlib import Path

import pytest
from PIL import Image

from butterfly_pipeline.cli import build_parser, main
from butterfly_pipeline.data import (load_manifest, manifest_hash, prepare, read_json,
                                     read_jsonl, validate_predictions, write_json, write_jsonl)
from butterfly_pipeline.evaluation import compare, metrics, postprocess, qwen_spec
from butterfly_pipeline.formats import (assignment_rows, export_submission, from_normalized,
                                      import_predictions, load_truth, to_normalized)
from butterfly_pipeline.geometry import iou, match, nms, parse_qwen, prf
from butterfly_pipeline.qwen import DEFAULT_MODEL, TIMING_SCOPE, build_prompt, run_inference
from butterfly_pipeline.visualize import visualize


def detection(box, score=1.):
    return {"bbox": box, "category_id": 1, "score": score}


@pytest.fixture
def dataset(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    for photo_id, color in ((101, "red"), (102, "blue"), (103, "green")):
        Image.new("RGB", (200, 100), color).save(images / f"{photo_id}.png")
    metadata = tmp_path / "metadata.csv"
    metadata.write_text("file_name,photo_id,group\n101.png,101,positive\n102.png,102,negative\n103.png,103,positive\n")
    manifest_path = tmp_path / "manifest.json"
    manifest = prepare(images, manifest_path, metadata=metadata)
    gold = tmp_path / "golden.jsonl"
    write_jsonl(gold, [
        {"photo_id": 101, "boxes": [{"left": .1, "top": .1, "width": .5, "height": .7}], "error": None},
        {"photo_id": 102, "boxes": [], "error": None},
        {"photo_id": 103, "boxes": [{"left": 0., "top": 0., "width": .5, "height": .5}], "error": None},
    ])
    return manifest_path, manifest, gold


def make_run(tmp_path, manifest, name, role, detections):
    run = tmp_path / name
    rows = [{**image, "detections": boxes, "status": "ok", "elapsed_s": .1, "model_s": .05}
            for image, boxes in zip(manifest["images"], detections, strict=True)]
    config = {"schema_version": 1, "backend": "qwen" if role == "qwen" else "external",
              "model_role": role, "model": DEFAULT_MODEL if role == "qwen" else role,
              "manifest_hash": manifest_hash(manifest)}
    write_json(run / "config.json", config)
    write_json(run / "runtime.json", {"device": "cpu", "platform": "test", "timing_scope": TIMING_SCOPE, "model_commit": "a"*40})
    write_jsonl(run / "predictions.jsonl", rows)
    return run


def test_maximum_cardinality_reassigns_earlier_pair():
    truth = [[0, 0, 10, 10], [4, 0, 14, 10]]
    predictions = [detection([1, 0, 11, 10], .9), detection([0, 0, 7, 10], .8)]
    result = match(predictions, truth)
    assert result["tp"] == 2  # Greedy by confidence/highest IoU would give only 1.
    assert result["fp"] == result["fn"] == 0


def test_matching_against_exhaustive_oracle():
    rng = random.Random(8)
    for _ in range(80):
        truth = [[x, 0, x+10, 10] for x in [rng.randrange(12) for _ in range(4)]]
        pred = [[x, 0, x+10, 10] for x in [rng.randrange(12) for _ in range(4)]]
        best = 0
        for choices in itertools.product(range(-1, len(truth)), repeat=len(pred)):
            assigned = [j for j in choices if j >= 0]
            if len(set(assigned)) != len(assigned):
                continue
            if all(j == -1 or iou(pred[i], truth[j]) >= .5 for i, j in enumerate(choices)):
                best = max(best, len(assigned))
        assert match([detection(b) for b in pred], truth)["tp"] == best


def test_iou_continuous_and_thresholds():
    assert iou([0, 0, 1, 1], [1, 0, 2, 1]) == 0
    boxes = [detection([0, 0, 6, 10])]
    assert match(boxes, [[0, 0, 10, 10]], iou_threshold=.5)["tp"] == 1
    assert match(boxes, [[0, 0, 10, 10]], iou_threshold=.75)["tp"] == 0
    assert prf(0, 0, 0) == {"precision": 0., "recall": 0., "f1": 0.}


def test_duplicates_and_empty_images():
    result = match([detection([0, 0, 10, 10])]*2, [[0, 0, 10, 10]])
    assert (result["tp"], result["fp"], result["fn"]) == (1, 1, 0)
    assert match([detection([0, 0, 10, 10])], [])["fp"] == 1
    assert match([], [[0, 0, 10, 10]])["fn"] == 1


def test_qwen3_non_square_coordinates_and_nms():
    text = '[{"bbox_2d":[100,200,600,800],"label":"butterfly"}]'
    rows, _ = parse_qwen(text, width=2000, height=1000, model_width=640, model_height=320, family="qwen3")
    assert rows[0]["bbox"] == [200., 200., 1200., 800.]
    assert rows[0]["score"] == 1.
    assert len(nms(rows*2, 1.0)) == 2
    assert len(nms(rows*2, .95)) == 1


def test_qwen25_coordinate_adapter():
    rows, _ = parse_qwen('[{"bbox_2d":[64,32,320,160]}]', width=2000, height=1000,
                         model_width=640, model_height=320, family="qwen2.5")
    assert rows[0]["bbox"] == [200., 100., 1000., 500.]


@pytest.mark.parametrize("text", ['[{"bbox_2d":[1,2,3,4]}', 'explanation []',
                                '[{"bbox_2d":[4,2,1,9]}]', '[{"bbox_2d":[0,0,5000,5000]}]',
                                '[{"bbox_2d":[0,0,10,10],"label":"flower"}]'])
def test_malformed_output_is_not_an_empty_detection(text):
    with pytest.raises((ValueError, json.JSONDecodeError)):
        parse_qwen(text, width=100, height=100, model_width=100, model_height=100, family="qwen3")


def test_code_fence_empty_and_clipping():
    assert parse_qwen('```json\n[]\n```', width=200, height=100, model_width=32, model_height=32, family="qwen3")[0] == []
    rows, info = parse_qwen('[{"bbox_2d":[-1,0,1000,1000]}]', width=200, height=100,
                            model_width=32, model_height=32, family="qwen3")
    assert rows[0]["bbox"] == [0., 0., 200., 100.]
    assert info["clipped_boxes"] == 1


def test_manifest_metadata_and_immutability(dataset):
    path, manifest, _ = dataset
    assert [r["photo_id"] for r in manifest["images"]] == [101, 102, 103]
    assert manifest["images"][1]["group"] == "negative"
    _, root = load_manifest(path, verify=True)
    with pytest.raises(ValueError, match="exists"):
        prepare(root, path)
    Image.new("RGB", (200, 100), "yellow").save(root / "101.png")
    with pytest.raises(ValueError, match="changed"):
        load_manifest(path, verify=True)


def test_non_numeric_filename_requires_explicit_identity(tmp_path):
    Image.new("RGB", (10, 20)).save(tmp_path / "flower.png")
    with pytest.raises(ValueError, match="photo_id"):
        prepare(tmp_path, tmp_path / "manifest.json")


def test_exif_frame(tmp_path):
    image = Image.new("RGB", (80, 40))
    exif = image.getexif()
    exif[274] = 6
    image.save(tmp_path / "55.jpg", exif=exif)
    value = prepare(tmp_path, tmp_path / "manifest.json")
    assert (value["images"][0]["width"], value["images"][0]["height"]) == (40, 80)


def test_normalized_roundtrip_and_validation():
    image = {"width": 2000, "height": 1000}
    box = [200., 200., 1200., 800.]
    assert from_normalized(to_normalized(box, image), image) == box
    with pytest.raises(ValueError):
        from_normalized({"left": .8, "top": 0, "width": .5, "height": 1}, image)
    with pytest.raises(ValueError):
        from_normalized({"left": 0, "top": 0, "width": float("nan"), "height": 1}, image)


def test_golden_completeness_errors_and_duplicates(dataset, tmp_path):
    _, manifest, gold = dataset
    original = read_jsonl(gold)
    assert len(load_truth(gold, manifest)) == 3
    for rows in (original[:-1], original + [original[0]],
                 [{**original[0], "error": "load failed"}, *original[1:]]):
        path = tmp_path / "bad.jsonl"
        write_jsonl(path, rows)
        with pytest.raises(ValueError):
            load_truth(path, manifest)


def test_full_dataset_metrics_and_negative_fp(dataset, tmp_path):
    _, manifest, gold = dataset
    run = make_run(tmp_path, manifest, "qwen", "qwen", [
        [detection([20,10,120,80])]*2, [detection([1,1,2,2])], []])
    records = validate_predictions(run / "predictions.jsonl", manifest)
    result, cases = metrics(records, load_truth(gold, manifest), manifest["images"])
    assert (result["tp"], result["fp"], result["fn"]) == (1, 2, 1)
    assert result["f1"] == pytest.approx(2/5)
    assert result["negative_images"] == result["negative_fp_images"] == result["negative_fp_boxes"] == 1
    assert result["negative_image_fp_rate"] == 1.
    assert len(cases) == 3


def test_postprocessing_comparison_selection_and_export(dataset, tmp_path):
    path, manifest, gold = dataset
    qwen = make_run(tmp_path, manifest, "qwen", "qwen", [[detection([20,10,120,80])]*2, [], [detection([0,0,100,50])]])
    variant = tmp_path / "qwen_nms"
    postprocess(argparse.Namespace(manifest=path, source=qwen, run=variant, nms_iou=.95, score_threshold=0.))
    dino = make_run(tmp_path, manifest, "dino", "grounding_dino", [[], [], []])
    owl = make_run(tmp_path, manifest, "owl", "owlv2", [[], [], []])
    out = tmp_path / "report"
    compare(argparse.Namespace(manifest=path, gold=gold, run=[f"qwen={qwen}", f"qwen_nms={variant}", f"dino={dino}", f"owl={owl}"], out=out, partial=False))
    selected = read_json(out / "best_config.json")
    assert selected["configuration"] == "qwen_nms"
    assert selected["f1_50"] == 1.
    assert selected["postprocess_steps"] == [{"score_threshold": 0., "nms_iou": .95}]
    summary = read_json(out / "qwen_nms_metrics.json")
    assert summary["groups"]["negative"]["negative_fp_boxes"] == 0
    assert summary["all"]["images"] == 3
    submission = tmp_path / "submission.jsonl"
    export_submission(argparse.Namespace(manifest=path, predictions=variant / "predictions.jsonl", out=submission, expected_count=3))
    rows = read_jsonl(submission)
    assert [r["photo_id"] for r in rows] == [101, 102, 103]
    assert all(set(r) == {"photo_id", "boxes", "error"} and r["error"] is None for r in rows)
    assert rows[1]["boxes"] == []
    assert rows[0]["boxes"][0] == {"left": .1, "top": .1, "width": .5, "height": .7}
    gallery = tmp_path / "gallery"
    visualize(argparse.Namespace(manifest=path, predictions=variant / "predictions.jsonl", gold=gold, out=gallery, limit=3))
    assert (gallery / "index.html").exists()
    assert len(list(gallery.glob("*.jpg"))) == 3


def test_partial_comparison_cannot_pick_winner(dataset, tmp_path):
    path, manifest, gold = dataset
    qwen = make_run(tmp_path, manifest, "qwen", "qwen", [[], [], []])
    args = argparse.Namespace(manifest=path, gold=gold, run=[f"qwen={qwen}"], out=tmp_path / "report", partial=True)
    compare(args)
    assert not (args.out / "best_config.json").exists()
    args.partial = False
    with pytest.raises(ValueError, match="all three"):
        compare(args)


def test_failed_and_missing_predictions_are_not_skipped(dataset, tmp_path):
    _, manifest, _ = dataset
    run = make_run(tmp_path, manifest, "qwen", "qwen", [[], [], []])
    original = read_jsonl(run / "predictions.jsonl")
    for rows in (original[:-1], [{**original[0], "status": "error", "error": "bad JSON"}, *original[1:]]):
        write_jsonl(run / "predictions.jsonl", rows)
        with pytest.raises(ValueError):
            validate_predictions(run / "predictions.jsonl", manifest)


def test_submission_requires_exam_count(dataset, tmp_path):
    path, manifest, _ = dataset
    run = make_run(tmp_path, manifest, "qwen", "qwen", [[], [], []])
    with pytest.raises(ValueError, match="Expected 400"):
        export_submission(argparse.Namespace(manifest=path, predictions=run / "predictions.jsonl", out=tmp_path / "out.jsonl", expected_count=400))


class FakeBackend:
    calls = 0
    fail = False

    def __init__(self, config):
        self.load_s = .01
        self.runtime = {"device": "cpu", "platform": "test", "model_commit": "a"*40, "timing_scope": TIMING_SCOPE}

    def sync(self):
        pass

    def generate(self, image, prompt):
        FakeBackend.calls += 1
        return {"raw_response": "broken" if FakeBackend.fail else "[]", "model_width": 192,
                "model_height": 96, "generated_tokens": 2, "truncated": False, "model_s": 0.}


def inference_args(path, run, *extra):
    return build_parser().parse_args(["infer", "--manifest", str(path), "--run", str(run),
                                     "--device", "cpu", "--warmup", "0", "--resume", *extra])


def test_inference_pilot_resume_and_settings_guard(dataset, tmp_path):
    path, manifest, _ = dataset
    run = tmp_path / "inference"
    FakeBackend.calls, FakeBackend.fail = 0, False
    run_inference(inference_args(path, run, "--limit", "1"), backend_factory=FakeBackend)
    assert FakeBackend.calls == 1
    assert read_json(run / "summary.json")["complete"] is False
    run_inference(inference_args(path, run), backend_factory=FakeBackend)
    assert FakeBackend.calls == 3
    assert len(validate_predictions(run / "predictions.jsonl", manifest)) == 3
    run_inference(inference_args(path, run), backend_factory=FakeBackend)
    assert FakeBackend.calls == 3
    with pytest.raises(ValueError, match="changed"):
        run_inference(inference_args(path, run, "--prompt", "short"), backend_factory=FakeBackend)


def test_inference_failure_journal_then_retry(dataset, tmp_path):
    path, _, _ = dataset
    run = tmp_path / "inference"
    FakeBackend.calls, FakeBackend.fail = 0, True
    with pytest.raises(ValueError, match="3 failed"):
        run_inference(inference_args(path, run), backend_factory=FakeBackend)
    assert all(r["status"] == "error" and r["raw_response"] == "broken" for r in read_jsonl(run / "records.jsonl"))
    FakeBackend.fail = False
    run_inference(inference_args(path, run), backend_factory=FakeBackend)
    assert len(read_jsonl(run / "records.jsonl")) == 6
    assert read_json(run / "summary.json")["complete"] is True


def test_interrupted_journal_tail_recovery(tmp_path):
    path = tmp_path / "journal.jsonl"
    path.write_text('{"x":1}\n{"broken":')
    assert read_jsonl(path, journal=True) == [{"x": 1}]
    assert path.read_text() == '{"x":1}\n'


def test_import_real_scores_and_timing(dataset, tmp_path):
    path, manifest, gold = dataset
    records = read_jsonl(gold)
    records[0]["boxes"][0]["score"] = .72
    for row in records:
        row["elapsed_s"] = .4
    input_path = tmp_path / "detector.jsonl"
    write_jsonl(input_path, records)
    run = tmp_path / "imported"
    import_predictions(argparse.Namespace(manifest=path, input=input_path, run=run, format="assignment",
                                         role="grounding_dino", model="IDEA-Research/grounding-dino-tiny", metadata=None))
    result = validate_predictions(run / "predictions.jsonl", manifest)
    assert result["101.png"]["detections"][0]["score"] == .72
    assert result["101.png"]["elapsed_s"] == .4


def test_cli_defaults_match_assignment():
    args = inference_args("manifest.json", "out")
    assert args.model == "Qwen/Qwen3-VL-2B-Instruct"
    assert args.nms_iou == 1.
    assert "antennae and legs" in build_prompt("detailed", "qwen3")
    assert "0-1000" in build_prompt("detailed", "qwen3")


def test_exactly_400_exam_rows(tmp_path):
    manifest = {"schema_version": 1, "root": "images", "images": [
        {"image_id": i+1, "photo_id": 10000+i, "file_name": f"{10000+i}.jpg",
         "width": 200, "height": 100, "sha256": "fixture"} for i in range(400)]}
    path = tmp_path / "manifest.json"
    write_json(path, manifest)
    prediction_path = tmp_path / "predictions.jsonl"
    write_jsonl(prediction_path, [{**r, "status": "ok", "detections": []} for r in manifest["images"]])
    out = tmp_path / "submission.jsonl"
    export_submission(argparse.Namespace(manifest=path, predictions=prediction_path, out=out, expected_count=400))
    rows = read_jsonl(out)
    assert len(rows) == len({r["photo_id"] for r in rows}) == 400
    assert out.stat().st_size < 5*1024*1024
    assert all(row["error"] is None and isinstance(row["boxes"], list) for row in rows)


def test_exam_replays_frozen_revision_and_postprocessing(dataset, tmp_path, monkeypatch):
    import butterfly_pipeline.cli as cli
    path, _, _ = dataset
    base = tmp_path / "base"
    FakeBackend.fail = False
    run_inference(inference_args(path, base), backend_factory=FakeBackend)
    original = read_json(base / "config.json")
    selection = tmp_path / "best.json"
    write_json(selection, {"qwen_inference": original, "runtime": read_json(base / "runtime.json"),
                           "postprocess_steps": [{"score_threshold": 0., "nms_iou": .95}]})
    monkeypatch.setattr(cli, "run_inference", lambda args: run_inference(args, backend_factory=FakeBackend))
    destination = tmp_path / "exam"
    cli.exam(argparse.Namespace(manifest=path, selection=selection, run=destination,
                                out=tmp_path / "submission.jsonl", expected_count=3))
    frozen = read_json(destination / "inference/config.json")
    assert frozen["revision"] == "a"*40
    for key in ("model", "prompt", "device", "dtype", "max_pixels", "max_new_tokens", "nms_iou"):
        assert frozen[key] == original[key]
    assert read_json(destination / "postprocess_1/config.json")["nms_iou"] == .95


def test_one_command_orchestration_with_mock_model(dataset, tmp_path, monkeypatch):
    import shutil
    import sys
    import run_pipeline
    path, _, gold = dataset
    data = tmp_path / "data"
    data.mkdir()
    shutil.copytree(tmp_path / "images", data / "images")
    (data / "annotations").mkdir()
    shutil.copy2(gold, data / "annotations/golden.jsonl")
    (data / "external").mkdir()
    for role in ("grounding_dino", "owlv2"):
        shutil.copy2(gold, data / f"external/{role}.jsonl")
    monkeypatch.setattr(run_pipeline, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", "--device", "cpu", "--auto-pilot"])
    FakeBackend.calls, FakeBackend.fail = 0, False
    def execute(argv):
        args = build_parser().parse_args(list(map(str, argv)))
        if args.command == "infer":
            assert (tmp_path / "outputs/experiment_plan.json").exists()
            run_inference(args, backend_factory=FakeBackend)
        else:
            args.handler(args)
    monkeypatch.setattr(run_pipeline, "run", execute)
    # Undo chdir via the fixture so later tests keep their original workspace.
    monkeypatch.chdir(tmp_path)
    run_pipeline.pipeline()
    first_calls = FakeBackend.calls
    run_pipeline.pipeline()
    assert FakeBackend.calls == first_calls
    assert (tmp_path / "outputs/comparison/best_config.json").exists()
    experiments = read_json(tmp_path / "outputs/comparison/experiments.json")
    assert experiments[0]["single_factor"] is True
    assert read_json(tmp_path / "outputs/comparison/leaderboard.json")["complete_three_models"] is True


def test_coco_ground_truth_adapter(dataset, tmp_path):
    _, manifest, gold = dataset
    coco = {"images": [{"id": r["photo_id"], "file_name": r["file_name"], "width": r["width"], "height": r["height"]}
                       for r in manifest["images"]], "categories": [{"id": 7, "name": "adult Lepidoptera"}],
            "annotations": [{"id": 1, "image_id": 101, "category_id": 7, "bbox": [20,10,100,70]},
                            {"id": 2, "image_id": 103, "category_id": 7, "bbox": [0,0,100,50]}]}
    path = tmp_path / "gold.json"
    write_json(path, coco)
    assert load_truth(path, manifest) == load_truth(gold, manifest)


def test_external_errors_are_preserved(dataset, tmp_path):
    _, manifest, gold = dataset
    rows = read_jsonl(gold)
    rows[1]["error"] = "image loading failed"
    path = tmp_path / "errors.jsonl"
    write_jsonl(path, rows)
    imported = assignment_rows(path, manifest, allow_errors=True)
    assert imported[1]["status"] == "error"
    assert imported[1]["error"] == "image loading failed"


def test_public_time_and_null_error_contract(dataset, tmp_path):
    _, manifest, gold = dataset
    rows = read_jsonl(gold)
    for row in rows:
        row['time_sec'] = .42
    rows[1].update(boxes=None, error='decoder failed')
    path = tmp_path / 'public.jsonl'
    write_jsonl(path, rows)
    imported = assignment_rows(path, manifest, allow_errors=True)
    assert imported[0]['elapsed_s'] == .42
    assert imported[1]['status'] == 'error'
    assert imported[1]['detections'] == []
    with pytest.raises(ValueError):
        assignment_rows(path, manifest)
    rows[1]['error'] = None
    write_jsonl(path, rows)
    with pytest.raises(ValueError):
        assignment_rows(path, manifest, allow_errors=True)


def test_conflicting_time_aliases_rejected(dataset, tmp_path):
    _, manifest, gold = dataset
    rows = read_jsonl(gold)
    rows[0].update(time_sec=.42, elapsed_s=.8)
    path = tmp_path / 'conflict.jsonl'
    write_jsonl(path, rows)
    with pytest.raises(ValueError, match='time'):
        assignment_rows(path, manifest, allow_errors=True)


def test_public_snapshot_survives_interruption(dataset, tmp_path):
    path, _, _ = dataset
    run = tmp_path / 'interrupted'
    class Interrupted(FakeBackend):
        count = 0
        def generate(self, image, prompt):
            self.count += 1
            if self.count == 2:
                raise KeyboardInterrupt
            return super().generate(image, prompt)
    FakeBackend.fail = False
    with pytest.raises(KeyboardInterrupt):
        run_inference(inference_args(path, run), backend_factory=Interrupted)
    internal = read_jsonl(run / 'predictions.jsonl')
    public = read_jsonl(run / 'predictions_public.jsonl')
    assert len(internal) == len(public) == 1
    assert public[0] == {'photo_id':101, 'boxes':[], 'error':None, 'time_sec':internal[0]['elapsed_s']}


def test_public_error_and_real_scores(dataset, tmp_path):
    from butterfly_pipeline.formats import public_rows
    _, manifest, _ = dataset
    rows = [{**image, 'status':'ok', 'detections':[detection([20,10,120,80], .72)], 'elapsed_s':.42}
            for image in manifest['images']]
    rows[1].update(status='error', error='invalid JSON', detections=[])
    result = public_rows(rows)
    assert result[0]['boxes'][0]['score'] == .72
    assert result[1] == {'photo_id':102,'boxes':None,'error':'invalid JSON','time_sec':.42}


def test_handoff_audit_preserves_gold_and_detects_bad_photo(dataset, tmp_path):
    from butterfly_pipeline.handoff import audit_handoff
    from butterfly_pipeline.data import file_sha
    path, manifest, gold = dataset
    sources = tmp_path / 'sources.jsonl'
    write_jsonl(sources, [{'photo_id':r['photo_id'], 'file':'images/'+r['file_name'],
                          'sha256':r['sha256'], 'source_group':r['group'],
                          'original_dimensions':{'width':r['width'],'height':r['height']}}
                         for r in manifest['images']])
    expected = file_sha(gold)
    audit = audit_handoff(gold, sources, tmp_path / 'images', tmp_path / 'audit.json',
                         expected_sha=expected, expected_count=3, expected_boxes=2, expected_empty=1)
    assert audit['valid'] and file_sha(gold) == expected
    (tmp_path / 'images/102.png').write_bytes(b'broken')
    with pytest.raises(ValueError, match='audit'):
        audit_handoff(gold, sources, tmp_path / 'images', tmp_path / 'bad_audit.json',
                      expected_sha=expected, expected_count=3, expected_boxes=2, expected_empty=1)
    report = read_json(tmp_path / 'bad_audit.json')
    assert any(r['photo_id']==102 for r in report['issues'])
    assert file_sha(gold) == expected


def test_pipeline_uses_sibling_handoff_from_any_cwd(tmp_path, monkeypatch):
    import sys
    import run_pipeline
    project = tmp_path / 'butterfly-qwen'
    project.mkdir()
    canonical = tmp_path / 'dataset_handoff_400/final_dataset_400'
    canonical.mkdir(parents=True)
    gold = tmp_path / 'golden.jsonl'
    gold.write_text('authoritative')
    monkeypatch.setattr(run_pipeline, 'ROOT', project)
    args = run_pipeline.pipeline_paths(None, None, None)
    assert args == (canonical, project/'data/metadata.csv', gold)


def test_complete_journal_tail_without_newline_can_append(tmp_path):
    path = tmp_path/'records.jsonl'
    path.write_bytes(b'{"photo_id":1}')
    assert read_jsonl(path,journal=True) == [{'photo_id':1}]
    with path.open('a') as stream:
        stream.write('{"photo_id":2}\n')
    assert read_jsonl(path,journal=True) == [{'photo_id':1},{'photo_id':2}]


def test_journal_recovers_partial_utf8_and_preserves_tail(tmp_path):
    path = tmp_path/'records.jsonl'
    path.write_bytes(b'{"photo_id":1}\n{"error":"\xd0')
    assert read_jsonl(path,journal=True) == [{'photo_id':1}]
    assert list(tmp_path.glob('records.jsonl.interrupted-tail-*'))
    assert path.read_bytes() == b'{"photo_id":1}\n'


@pytest.mark.parametrize('missing', ['predictions.jsonl','predictions_public.jsonl','summary.json'])
def test_postprocess_recovers_missing_artifact(dataset,tmp_path,missing):
    path,manifest,_ = dataset
    source = make_run(tmp_path,manifest,'source','qwen',[[detection([1,2,3,4])]*2,[],[]])
    args = argparse.Namespace(manifest=path,source=source,run=tmp_path/'nms',nms_iou=.95,score_threshold=0.)
    postprocess(args)
    (args.run/missing).unlink()
    postprocess(args)
    assert len(read_jsonl(args.run/'predictions_public.jsonl')) == 3
    assert read_json(args.run/'summary.json')['complete']
    assert len(read_jsonl(args.run/'predictions.jsonl')[0]['detections']) == 1


def test_pilot_ignores_existing_errors_outside_active_subset(dataset,tmp_path):
    path,_,_ = dataset
    run = tmp_path/'run'
    FakeBackend.fail = False
    run_inference(inference_args(path,run),backend_factory=FakeBackend)
    rows = read_jsonl(run/'records.jsonl')
    rows[2].update(status='error',error='temporary failure')
    write_jsonl(run/'records.jsonl',rows)
    run_inference(inference_args(path,run,'--limit','1'),backend_factory=FakeBackend)
    assert read_json(run/'summary.json')['complete'] is False
    assert read_json(run/'summary.json')['active_errors'] == 0
    run_inference(inference_args(path,run),backend_factory=FakeBackend)
    assert read_json(run/'summary.json')['complete'] is True


def test_null_public_time_uses_legacy_elapsed(dataset,tmp_path):
    _,manifest,gold = dataset
    rows = read_jsonl(gold)
    rows[0].update(time_sec=None,elapsed_s=.42)
    source = tmp_path/'source.jsonl'
    write_jsonl(source,rows)
    assert assignment_rows(source,manifest)[0]['elapsed_s'] == .42


def test_session_limits_resume_at_next_boundary():
    from run_team import session_limits
    assert session_limits(5,2,2) == [4,None]
    assert session_limits(5,2,5) == [None]
    assert session_limits(5,2,0) == [2,4,None]
    with pytest.raises(ValueError):
        session_limits(5,0,0)
