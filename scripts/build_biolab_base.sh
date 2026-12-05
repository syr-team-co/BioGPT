#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

PROJECT_NAME="$(basename "$PROJECT_ROOT" | tr '[:upper:]' '[:lower:]')"
BACKEND_IMAGE="${PROJECT_NAME}-backend:latest"
WORKER_IMAGE="biolab-base:latest"

run_docker() {
  docker "$@"
}

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker CLI is not installed or not on PATH." >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  if command -v sg >/dev/null 2>&1 && getent group docker >/dev/null 2>&1 && sg docker -c 'docker info >/dev/null 2>&1'; then
    echo "Docker is accessible via group 'docker' for this shell. Using: sg docker -c ..."
    run_docker() {
      local quoted=()
      local arg
      for arg in "$@"; do
        quoted+=("$(printf '%q' "$arg")")
      done
      sg docker -c "docker ${quoted[*]}"
    }
  else
    cat >&2 <<'EOF'
ERROR: Cannot access Docker daemon.

Linux/WSL fix, usually:
  sudo usermod -aG docker "$USER"
  newgrp docker

Or restart WSL / your terminal after adding the user to the docker group.
Windows/macOS users should start Docker Desktop and retry.
EOF
    exit 1
  fi
fi

if ! run_docker compose version >/dev/null 2>&1; then
  echo "ERROR: Docker Compose plugin is unavailable. Install Docker Compose v2 plugin." >&2
  exit 1
fi

if ! run_docker image inspect "$BACKEND_IMAGE" >/dev/null 2>&1; then
  echo "Backend image $BACKEND_IMAGE is missing. Building backend first..."
  DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-0}" COMPOSE_DOCKER_CLI_BUILD="${COMPOSE_DOCKER_CLI_BUILD:-0}" \
    run_docker compose build backend
fi

echo "Building $WORKER_IMAGE from local $BACKEND_IMAGE ..."
DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-0}" COMPOSE_DOCKER_CLI_BUILD="${COMPOSE_DOCKER_CLI_BUILD:-0}" \
  run_docker build -f Dockerfile -t "$WORKER_IMAGE" .

echo "Smoke testing $WORKER_IMAGE ..."
container_id="$(run_docker run --rm -d "$WORKER_IMAGE")"
cleanup() {
  run_docker rm -f "$container_id" >/dev/null 2>&1 || true
}
trap cleanup EXIT
sleep 1
run_docker exec "$container_id" python - <<'PY'
import docker
import matplotlib
import numpy
import pandas
import seaborn
print("BioLab worker base smoke OK")
PY

echo "Done: $WORKER_IMAGE is ready."
