#!/usr/bin/env bash
# Backwards-compatible install entry; performs the complete deployment.
set -euo pipefail
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/deploy.sh" "$@"
