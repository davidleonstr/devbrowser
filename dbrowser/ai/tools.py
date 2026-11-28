"""Tool schemas shown to the model, and their dispatch."""
import json

from . import app_tools
from .cdp import CdpError

S = {"type": "string"}
I = {"type": "integer"}
N = {"type": "number"}
B = {"type": "boolean"}
TARGET = {"type": "string", "description": "Element ref from snapshot (e.g. 'e12') or a CSS selector"}

def enum(*v):
    return {"type": "string", "enum": list(v)}

def array(items):
    return {"type": "array", "items": items}

# name -> (description, properties, required)
TOOLS = {
    "navigate": ("Open a URL, local host, search query or 'about:demo' and wait for it to load.", {"url": S}, ["url"]),
    "history": ("Go back/forward, reload or stop loading.", {"action": enum("back", "forward", "reload", "stop")}, ["action"]),
    "snapshot": ("Current URL, title, visible text and interactive elements with refs. Call before interacting and "
                 "after the page changes.", {"max_elements": I, "max_text": I}, []),
    "get_content": ("Read text or HTML of the page or one element, paged by offset.",
                    {"target": TARGET, "html": B, "offset": I, "limit": I}, []),
    "screenshot": ("Look at the page. full_page captures beyond the viewport.", {"full_page": B}, []),
    "click": ("Real mouse click on an element, or at viewport CSS coordinates x,y.",
              {"target": TARGET, "x": N, "y": N, "button": enum("left", "right", "middle"), "count": I}, []),
    "hover": ("Move the mouse over an element or point.", {"target": TARGET, "x": N, "y": N}, []),
    "drag": ("Drag with the left button between viewport coordinates.",
             {"from_x": N, "from_y": N, "to_x": N, "to_y": N}, ["from_x", "from_y", "to_x", "to_y"]),
    "scroll": ("Mouse-wheel scroll (positive dy = down).", {"dx": N, "dy": N, "target": TARGET}, []),
    "type_text": ("Type into an element (or the focused one). clear replaces its value; submit presses Enter.",
                  {"text": S, "target": TARGET, "clear": B, "submit": B}, ["text"]),
    "press_key": ("Press a key or shortcut: Enter, Tab, Escape, ArrowDown, Ctrl+a, Shift+Tab ...", {"key": S}, ["key"]),
    "select_option": ("Choose option(s) of a <select> by value or label.",
                      {"target": TARGET, "values": array(S)}, ["target", "values"]),
    "upload_files": ("Attach local files to <input type=file>. Only paths the user gave you.",
                     {"target": TARGET, "paths": array(S)}, ["target", "paths"]),
    "wait_for": ("Wait until a selector exists and/or text appears; with neither, just wait.",
                 {"selector": S, "text": S, "seconds": N}, []),
    "evaluate_js": ("Run JavaScript in the page (DevTools console semantics, top-level await allowed).",
                    {"expression": S}, ["expression"]),
    "console_logs": ("Console messages, exceptions and browser log entries.",
                     {"level": S, "limit": I, "clear": B}, []),
    "network_requests": ("List captured network requests.", {"filter": S, "limit": I}, []),
    "network_request": ("Headers, post data and response body of one request.",
                        {"request_id": S, "max_body": I}, ["request_id"]),
    "debugger": ("JavaScript debugger. Breakpoints use a url substring and 1-based line. While paused use state, "
                 "evaluate, step_*, resume. pause_on_exceptions takes expression none|uncaught|all. A reload is "
                 "needed to hit breakpoints in code that already ran. Breakpoints are cleared when you finish your reply.",
                 {"action": enum("set_breakpoint", "remove_breakpoint", "pause_on_exceptions", "list_scripts",
                                 "get_source", "pause", "state", "evaluate", "resume", "step_over", "step_into",
                                 "step_out"),
                  "url": S, "line": I, "condition": S, "breakpoint_id": S, "expression": S, "frame": I,
                  "script_id": S, "offset": I}, ["action"]),
    "performance": ("Latest metrics: FPS, Web Vitals, DOM size, heap, transfer.", {}, []),
    "dialogs": ("JavaScript alert/confirm/prompt dialogs are answered automatically. See them, and set how the "
                "next ones are answered.", {"accept": B, "prompt_text": S}, []),
    "cdp_send": ("Send any Chrome DevTools Protocol command to the page (cookies, emulation, throttling, DOM, CSS, "
                 "storage, profiler...). params is a JSON object encoded as a string.",
                 {"method": S, "params": S}, ["method"]),
    "cdp_events": ("Recent raw CDP events, filtered by method prefix (enable the domain with cdp_send first).",
                   {"prefix": S, "limit": I}, []),
    "browser_ui": ("Control DevBrowser itself: device preview, viewport, zoom, DevTools panel, overlays, element "
                   "selection. With no arguments returns the current state.",
                   {"device": S, "width": I, "height": I, "rotate": B, "zoom": S, "devtools_visible": B,
                    "devtools_tab": enum(*app_tools.TABS),
                    "overlays": {"type": "object", "properties": {"inspect": B, "measure": B, "grid": B, "outline": B}},
                    "select_element": S}, []),
    "recorder": ("Session recorder.", {"action": enum("start", "stop", "save", "status"), "path": S}, ["action"]),
    "proxy": ("Intercepting proxy: status, configure (intercept, scope, match&replace rules), history, get a flow, "
              "forward (optionally with an edited raw request/response) or drop a held flow. While intercept is on, "
              "page loads wait until you forward them. Rules are objects with keys enabled, target ('Request header', "
              "'Request body', 'Response header', 'Response body'), match, replace, regex.",
              {"action": enum("status", "configure", "history", "get", "forward", "drop"), "flow_id": I,
               "intercept": B, "intercept_responses": B, "raw": S, "rules": array({"type": "object"}),
               "scope": array(S), "scope_only": B, "filter": S, "limit": I}, ["action"]),
    "proxy_send": ("Send an arbitrary raw HTTP request (Repeater) and get the response.",
                   {"scheme": enum("http", "https"), "host": S, "port": I, "raw": S},
                   ["scheme", "host", "port", "raw"]),
}

