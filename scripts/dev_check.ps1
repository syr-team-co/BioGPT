Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

Write-Host "[1/3] Environment check"
python scripts/check_env.py

Write-Host "[2/3] Python syntax check"
python -m compileall -q app.py app_config.py backend

Write-Host "[3/3] Unit tests"
pytest -q

Write-Host "Done."
