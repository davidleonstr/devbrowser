"""Actions on DevBrowser itself (device preview, panels, proxy, recorder).

Every function except proxy_send touches widgets and must run on the GUI thread.
"""
import json

from dbrowser.proxy.http import display_text
from dbrowser.utils.transformers import text2bin

TABS = ["console", "elements", "performance", "network", "chromium_devtools"]

def ui_state(win):
    return {"device": win.dev_key, "viewport": [win.dev_w, win.dev_h], "zoom": win.zoom_combo.currentText(),
            "devices": list(win.devices), "devtools_visible": win.dock.isVisible(),
            "devtools_tab": TABS[win.tabs.currentIndex()],
            "overlays": {n: getattr(win, "act_" + n).isChecked() for n in ("inspect", "measure", "grid", "outline")}}

def browser_ui(win, device=None, width=None, height=None, rotate=False, zoom=None, devtools_visible=None,
               devtools_tab=None, overlays=None, select_element=None):
    if device:
        if device not in win.devices:
            raise ValueError("Unknown device; choose from %s" % list(win.devices))
        win.set_device(device)
    if width or height:
        w, h = width or win.dev_w, height or win.dev_h
        win._enter_custom(max(200, min(5000, w)), max(200, min(5000, h)))
    if rotate:
        win.rotate()
    if zoom:
        i = win.zoom_combo.findText(zoom)
        if i < 0:
            raise ValueError("Unknown zoom value")
        win.zoom_combo.setCurrentIndex(i)
    if devtools_visible is not None:
        win.dock.setVisible(devtools_visible)
    if devtools_tab:
        win.dock.show()
        win.tabs.setCurrentIndex(TABS.index(devtools_tab))
    for name, on in (overlays or {}).items():
        if name in ("inspect", "measure", "grid", "outline"):
            getattr(win, "act_" + name).setChecked(bool(on))
    if select_element:
        win.run_js("window.__dt&&__dt.selectBySelector(%s)" % json.dumps(select_element))
    return ui_state(win)

def recorder(win, action, path=None):
    rec = win.recorder
    if action == "start":
        rec.start()
    elif action == "stop":
        rec.stop()
    elif action == "save":
        if rec.last is None:
            raise ValueError("Nothing recorded yet (stop first, then wait a second)")
        if not path:
            raise ValueError("save needs a path")
        with open(path, "x", encoding="utf-8") as f:        # "x": never overwrite a file
            json.dump(rec.last, f)
        return {"saved": path}
    elif action != "status":
        raise ValueError("Unknown recorder action")
    return {"recording": rec.recording, "events": len(rec.events),
            "last_recording": rec.last["meta"] if rec.last else None}

def _row(f):
    return {"id": f.id, "state": f.state, "method": f.method, "status": f.status, "url": f.url[:300]}

def proxy(win, action, flow_id=None, intercept=None, intercept_responses=None, raw=None,
          rules=None, scope=None, scope_only=None, filter="", limit=40):
    ui = getattr(win, "proxy_ui", None)
    if ui is None:
        raise ValueError("The proxy is disabled")
    core = ui.core
    if action == "status":
        return {"port": core.port, "intercept": bool(core.s.get("intercept")),
                "intercept_responses": bool(core.s.get("intercept_responses")),
                "scope": core.s.get("scope"), "scope_only": bool(core.s.get("scope_only")),
                "rules": core.s.get("rules") or [], "held": [_row(f) for f in list(core.held.values())]}
    if action == "configure":
        if intercept is not None:
            ui.act_int.setChecked(bool(intercept))
        for key, value in (("intercept_responses", intercept_responses), ("rules", rules),
                           ("scope", scope), ("scope_only", scope_only)):
            if value is not None:
                ui.setting(key, value)
        return proxy(win, "status")
    if action == "history":
        rows = [_row(f) for f in core.snapshot() if filter.lower() in f.url.lower()]
        return {"total": len(rows), "flows": rows[-limit:]}
    fl = core.flows.get(flow_id)
    if fl is None:
        raise ValueError("Unknown flow_id")
    if action == "get":
        return {**_row(fl), "target": "%s://%s:%d" % (fl.scheme, fl.host, fl.port),
                "request": display_text(fl.raw_request(), 12000),
                "response": display_text(fl.raw_response(), 12000) if fl.status else None, "error": fl.error}
    if action in ("forward", "drop"):
        if flow_id not in core.held:
            raise ValueError("That flow is not held")
        data = None
        if raw:
            data = text2bin(raw.replace("\r\n", "\n"), "utf-8")
        core.release(flow_id, action, data)
        return {action: flow_id}
    raise ValueError("Unknown proxy action")

def proxy_send(win, scheme, host, port, raw):
    """Repeater: send a raw request. Blocking network I/O, so it runs on the worker thread."""
    ui = getattr(win, "proxy_ui", None)
    if ui is None:
        raise ValueError("The proxy is disabled")
    r = ui.core.send_raw(scheme, host, port, text2bin(raw, "utf-8"))
    return {"status": r["status"], "ms": r["ms"], "error": r["error"], "response": display_text(r["raw"], 12000)}
