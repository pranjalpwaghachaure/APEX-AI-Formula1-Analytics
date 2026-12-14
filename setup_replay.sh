#!/usr/bin/env bash
# Installs the upstream desktop viewer (https://github.com/IAmTomShaw/f1-race-replay, MIT)
# into vendor/f1-race-replay with its OWN virtualenv. Needs Python 3.11+ and git.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="vendor/f1-race-replay"

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if (3,11)<=sys.version_info[:2]<(3,14) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Need Python 3.11-3.13 (PySide6/Arcade wheels). On macOS: brew install python@3.12" >&2; exit 1
fi
command -v git >/dev/null || { echo "git is required (xcode-select --install)" >&2; exit 1; }

mkdir -p vendor
if [ -d "$DEST/.git" ]; then echo "Updating $DEST"; git -C "$DEST" pull --ff-only
else git clone https://github.com/IAmTomShaw/f1-race-replay.git "$DEST"; fi

echo "Using $($PY --version) to build the viewer environment..."
"$PY" -m venv "$DEST/.venv"
"$DEST/.venv/bin/python" -m pip install --upgrade pip
"$DEST/.venv/bin/python" -m pip install -r "$DEST/requirements.txt"
echo
echo "Done. Reload the Race Replay page > Desktop viewer tab, or test directly:"
echo "  cd $DEST && .venv/bin/python main.py --viewer --year 2024 --round 1"
