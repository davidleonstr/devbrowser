"""JSON configuration (shipped defaults + user overrides) and saved preferences."""
from .paths import dirs
from pathlib import Path
from dbrowser.utils.json import read, write
from dbrowser.utils.dict import merge

class Config:
    """Read-only settings.

    settings = config/settings.json  <  <user dir>/settings.json   (deep-merged)
    devices  = config/devices.json   <  <user dir>/devices.json    (per-device merge;
               set a device to null in the user file to remove it)
    """

    def __init__(self):
        self.user_dir = dirs.user()
        self.user_settings_path = self.user_dir / "settings.json"
        self.user_devices_path = self.user_dir / "devices.json"

        shipped = read(dirs.CONFIG / "settings.json", {})
        user = read(self.user_settings_path, {})
        self.settings = merge(shipped, user if isinstance(user, dict) else {})

        devs = read(dirs.CONFIG / "devices.json", {})
        udevs = read(self.user_devices_path, {})
        merged = merge(devs, udevs if isinstance(udevs, dict) else {})
        self.devices = {k: v for k, v in merged.items() if isinstance(v, dict)}
        if "desktop" not in self.devices:
            self.devices = {"desktop": dict(label="Desktop", short="Desktop", w=None, h=None, ua=None,
                                            bezel=0, radius=0, scrollbars=True), **self.devices}

    def get(self, dotted, default=None):
        cur = self.settings
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def ensure_user_files(self):
        """Create empty override files so the user has something to open and edit."""
        if not self.user_settings_path.exists():
            write(self.user_settings_path, {})
        if not self.user_devices_path.exists():
            write(self.user_devices_path, {})

class Prefs:
    """Saved UI state (geometry, device, toggles, last URL, ...). Flat key/value JSON."""

    def __init__(self, path):
        self.path = Path(path)
        data = read(self.path, {})
        self.data = data if isinstance(data, dict) else {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value

    def save(self):
        write(self.path, self.data)

    def reset(self):
        self.data = {}
        self.save()
