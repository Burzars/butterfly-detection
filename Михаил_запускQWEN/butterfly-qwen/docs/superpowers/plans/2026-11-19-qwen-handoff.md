# Qwen handoff implementation plan

Goal: run Qwen/Qwen3-VL-2B-Instruct locally on the canonical 400 photographs, retain evidence and compare raw/NMS 0.95.
Spec: user's detailed request; final-project-readme_updated.md and dataset_handoff_400/README.md.
Architecture: retain existing inference, matching and comparison; add handoff validation, public JSONL and root launcher. Images and golden stay in place.
Constraints: golden SHA f7893a8d2952be0bbaa56b609f9611e84fc9fa6cf791e0507b74b18b36413579; 400 IDs, 248 boxes, 160 negatives. MPS default; no automatic CPU fallback. No labels in inference. No Contest submission.

- [x] Task 1: tests for time_sec, boxes:null, public export and interruption-safe per-image snapshots; implement in formats.py/qwen.py/evaluation.py. Run full pytest suite.
- [x] Task 2: validate handoff IDs, image hashes/decoding/EXIF, source metadata and gold; save audit and metadata CSV, using original paths. Add tests including wrong SHA/missing photo. Adapt run_pipeline.py to canonical sibling paths, automatic pilot then full run, bounded retries and public outputs; root run_qwen.sh. Run full suite.
- [x] Task 3: install project venv, doctor, freeze exact HF revision and dependencies, pilot 3 real images; check raw outputs/coordinates/memory/time. Continue all 400; resume only failures. Evaluate full set and NMS with existing maximum-cardinality matcher, gallery and reports; invoke team evaluator if supplied.
- [x] Task 4: review code, final tests, recompute golden hash, document real measured results and missing artifacts.

Review focus: null with no error must fail; conflicting timing aliases must fail; changed photo/golden must fail before inference; incomplete outputs must not be scored; resume must preserve successes and exact weight revision.

Execution: user explicitly requested autonomous implementation and full run, so no additional design/plan approval. Working in supplied project: it is an untracked folder under a home-level git repository, not a project checkout; do not modify that repository or create commits there.

Review: independent read-only reviewer found journal newline/UTF-8 recovery, interrupted NMS outputs and pilot scoped errors; all reproduced RED then fixed GREEN. Timing alias null handling also covered. Whole suite: 45 tests. No photo predictions existed before these fixes; setup config archived in outputs/setup_attempt_1841, logs/cache preserved.

Final: actual Qwen MPS/FP16 400/400, 400 unique journal successes, 0 technical errors. F1 .950884/.860511, TP242 FP19 FN6; NMS removed0. Public roundtrip/metrics/full SHA verified. 46 tests pass; independent review has no remaining Important findings. Main team evaluator and other detector outputs absent, explicitly partial report. Memory cache growth addressed by fresh <=25-photo sessions without changing inference code or repeating 72 completed photos; interrupted load/warmup overhead is explicitly unreported, per-photo times retained.
