import json
import os
import sys
import tempfile
from pathlib import Path

def read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        print(f"[devbrowser] could not read {path}: {e}", file=sys.stderr)
        return default

def write(path, data):
    """Atomic write so a crash can never leave a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[devbrowser] could not write {path}: {e}", file=sys.stderr)
        try:
            os.unlink(tmp)
        except OSError:
            pass