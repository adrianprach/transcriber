#!/usr/bin/env bash
# Compatibility wrapper; use ./setup.sh directly.
set -euo pipefail
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/setup.sh" "$@"
