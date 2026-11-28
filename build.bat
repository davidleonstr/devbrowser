@echo off
setlocal
cd /d "%~dp0"

python -m venv .venv || exit /b 1
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || exit /b 1

.venv\Scripts\python -m PyInstaller --noconfirm --clean --windowed --onedir ^
  --name DevBrowser ^
  --icon assets\favicon.ico ^
  --add-data "config;config" ^
  --add-data "web;web" ^
  --add-data "assets;assets" ^
  --collect-submodules websockets ^
  main.py || exit /b 1

echo Done: dist\DevBrowser\DevBrowser.exe