# asked about when "Ask before sensitive actions" is on
SENSITIVE = {"evaluate_js", "cdp_send", "upload_files", "proxy", "proxy_send", "recorder", "debugger",
             "click", "type_text", "press_key", "drag", "select_option", "navigate"}

def schemas(style):
    """style: 'responses' or 'chat' (the two OpenAI function-tool layouts)."""
    out = []
    for name, (desc, props, required) in TOOLS.items():
        fn = {"name": name, "description": desc,
              "parameters": {"type": "object", "properties": props, "required": required}}
        if style == "responses":
            out.append({"type": "function", "strict": False, **fn})
        else:
            out.append({"type": "function", "function": fn})
    return out

class Toolbox:
    """Executes tool calls. ``gui(fn)`` runs fn on the GUI thread and returns its result."""

    def __init__(self, win, browser, gui, dialogs):
        self.win, self.browser, self.gui, self.dialogs = win, browser, gui, dialogs

    def run(self, name, args):
        if name not in TOOLS:
            raise ValueError("Unknown tool %r" % name)
        props, required = TOOLS[name][1], TOOLS[name][2]
        unknown = [k for k in args if k not in props]
        missing = [k for k in required if k not in args]
        if unknown or missing:
            raise ValueError("Bad arguments: unknown %s, missing %s" % (unknown, missing))
        args = {k: v for k, v in args.items() if v is not None}
        fn = getattr(self, "_" + name, None)
        return fn(**args) if fn else getattr(self.browser, name)(**args)

    def _navigated(self, action):
        cdp, b = self.browser.cdp, self.browser
        if cdp.paused:
            raise CdpError("Paused in the debugger: resume first")
        mark = cdp.seq
        self.gui(action)
        for _ in range(30):                       # wait for the navigation to begin
            if any(e[1] in ("Page.frameStartedLoading", "Page.frameNavigated", "Page.navigatedWithinDocument")
                   for e in cdp.events_since(mark, "Page.")):
                break
            b.sleep(0.1)
        b.sleep(0.2)
        return b.page_state(b.wait_ready(20))

    def _navigate(self, url):
        return self._navigated(lambda: self.win.navigate(url))

    def _history(self, action):
        if action == "stop":
            self.gui(self.win.view.stop)
            return {"stopped": True}
        view = self.win.view
        if action in ("back", "forward"):
            h = view.history()
            if not self.gui(h.canGoBack if action == "back" else h.canGoForward):
                return {"note": "no %s history" % action}
        return self._navigated({"back": view.back, "forward": view.forward, "reload": view.reload}[action])

    def _screenshot(self, full_page=False):
        return {"_image": self.browser.screenshot(full_page)}

    def _evaluate_js(self, expression):
        self.browser._not_paused()
        return {"result": self.browser.evaluate(expression, repl=True)}

    def _performance(self):
        return self.browser.cdp.perf or {"note": "no metrics yet; wait a second"}

    def _dialogs(self, accept=None, prompt_text=None):
        if accept is not None:
            self.dialogs["accept"] = accept
        if prompt_text is not None:
            self.dialogs["prompt_text"] = prompt_text
        return self.dialogs

    def _cdp_send(self, method, params="{}"):
        p = json.loads(params or "{}")
        r = self.browser.cdp.call(method, p, until_paused=True)
        return {"paused_in_debugger": True} if r is None else r

    def _cdp_events(self, prefix="", limit=30):
        return {"events": [{"method": m, "params": p} for _, m, p in self.browser.cdp.events_since(0, prefix)[-limit:]]}

    def _browser_ui(self, **kw):
        out = self.gui(lambda: app_tools.browser_ui(self.win, **kw))
        self.browser.sleep(0.3)
        return out

    def _recorder(self, **kw):
        return self.gui(lambda: app_tools.recorder(self.win, **kw))

    def _proxy(self, **kw):
        return self.gui(lambda: app_tools.proxy(self.win, **kw))

    def _proxy_send(self, **kw):
        return app_tools.proxy_send(self.win, **kw)
