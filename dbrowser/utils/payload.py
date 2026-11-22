import json
from dbrowser.paths import js

def build(cfg):
    """Read js/payload.js and inline the JSON config the page-side code needs."""
    src = js.PAYLOAD.read_text(encoding="utf-8")
    page_cfg = {
        "overlay": cfg.get("overlay", {}),
        "inspector": cfg.get("inspector", {}),
        "performance": {"interval_ms": cfg.get("performance.interval_ms", 1000)},
    }
    return src.replace("/*__DT_CONFIG__*/ {}", json.dumps(page_cfg))