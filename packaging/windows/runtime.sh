#!/bin/bash
# Only invoked in the NEW private Ubuntu instance created by BioGPT Setup.
# Never install packages or change the service state in a user's existing distro.
set -eu
[[ "$#" = 1 && "$1" =~ ^biogpt-[0-9a-f]{16}$ && "${WSL_DISTRO_NAME:-}" = "$1" && $(id -u) = 0 ]]
. /etc/os-release
[[ "$ID" = ubuntu && "$VERSION_ID" = 24.04 ]]
export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! docker buildx version >/dev/null 2>&1; then
    apt-get -o Acquire::Retries=3 update
    apt-get -o Acquire::Retries=3 install -y docker.io docker-compose-v2 docker-buildx python3 ca-certificates
fi
if ! docker info >/dev/null 2>&1; then
    service docker start
fi
docker compose version
docker info --format '{{.ServerVersion}}'
