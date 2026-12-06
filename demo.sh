#!/usr/bin/env bash
# One command: score the tool against the baseline, then open the comparison UI.
#   ./demo.sh                 (opens http://127.0.0.1:8765)
#   ./demo.sh --no-open       (don't launch a browser)
#   ./demo.sh --port 9000
set -euo pipefail
cd "$(dirname "$0")"
PY=python3
# PDFs are read with poppler's `pdftotext` if present, else `pypdf` (installed into ./.venv on demand).
if ! command -v pdftotext >/dev/null 2>&1 && ! $PY -c "import pypdf" >/dev/null 2>&1; then
  echo "No PDF reader found; installing pypdf into .venv ..."
  $PY -m venv .venv
  . .venv/bin/activate
  pip install -q -r requirements.txt
  PY=python
fi
exec $PY -m router demo "$@"
