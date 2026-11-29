#!/usr/bin/env bash
# Source-only reference host loop; the Python driver owns the checkpoint and lock.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec "${FACTORY_PYTHON:-python3}" "$here/factory_queue.py" "$@"
