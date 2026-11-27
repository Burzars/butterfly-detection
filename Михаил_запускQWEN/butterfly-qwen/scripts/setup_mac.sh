#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -z "${BUTTERFLY_PYTHON:-}" ]]; then
  if command -v python3.12 >/dev/null 2>&1; then
    BUTTERFLY_PYTHON=python3.12
  else
    BUTTERFLY_PYTHON=python3
  fi
fi
"$BUTTERFLY_PYTHON" - <<'PY'
import platform, sys
if not (3, 11) <= sys.version_info[:2] <= (3, 13):
    raise SystemExit("Use Python 3.11, 3.12 or 3.13; recommended: 3.12.")
if platform.system() != "Darwin" or platform.machine() != "arm64":
    raise SystemExit("This recipe is for native arm64 Python on an Apple Silicon Mac (avoid Rosetta).")
PY
"$BUTTERFLY_PYTHON" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-mac.txt
.venv/bin/python -m pip install -e . --no-deps
.venv/bin/python -m butterfly_pipeline doctor
echo "Setup complete. Run: source .venv/bin/activate"
