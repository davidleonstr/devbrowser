#!/usr/bin/env sh
set -e
cd "$(dirname "$0")"

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pyinstaller

.venv/bin/python -m PyInstaller --noconfirm --clean --windowed --onedir \
  --name DevBrowser \
  --icon assets/favicon.ico \
  --add-data "config:config" \
  --add-data "web:web" \
  --add-data "assets:assets" \
  --collect-submodules websockets \
  main.py

echo "Done: dist/DevBrowser/"