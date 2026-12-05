#!/usr/bin/env bash
set -euo pipefail

echo "[1/3] Environment check"
python scripts/check_env.py

echo "[2/3] Python syntax check"
python -m compileall -q app.py app_config.py backend

echo "[3/3] Unit tests"
pytest -q

echo "Done."
