"""Small helpers shared by several modules."""

from PyQt6.QtCore import QByteArray

def cb64(ba):
    return bytes(ba.toBase64()).decode()

def cint(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default

def txt(v):
    if v is None:
        return ""
    if isinstance(v, (bytes, QByteArray)):
        return bytes(v).decode("utf-8", "replace")
    return str(v)