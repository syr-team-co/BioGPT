#!/usr/bin/env bash
# Fresh install or explicit upgrade; same protected startup path.
set -euo pipefail
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/start.sh" --build "$@"
