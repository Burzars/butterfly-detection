#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd "$(dirname "$0")" && pwd)"
bash "$PROJECT/scripts/link_repo_data.sh"
export HF_HOME="$PROJECT/.cache/huggingface"
export HF_HUB_OFFLINE=1
export PYTORCH_ENABLE_MPS_FALLBACK=0
mkdir -p "$PROJECT/outputs/logs"
LOG="$PROJECT/outputs/logs/contest-$(date +%Y%m%d-%H%M%S).log"
COMMAND=("$PROJECT/.venv/bin/python" -u "$PROJECT/run_contest_dataset.py" "$@")
if command -v caffeinate >/dev/null 2>&1; then COMMAND=(caffeinate -i "${COMMAND[@]}"); fi
"${COMMAND[@]}" 2>&1 | tee "$LOG"
