#!/usr/bin/env bash
# One-command start for macOS: creates .venv on first run, installs deps, launches APEX AI.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  PY=python3
  command -v python3.12 >/dev/null && PY=python3.12
  "$PY" -m venv .venv
fi
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "APEX AI -> http://127.0.0.1:${APEX_PORT:-5000}"
python run.py
