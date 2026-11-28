"""Page-level agent actions, implemented over CDP. Runs on the agent's worker thread."""
import base64
import json
import time

from dbrowser.paths import js
from .cdp import CdpError

MODIFIERS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}
# name -> (key, code, windows virtual key code, text)
KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""), "escape": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""), "delete": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "), "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""), "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""), "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""), "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
    **{"f%d" % i: ("F%d" % i, "F%d" % i, 111 + i, "") for i in range(1, 13)},
}

class Browser:
    def __init__(self, cdp, cancel):
        self.cdp, self.cancel = cdp, cancel
        self._lib = js.AGENT.read_text(encoding="utf-8")

    # ------------------------------------------------------------ helpers
    def sleep(self, seconds):
        if self.cancel.wait(seconds):
            raise CdpError("stopped by the user")

    def _not_paused(self):
        if self.cdp.paused:
            raise CdpError("The page is paused in the debugger. Use the debugger tool (state / resume) first.")

    def evaluate(self, expression, timeout=20, repl=False):
        r = self.cdp.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
            "userGesture": True, "replMode": repl, "timeout": int(timeout * 1000),
        }, timeout=timeout + 5, until_paused=True)
        if r is None:
            return {"paused_in_debugger": True}
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise CdpError(d.get("exception", {}).get("description") or d.get("text", "JavaScript error"))
        res = r.get("result", {})
        return res.get("value", res.get("unserializableValue", res.get("description")))

    def lib(self, method, *args):
        self._not_paused()
        call = ", ".join(json.dumps(a) for a in args)
        return self.evaluate("%s\n;window.__ai.%s(%s)" % (self._lib, method, call))

    def wait_ready(self, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.cdp.paused:
                return "paused"
            try:
                if self.evaluate("document.readyState", timeout=3) == "complete":
                    return "complete"
            except CdpError:
                pass                                  # context destroyed while navigating
            self.sleep(0.15)
        return "still loading"

    def page_state(self, ready="complete"):
        if self.cdp.paused:
            return {"paused_in_debugger": True}
        try:
            return {"url": self.evaluate("location.href"), "title": self.evaluate("document.title"), "load": ready}
        except CdpError as e:
            return {"load": ready, "note": str(e)}

    def settle(self):
        """Give an action a moment to start a navigation, then wait for the document."""
        self.sleep(0.35)
        return self.page_state(self.wait_ready(10))

    # ------------------------------------------------------------ reading
    def snapshot(self, max_elements=200, max_text=4000):
        return self.lib("snapshot", max_elements, max_text)

    def get_content(self, target=None, html=False, offset=0, limit=12000):
        s = self.lib("content", target, html) or ""
        return {"total_chars": len(s), "offset": offset, "content": s[offset:offset + limit]}

    def screenshot(self, full_page=False):
        self._not_paused()
        r = self.cdp.call("Page.captureScreenshot",
                          {"format": "jpeg", "quality": 70, "captureBeyondViewport": bool(full_page)}, timeout=30)
        return r["data"]

    # ------------------------------------------------------------ real input
    def _point(self, target, x, y):
        if target:
            p = self.lib("point", target)
            if not p["visible"]:
                raise CdpError("Element is not visible")
            return p["x"], p["y"], p["covered"]
        if x is None or y is None:
            raise CdpError("Give either target or both x and y")
        return x, y, None

    def _mouse(self, kind, x, y, **kw):
        return self.cdp.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **kw}, until_paused=True)

    def click(self, target=None, x=None, y=None, button="left", count=1):
        self._not_paused()
        x, y, covered = self._point(target, x, y)
        self._mouse("mouseMoved", x, y)
        for n in range(1, count + 1):
            for kind in ("mousePressed", "mouseReleased"):
                if not self.cdp.paused:
                    self._mouse(kind, x, y, button=button, clickCount=n)
        out = self.settle()
        out["clicked_at"] = [round(x), round(y)]
        if covered:
            out["warning"] = "another element was on top: %s" % covered
        return out

    def hover(self, target=None, x=None, y=None):
        self._not_paused()
        x, y, _ = self._point(target, x, y)
        self._mouse("mouseMoved", x, y)
        return {"hovered_at": [round(x), round(y)]}

    def drag(self, from_x, from_y, to_x, to_y):
        self._not_paused()
        self._mouse("mouseMoved", from_x, from_y)
        self._mouse("mousePressed", from_x, from_y, button="left", buttons=1, clickCount=1)
        for i in range(1, 11):
            self._mouse("mouseMoved", from_x + (to_x - from_x) * i / 10, from_y + (to_y - from_y) * i / 10,
                        button="left", buttons=1)
        self._mouse("mouseReleased", to_x, to_y, button="left", clickCount=1)
        return {"dragged": True}

    def scroll(self, dx=0, dy=600, target=None):
        self._not_paused()
        if target:
            x, y, _ = self._point(target, None, None)
        else:
            x, y = self.evaluate("[innerWidth / 2, innerHeight / 2]")
        self._mouse("mouseWheel", x, y, deltaX=dx, deltaY=dy)
        self.sleep(0.4)
        return {"scroll": self.evaluate("[Math.round(scrollX), Math.round(scrollY)]")}

    def type_text(self, text, target=None, clear=True, submit=False):
        self._not_paused()
        if target:
            self.lib("focus", target, clear)
        if text:
            self.cdp.call("Input.insertText", {"text": text}, until_paused=True)
        elif clear and target:
            self.press_key("Backspace", settle=False)
        if submit:
            self.press_key("Enter", settle=False)
        return self.settle()

    def press_key(self, key, settle=True):
        """'Enter', 'a', 'Ctrl+a', 'Shift+Tab' ..."""
        self._not_paused()
        *mods, name = key.split("+") if key != "+" else ["+"]
        mask = 0
        for m in mods:
            if m.lower() not in MODIFIERS:
                raise CdpError("Unknown modifier %r" % m)
            mask |= MODIFIERS[m.lower()]
        if name.lower() in KEYS:
            k, code, vk, text = KEYS[name.lower()]
        elif len(name) == 1:
            k, text = name, name
            vk = ord(name.upper()) if name.isalnum() else 0
            code = ("Key" + name.upper()) if name.isalpha() else ("Digit" + name if name.isdigit() else "")
        else:
            raise CdpError("Unknown key %r" % name)
        if mask & ~8:                       # Ctrl/Alt/Meta shortcuts produce no text
            text = ""
        base = {"modifiers": mask, "key": k, "code": code, "windowsVirtualKeyCode": vk}
        down = dict(base, type="keyDown" if text else "rawKeyDown")
        if text:
            down.update(text=text, unmodifiedText=text)
        if mask & 6 and k.lower() == "a":
            down["commands"] = ["selectAll"]
        self.cdp.call("Input.dispatchKeyEvent", down, until_paused=True)
        if not self.cdp.paused:
            self.cdp.call("Input.dispatchKeyEvent", dict(base, type="keyUp"), until_paused=True)
        return self.settle() if settle else {"pressed": key}

    def select_option(self, target, values):
        selected = self.lib("select", target, values)
        return dict(self.settle(), selected=selected)

    def upload_files(self, target, paths):
        self._not_paused()
        self.lib("find", target)          # injects the helper and validates the target
        r = self.cdp.call("Runtime.evaluate", {"expression": "window.__ai.find(%s)" % json.dumps(target)})
        self.cdp.call("DOM.setFileInputFiles", {"files": paths, "objectId": r["result"]["objectId"]})
        return {"uploaded": paths}

    def wait_for(self, selector=None, text=None, seconds=10):
        if not selector and not text:
            self.sleep(min(seconds, 60))
            return {"waited": seconds}
        cond = []
        if selector:
            cond.append("!!document.querySelector(%s)" % json.dumps(selector))
        if text:
            cond.append("!!document.body && document.body.innerText.includes(%s)" % json.dumps(text))
        end = time.monotonic() + min(seconds, 60)
        while time.monotonic() < end:
            try:
                if self.evaluate(" && ".join(cond), timeout=3) is True:
                    return {"found": True}
            except CdpError:
                pass
            self.sleep(0.2)
        return {"found": False}

    # ------------------------------------------------------------ debugging
    def console_logs(self, level=None, limit=50, clear=False):
        items = [e for e in list(self.cdp.console) if not level or e["level"] == level]
        if clear:
            self.cdp.console.clear()
        return {"total": len(items), "entries": items[-limit:]}

    def network_requests(self, filter="", limit=40):
        rows = [{k: r.get(k) for k in ("id", "method", "status", "type", "url", "error")}
                for r in list(self.cdp.requests.values()) if filter.lower() in (r["url"] or "").lower()]
        for r in rows:
            r["url"] = r["url"][:300]
        return {"total": len(rows), "requests": rows[-limit:]}

    def network_request(self, request_id, max_body=8000):
        r = self.cdp.requests.get(request_id)
        if r is None:
            raise CdpError("Unknown request id")
        out = dict(r)
        try:
            b = self.cdp.call("Network.getResponseBody", {"requestId": request_id})
            body = b.get("body", "")
            if b.get("base64Encoded"):
                body = base64.b64decode(body).decode("utf-8", "replace")
            out["body"], out["body_chars"] = body[:max_body], len(body)
        except CdpError as e:
            out["body_error"] = str(e)
        return out

    def _frames(self):
        frames = []
        for f in self.cdp.paused.get("callFrames", [])[:12]:
            loc = f["location"]
            frames.append({"frame": len(frames), "function": f.get("functionName") or "(anonymous)",
                           "script_id": loc["scriptId"], "url": f.get("url") or self.cdp.scripts.get(loc["scriptId"]),
                           "line": loc["lineNumber"] + 1, "column": loc.get("columnNumber", 0) + 1})
        return frames

    def debug_state(self):
        if not self.cdp.paused:
            return {"paused": False}
        out = {"paused": True, "reason": self.cdp.paused.get("reason"), "call_stack": self._frames()}
        scope = []
        for s in self.cdp.paused["callFrames"][0].get("scopeChain", []):
            if s["type"] in ("local", "closure", "block") and "objectId" in s["object"]:
                props = self.cdp.call("Runtime.getProperties",
                                      {"objectId": s["object"]["objectId"], "ownProperties": True})
                for p in props.get("result", [])[:40]:
                    v = p.get("value", {})
                    scope.append({"scope": s["type"], "name": p["name"],
                                  "value": str(v.get("value", v.get("description", v.get("type"))))[:300]})
        out["variables"] = scope
        return out

    def debugger(self, action, url=None, line=None, condition=None, breakpoint_id=None,
                 expression=None, frame=0, script_id=None, offset=0):
        c = self.cdp
        c.call("Debugger.enable")            # idempotent
        if action == "set_breakpoint":
            if not url or not line:
                raise CdpError("set_breakpoint needs url (substring) and line (1-based)")
            import re
            p = {"urlRegex": ".*" + re.escape(url) + ".*", "lineNumber": line - 1}
            if condition:
                p["condition"] = condition
            return c.call("Debugger.setBreakpointByUrl", p)
        if action == "remove_breakpoint":
            c.call("Debugger.removeBreakpoint", {"breakpointId": breakpoint_id})
            return {"removed": breakpoint_id}
        if action == "pause_on_exceptions":
            state = expression if expression in ("none", "uncaught", "all") else "uncaught"
            c.call("Debugger.setPauseOnExceptions", {"state": state})
            return {"pause_on_exceptions": state}
        if action == "list_scripts":
            return {"scripts": [{"script_id": k, "url": v} for k, v in list(c.scripts.items()) if v][-100:]}
        if action == "get_source":
            s = c.call("Debugger.getScriptSource", {"scriptId": script_id})["scriptSource"]
            return {"total_chars": len(s), "offset": offset, "source": s[offset:offset + 10000]}
        if action == "pause":
            c.call("Debugger.pause")
            self.sleep(0.5)
            return self.debug_state()
        if action == "state":
            return self.debug_state()
        if not c.paused:
            raise CdpError("The page is not paused")
        if action == "evaluate":
            fid = c.paused["callFrames"][frame]["callFrameId"]
            r = c.call("Debugger.evaluateOnCallFrame",
                       {"callFrameId": fid, "expression": expression, "returnByValue": True})
            if "exceptionDetails" in r:
                raise CdpError(r["result"].get("description", "evaluation failed"))
            return {"value": r["result"].get("value", r["result"].get("description"))}
        method = {"resume": "Debugger.resume", "step_over": "Debugger.stepOver",
                  "step_into": "Debugger.stepInto", "step_out": "Debugger.stepOut"}.get(action)
        if not method:
            raise CdpError("Unknown debugger action %r" % action)
        before = c.paused
        c.call(method)
        end = time.monotonic() + 2
        while c.paused is before and time.monotonic() < end:
            self.sleep(0.05)
        self.sleep(0.2)
        return self.debug_state()

    def release_debugger(self):
        """Never leave the page frozen after the agent finishes."""
        if self.cdp.connected:
            try:
                self.cdp.call("Debugger.disable", timeout=5)      # also resumes and drops breakpoints
            except CdpError:
                pass
            self.cdp.paused = None
