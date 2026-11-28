#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd "$(dirname "$0")" && pwd)"
bash "$PROJECT/scripts/link_repo_data.sh"
export HF_HOME="$PROJECT/.cache/huggingface"
export PYTORCH_ENABLE_MPS_FALLBACK=0
mkdir -p "$PROJECT/outputs/logs"
LOG="$PROJECT/outputs/logs/run-$(date +%Y%m%d-%H%M%S).log"
"$PROJECT/.venv/bin/python" -u "$PROJECT/run_team.py" "$@" 2>&1 | tee "$LOG"
