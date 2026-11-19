#!/usr/bin/env bash
# Set the app up on macOS / Linux: ./scripts/init.sh [--dev] [--no-ingest] [--yes] [--supabase] [--start]
# Finds a Python 3.11+ and hands over to scripts/init.py (which does all the work and is the same on every platform).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

for py in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    exec "$py" scripts/init.py "$@"
  fi
done

echo "Python 3.11 or newer is required and was not found." >&2
echo "Install it (https://www.python.org/downloads/, or your package manager) and run this again." >&2
exit 1
