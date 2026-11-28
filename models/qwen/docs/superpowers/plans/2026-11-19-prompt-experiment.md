# Explicit-negative prompt experiment

Goal: test one new general Qwen prompt on all 400 team photos and prepare the best Qwen configuration for a separate exam run.
Spec: final-project-readme_updated.md sections 1, 4, 5; user explicitly authorized implementation and execution.

Design: keep the existing inference package and baseline artifacts byte-for-byte unchanged. A separate experiment driver registers a frozen prompt through the existing PROMPTS registry, reuses run_inference and all original generation settings, runs fresh 25-photo processes, and evaluates full coverage. A frozen prompt specification travels with the selected Qwen configuration and is validated/replayed by an exam command. This avoids invalidating the original baseline's code fingerprint.

- [x] Add tests for exact prompt replay, refusal of changed frozen settings, fresh-session limits/resume, independent output paths and exam export on a toy dataset.
- [x] Implement standalone qwen_experiments.py with experiment/worker/exam commands. Use immutable worker specs and plans, pilot3 then full400, bounded retries, source snapshots, per-image journals, external evaluator only if present.
- [x] Record hypothesis before inference. Only factor: prompt. Baseline Qwen raw vs explicit negatives raw. Weights, dtype, preprocessing, seed, greedy generation, NMS disabled all identical. One new prompt, no grid search.
- [x] Run tests and review, then actual MPS pilot/full400. Keep baseline hashes and golden SHA unchanged.
- [x] Compare F1@.5 (primary), .75, P/R, TP/FP/FN, empty FP, groups and timing. Discuss timing limitations because old baseline's first72 photos used longer sessions. Ties keep baseline; do not use speed to break a quality tie here.
- [x] Save best-Qwen-only selection, exact prompt, settings, reports, deltas and galleries; document concrete exam command, without running absent exam images or submitting to Contest.

Acceptance: two complete 400-photo prompt variants; all unsuccessful trials retained; 400 unique successful records per run; no golden edits, no source categories in inference; strongest Qwen configuration chosen by F1, not only negative FP. Three-model winner remains pending detector outputs.

Hypothesis: explicitly excluding flies, mosquitoes, beetles (including ladybugs), bees, wasps and ants can reduce false positives on non-target insects. Risk: more false negatives on narrow/folded-wing adult moths. Repeat folded-wing positive rule to preserve the required class. No per-photo instructions or category hints.

Review focus: worker specs cannot point to another dataset or mutate frozen prompts; changed settings must reject resume; exam replay must support the custom prompt exactly; no error/missing photo may enter metrics or submission; baseline outputs remain unchanged.

Completed400/400 new prompt,0 technical errors,400 unique successes. Baseline/golden hashes unchanged. F1 .950884→.960159, FP19→13, FN6→7; selected explicit_negatives_v1.53 tests pass. Review issue: future main-revision exam replay, fixed RED→GREEN pinned_exam_config. Main partial leaderboard includes all3 Qwen configurations. Actual exam and other detector outputs absent.
