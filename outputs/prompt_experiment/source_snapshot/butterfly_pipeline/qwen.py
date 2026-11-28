from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import time
from pathlib import Path

from .data import (digest, file_sha, load_image, load_manifest, manifest_hash, read_json,
                   read_jsonl, write_json, write_jsonl)
from .geometry import parse_qwen
from .formats import public_rows

DEFAULT_MODEL = "Qwen/Qwen3-VL-2B-Instruct"
TIMING_SCOPE = "image_io+preprocess+inference+postprocess; excludes load,warmup,result_write"
PROMPTS = {
    "short": "Detect every adult butterfly and adult moth in this photograph. Use one tight bounding box per individual.",
    "detailed": (
        "Locate ALL adult butterflies and adult moths in this photograph as ONE class. "
        "Include daytime and nighttime species, resting adults with folded wings, "
        "partly occluded adults and small visible adults. Exclude caterpillars, eggs, "
        "pupae, cocoons, other insects, flowers and drawings. Use one tight axis-aligned "
        "bounding box per individual around ALL visible wings, body, antennae and legs. "
        "For occluded or cropped adults, box only the visible parts. Do not draw "
        "separate boxes for wings or duplicate an individual. Do not infer hidden individuals."
    ),
}


def build_prompt(name, family):
    coordinates = (
        "Use absolute pixel coordinates of the processed image, NOT a 0-1000 scale."
        if family == "qwen2.5" else
        "Use coordinates normalized to 0-1000 on each axis (top-left 0,0; bottom-right 1000,1000)."
    )
    return (PROMPTS[name] + " " + coordinates +
            ' Return ONLY a valid JSON array: [{"bbox_2d": [x_min, y_min, x_max, y_max], '
            '"label": "butterfly"}]. Both butterflies and moths must have label "butterfly". '
            'Return [] when there are no target adults. Do not include markdown or explanations.')


def choose_device(torch, requested):
    if requested == "auto":
        return "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    if requested == "mps" and not torch.backends.mps.is_available():
        raise ValueError("MPS unavailable. Run native arm64 Python on your Mac; inspect `doctor`. CPU requires --device cpu.")
    if requested == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    return requested


class QwenBackend:
    def __init__(self, config):
        # Never enable an implicit CPU fallback. An explicit environment override is recorded.
        os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "0")
        import torch
        import transformers
        from transformers import AutoProcessor

        self.torch = torch
        self.device = choose_device(torch, config["device"])
        self.dtype_name = config["dtype"]
        if self.dtype_name == "auto":
            self.dtype_name = "float32" if self.device == "cpu" else "float16"
        if self.device == "cpu" and self.dtype_name == "float16":
            raise ValueError("Use float32 for the CPU backend")
        dtype = getattr(torch, self.dtype_name)
        torch.manual_seed(config["seed"])
        cls_name = ("Qwen2_5_VLForConditionalGeneration" if config["family"] == "qwen2.5"
                    else "Qwen3VLForConditionalGeneration")
        cls = getattr(transformers, cls_name, None)
        if cls is None:
            raise ValueError(f"{cls_name} unavailable; install the pinned inference dependencies")
        start = time.perf_counter()
        self.processor = AutoProcessor.from_pretrained(
            config["model"], revision=config["revision"], trust_remote_code=False,
            min_pixels=config["min_pixels"], max_pixels=config["max_pixels"])
        self.model = cls.from_pretrained(
            config["model"], revision=config["revision"], trust_remote_code=False,
            torch_dtype=dtype, attn_implementation=config["attention"], low_cpu_mem_usage=True)
        self.model.to(self.device).eval()
        self.sync()
        self.load_s = time.perf_counter() - start
        self.config = config
        self.runtime = {
            "device": self.device, "dtype": self.dtype_name, "platform": platform.platform(),
            "machine": platform.machine(), "python": platform.python_version(),
            "torch": torch.__version__, "transformers": transformers.__version__,
            "model_commit": getattr(self.model.config, "_commit_hash", None),
            "mps_fallback": os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK", "0"),
            "timing_scope": TIMING_SCOPE,
            "generation": {"do_sample": False, "num_beams": 1, "use_cache": True,
                           "max_new_tokens": config["max_new_tokens"]},
            "preprocessing": self.processor.image_processor.to_dict(),
            "score_semantics": "1.0 is an uncalibrated technical constant, not detector confidence",
        }

    def sync(self):
        if self.device == "mps":
            self.torch.mps.synchronize()
        elif self.device == "cuda":
            self.torch.cuda.synchronize()

    def generate(self, image, prompt):
        messages = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": prompt}]}]
        text = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = self.processor(text=[text], images=[image], return_tensors="pt")
        grid = inputs["image_grid_thw"][0].tolist()
        patch = self.processor.image_processor.patch_size
        model_height, model_width = int(grid[1] * patch), int(grid[2] * patch)
        # Cast floating tensors only. Token indices and image_grid_thw stay integer.
        dtype = getattr(self.torch, self.dtype_name)
        inputs = {key: value.to(device=self.device, dtype=dtype if value.is_floating_point() else value.dtype)
                  for key, value in inputs.items()}
        self.sync()
        start = time.perf_counter()
        with self.torch.inference_mode():
            output = self.model.generate(**inputs, max_new_tokens=self.config["max_new_tokens"],
                                         do_sample=False, num_beams=1, use_cache=True)
        self.sync()
        model_s = time.perf_counter() - start
        generated = output[0, inputs["input_ids"].shape[1]:].detach().cpu()
        raw = self.processor.decode(generated, skip_special_tokens=True, clean_up_tokenization_spaces=False)
        eos = self.model.generation_config.eos_token_id
        eos = eos if isinstance(eos, list) else [eos]
        truncated = len(generated) >= self.config["max_new_tokens"] and int(generated[-1]) not in eos
        memory = ({"allocated_bytes": self.torch.mps.current_allocated_memory(),
                   "driver_allocated_bytes": self.torch.mps.driver_allocated_memory()}
                  if self.device == "mps" else {})
        return {"raw_response": raw, "model_width": model_width, "model_height": model_height,
                "mps_memory_after_generation": memory,
                "generated_tokens": len(generated), "truncated": truncated, "model_s": model_s}


