#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ -n "${FRAMECRAFT_PYTHON:-}" ]; then
    python="$FRAMECRAFT_PYTHON"
elif [ -f .eraser-venv/.ready ] && [ -x .eraser-venv/bin/python ]; then
    python=.eraser-venv/bin/python
elif [ -x .venv/bin/python ]; then
    python=.venv/bin/python
else
    python=python3
fi
exec "$python" server.py "$@"
