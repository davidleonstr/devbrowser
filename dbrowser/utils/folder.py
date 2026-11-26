from dbrowser.paths import dirs
from dbrowser.constants.proxy import CA_DIR_NAME
import shutil
from pathlib import Path

def clear(folder: Path):
    if not folder.is_dir():
        return
        
    folder = dirs.user() / CA_DIR_NAME
    for item in folder.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()    