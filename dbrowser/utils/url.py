from PyQt6.QtCore import QUrl

def normalize(text, cfg):
    """Turn what the user typed into a URL (search, local host, scheme-less host...)."""
    t = text.strip()
    if not t:
        return QUrl("about:blank")
    if "://" in t or t.startswith(("about:", "data:", "file:", "javascript:")):
        return QUrl.fromUserInput(t)
    prefixes = tuple(cfg.get("local_host_prefixes", ["localhost"]))
    if " " in t or ("." not in t and not t.startswith("localhost") and ":" not in t):
        q = bytes(QUrl.toPercentEncoding(t)).decode()
        tpl = cfg.get("search_engine", "https://duckduckgo.com/?q={query}")
        return QUrl(tpl.replace("{query}", q))
    host = t.split("/")[0]
    if host.startswith(prefixes):
        return QUrl("http://" + t)
    return QUrl("https://" + t)