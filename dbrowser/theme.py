"""Palette / style application driven by settings.json."""
from PyQt6.QtGui import QColor, QPalette

def apply(app, cfg):
    app.setStyle(cfg.get("theme.style", "Fusion"))
    pal = QPalette()
    for name, col in (cfg.get("theme.palette", {}) or {}).items():
        role = getattr(QPalette.ColorRole, name, None)
        if role is not None:
            pal.setColor(role, QColor(col))
    app.setPalette(pal)