def run_inference(args, *, backend_factory=QwenBackend):
    manifest, root = load_manifest(args.manifest, verify=True)
    selected = manifest["images"]
    if args.limit is not None and args.limit < 1:
        raise ValueError("--limit must be positive")
    if not 0 < args.min_pixels <= args.max_pixels or args.max_new_tokens < 1 or args.warmup < 0 or not 0 < args.nms_iou <= 1:
        raise ValueError("Invalid pixel/token limits or warmup count")
    model_lower = args.model.lower()
    family = args.family
    if family == "auto":
        if "qwen2.5-vl" in model_lower:
            family = "qwen2.5"
        elif "qwen3-vl" in model_lower:
            family = "qwen3"
        else:
            raise ValueError("Set --family qwen2.5 or qwen3 explicitly for a local/custom checkpoint")
    if ("qwen3-vl" in model_lower and family != "qwen3") or ("qwen2.5-vl" in model_lower and family != "qwen2.5"):
        raise ValueError("Checkpoint family and coordinate system disagree")
    if "thinking" in model_lower:
        raise ValueError("This JSON pipeline expects an Instruct checkpoint, not a Thinking checkpoint")
    code_hash = digest({p.name: file_sha(p) for p in sorted(Path(__file__).parent.glob("*.py"))})
    config = {"schema_version": 1, "pipeline_version": "0.1.0", "code_sha256": code_hash,
              "backend": "qwen", "model_role": "qwen" if "qwen3-vl-2b-instruct" in model_lower else "other", "model": args.model,
              "revision": args.revision, "family": family, "prompt_name": args.prompt,
              "prompt": build_prompt(args.prompt, family), "device": args.device, "dtype": args.dtype,
              "attention": args.attention, "min_pixels": args.min_pixels, "max_pixels": args.max_pixels,
              "max_new_tokens": args.max_new_tokens, "nms_iou": args.nms_iou, "seed": args.seed,
              "warmup": args.warmup, "manifest_hash": manifest_hash(manifest),
              "selection": [r["file_name"] for r in selected]}
    signature = digest(config)
    run = Path(args.run)
    run.mkdir(parents=True, exist_ok=True)
    config_path, journal = run / "config.json", run / "records.jsonl"
    if config_path.exists():
        if not args.resume:
            raise ValueError(f"Run exists: {run}; use --resume or another --run")
        if read_json(config_path).get("signature") != signature:
            raise ValueError("Cannot resume with changed data/model/prompt/settings; choose a new run directory")
    elif any(run.iterdir()):
        raise ValueError(f"Nonempty run directory without config: {run}")
    else:
        write_json(config_path, {**config, "signature": signature})
    records = {}
    if journal.exists():
        for row in read_jsonl(journal, journal=True):
            records[row["file_name"]] = row
    active = selected[:args.limit] if args.limit else selected
    todo = [r for r in active if records.get(r["file_name"], {}).get("status") != "ok"]
    session = {"started_at_unix": time.time(), "attempted": len(todo), "load_s": 0., "warmup_s": 0.}
    if todo:
        backend = backend_factory(config)
        runtime_path = run / "runtime.json"
        if runtime_path.exists() and read_json(runtime_path) != backend.runtime:
            raise ValueError("Runtime/model revision changed on resume. Use a new run directory.")
        write_json(runtime_path, backend.runtime)
        session["load_s"] = backend.load_s
        image = load_image(root / todo[0]["file_name"])
        start = time.perf_counter()
        for _ in range(args.warmup):
            backend.generate(image, config["prompt"])
        backend.sync()
        session["warmup_s"] = time.perf_counter() - start
        with journal.open("a", encoding="utf-8") as stream:
            for index, image_row in enumerate(todo, 1):
                # Group/source metadata is only consumed by evaluation, never the backend.
                row = {**image_row, "detections": [], "score_type": "constant_unranked",
                       "status": "error", "elapsed_s": None, "model_s": None}
                start = time.perf_counter()
                try:
                    backend.sync()
                    start = time.perf_counter()
                    image = load_image(root / image_row["file_name"])
                    info = backend.generate(image, config["prompt"])
                    row.update(info)
                    if info["truncated"]:
                        raise ValueError("Generation hit max_new_tokens without EOS; increase limit in a NEW run")
                    row["detections"], row["postprocess"] = parse_qwen(
                        info["raw_response"], width=image.width, height=image.height,
                        model_width=info["model_width"], model_height=info["model_height"],
                        family=family, nms_iou=args.nms_iou)
                    backend.sync()
                    row["status"] = "ok"
                except Exception as exc:
                    row["error"] = f"{type(exc).__name__}: {exc}"
                row["elapsed_s"] = time.perf_counter() - start
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                records[row["file_name"]] = row
                snapshot = [records[r["file_name"]] for r in selected if r["file_name"] in records]
                write_jsonl(run / "predictions.jsonl", snapshot)
                write_jsonl(run / "predictions_public.jsonl", public_rows(snapshot))
                print(f"[{index}/{len(todo)}] {row['file_name']} {row['status']} "
                      f"boxes={len(row['detections'])} {row['elapsed_s']:.2f}s", flush=True)
                if row["status"] != "ok":
                    print(f"  {row['error']}", flush=True)
    ordered = [records[r["file_name"]] for r in selected if r["file_name"] in records]
    write_jsonl(run / "predictions.jsonl", ordered)
    write_jsonl(run / "predictions_public.jsonl", public_rows(ordered))
    session["finished_at_unix"] = time.time()
    with (run / "sessions.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(session) + "\n")
    summary = {"expected": len(selected), "present": len(ordered),
               "ok": sum(r["status"] == "ok" for r in ordered),
               "errors": sum(r["status"] != "ok" for r in ordered),
               "active_errors": sum(records[r['file_name']]['status'] != 'ok' for r in active),
               "complete": len(ordered) == len(selected) and all(r["status"] == "ok" for r in ordered),
               "timing_scope": TIMING_SCOPE, "last_session": session}
    write_json(run / "summary.json", summary)
    if summary["active_errors"]:
        raise ValueError(f"{summary['active_errors']} failed images; inspect {journal}, then retry with --resume")
    return summary


def doctor():
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "0")
    result = {"python": platform.python_version(), "platform": platform.platform(), "machine": platform.machine()}
    for package in ("torch", "transformers", "Pillow", "numpy", "accelerate"):
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = "NOT INSTALLED"
    try:
        result["qwen3_module_available"] = importlib.util.find_spec("transformers.models.qwen3_vl") is not None
    except (ModuleNotFoundError, ImportError):
        result["qwen3_module_available"] = False
    try:
        import torch
        result["mps_built"] = torch.backends.mps.is_built()
        result["mps_available"] = torch.backends.mps.is_available()
        if result["mps_available"]:
            x = torch.ones(4, device="mps")
            result["mps_smoke"] = float((x * 2).sum().cpu()) == 8.
    except ImportError:
        pass
    return result
