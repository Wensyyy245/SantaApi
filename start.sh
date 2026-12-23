#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import aiogram, cryptography, dotenv' 2>/dev/null; then
    .venv/bin/python -m pip install -r requirements.txt
fi
if [ ! -f .env ] && [ -z "${BOT_TOKEN:-}" ]; then
    .venv/bin/python configure.py
fi
exec .venv/bin/python -m santa
