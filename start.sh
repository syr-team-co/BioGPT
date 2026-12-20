#!/usr/bin/env bash
# One entry point for a new installation and an existing local workspace.
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"
BUILD=0
ATTACH=0
for arg in "$@"; do
  case "$arg" in
    --build) BUILD=1 ;;
    --detach|-d) ATTACH=0 ;;
    --attach) ATTACH=1 ;;
    --help|-h) echo 'Usage: ./start.sh [--build] [--detach|-d|--attach]'; exit 0 ;;
    *) echo "Unknown argument: $arg" >&2; exit 1 ;;
  esac
done
command -v docker >/dev/null || { echo 'Install and start Docker with Compose first.' >&2; exit 1; }
docker info >/dev/null
docker compose version >/dev/null
up_help="$(docker compose up --help)"
if [[ "$up_help" != *'--wait-timeout'* ]]; then
  echo 'Upgrade Docker Compose: up --wait and --wait-timeout are required.' >&2
  exit 1
fi
BOOTSTRAP_IMAGE="${BIOGPT_BOOTSTRAP_IMAGE:-python:3.11-slim}"
# No host Python/Node dependency. Configuration helper has no container network.
docker run --rm --network none --user "$(id -u):$(id -g)" \
  -v "$PROJECT_ROOT:/bootstrap" -w /bootstrap "$BOOTSTRAP_IMAGE" \
  python scripts/deployment_bootstrap.py configure
COMPOSE=(docker compose --env-file .env --env-file instance/mapcore/deploy.env
  -f docker-compose.yml -f docker-compose.mapcore.yml)
compose() { "${COMPOSE[@]}" "$@"; }
# Fail closed before mutating live services if work is active or cannot be checked.
check_idle() {
  local service running
  for service in backend biolab-runner; do
    running="$(compose ps --status running -q "$service")"
    if [ -n "$running" ]; then
      compose exec -T "$service" python scripts/deployment_bootstrap.py idle
      return
    fi
  done
}
check_idle
service_image() {
  compose config --format json | docker run --rm -i --network none \
    -v "$PROJECT_ROOT:/bootstrap:ro" -w /bootstrap "$BOOTSTRAP_IMAGE" \
    python scripts/deployment_bootstrap.py image "$1"
}
backend_image="$(service_image backend)"
frontend_image="$(service_image frontend)"
base_image="$(service_image worker)"
if [ "$BUILD" = 1 ] || ! docker image inspect "$backend_image" >/dev/null 2>&1 || \
  ! docker image inspect "$frontend_image" >/dev/null 2>&1; then
  compose build backend frontend
fi
if [ "$BUILD" = 1 ] || ! docker image inspect "$base_image" >/dev/null 2>&1; then
  docker build -f Dockerfile --build-arg "BACKEND_IMAGE=$backend_image" -t "$base_image" .
fi
check_idle
# Native folder selection is supported only with the WSL distro's own Docker
# daemon. Docker Desktop's VM does not share this distro's mount namespace.
windows_picker=()
if [[ "${BIOGPT_WINDOWS_FOLDERS:-auto}" != 0 && -n "${WSL_INTEROP:-}" && -n "${WSL_DISTRO_NAME:-}" &&
      "$PROJECT_ROOT" =~ ^/mnt/[a-z]/ && -x /usr/bin/python3 ]] &&
   command -v powershell.exe >/dev/null && command -v wslpath >/dev/null &&
   [[ "$(docker info --format '{{.OperatingSystem}}')" != *'Docker Desktop'* ]]; then
  win_root="$(wslpath -w "$PROJECT_ROOT")"
  windows_picker=(powershell.exe -STA -NoProfile -NonInteractive -ExecutionPolicy Bypass
    -File "$win_root\\scripts\\windows-folders.ps1" -Workspace "$win_root" -Distribution "$WSL_DISTRO_NAME")
  "${windows_picker[@]}" -Mode Prepare
  COMPOSE+=(-f docker-compose.windows-folders.yml)
fi
compose up -d --wait --wait-timeout 180 mapcore-db redis
compose run --rm --no-deps -T backend python scripts/deployment_bootstrap.py initialize
check_idle
up=(up -d --no-deps --wait --wait-timeout 180)
if [ "$BUILD" = 1 ]; then up+=(--force-recreate); fi
compose "${up[@]}" backend biolab-runner frontend
if ((${#windows_picker[@]})); then
  "${windows_picker[@]}" -Mode Start
fi
# Reuse the singleton Windows notification bridge for NTFS host writes.
if [ -n "${WSL_INTEROP:-}" ] && command -v powershell.exe >/dev/null && command -v wslpath >/dev/null; then
  win_root="$(wslpath -w "$PROJECT_ROOT")"
  api_binding="$(compose port backend 5000)"
  api_binding="${api_binding%%$'\n'*}"
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$win_root\\scripts\\start-file-watch.ps1" -Workspace "$win_root" -Api "http://localhost:${api_binding##*:}"
fi
echo 'BioGPT is healthy. Open the frontend port shown below; configure your model in Settings.'
compose port frontend 80
echo 'Existing project files, model settings and Specialist snapshots were preserved.'
if [ "$ATTACH" = 1 ]; then compose logs -f backend biolab-runner frontend; fi
