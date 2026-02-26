#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example — fill in your settings."
else
    echo ".env already exists, skipping."
fi

echo "Done."
