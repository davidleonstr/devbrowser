import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

JS = ROOT / "web" / "js"
HTML = ROOT / "web" / "html"
CONFIG = ROOT / "config"
ASSETS = ROOT / "assets"

def user() -> Path:
    """Writable folder for user overrides + saved preferences.

    Override with the DEVBROWSER_HOME environment variable.
    """
    env = os.environ.get("DEVBROWSER_HOME")
    if env:
        p = Path(env).expanduser()
    elif sys.platform == "win32":
        p = Path(os.environ.get("APPDATA", str(Path.home()))) / "DevBrowser"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "DevBrowser"
    else:
        p = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "devbrowser"
    p.mkdir(parents=True, exist_ok=True)
    return p